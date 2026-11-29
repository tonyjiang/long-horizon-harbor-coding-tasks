import pytest

from plentiful import clock, db, jobs, migrate
from plentiful.providers import aws as aws_mod

from api_support import (  # noqa: F401
    ADMIN,
    auth,
    client,
    error_code,
    order,
    other,
    report,
    shard_jobs,
    show,
    suite,
    tick,
)

SUITE = {
    "slug": "quick-check",
    "name": "Quick check",
    "description": "Fifty short tasks.",
    "gpu_type": "l4",
    "gpus_per_shard": 1,
    "trials_per_shard": 50,
    "shard_runtime_s": 900,
}


def adhoc(conn, account, **overrides):
    params = dict(name="warm-cache", gpu_type="a10g", gpu_count=2)
    params.update(overrides)
    return jobs.submit(conn, account.id, **params)


# -- accounts ---------------------------------------------------------------


def test_create_account_returns_its_api_key(client):
    response = client.post(
        "/v1/admin/accounts",
        json={"name": "Initech", "owner_email": "Bill@Initech.test"},
        headers=ADMIN,
    )
    assert response.status_code == 201
    data = response.get_json()["data"]
    assert data["owner_email"] == "bill@initech.test"
    assert data["api_key"].startswith("pk_live_")
    mine = client.get("/v1/account", headers={"Authorization": f"Bearer {data['api_key']}"})
    assert mine.get_json()["data"]["id"] == data["id"]


def test_create_account_validation(client, account):
    bad_email = client.post(
        "/v1/admin/accounts", json={"name": "X", "owner_email": "nope"}, headers=ADMIN
    )
    assert (bad_email.status_code, error_code(bad_email)) == (400, "invalid_account")
    duplicate = client.post(
        "/v1/admin/accounts",
        json={"name": "Acme Robotics", "owner_email": "a@b.test"},
        headers=ADMIN,
    )
    assert error_code(duplicate) == "invalid_account"
    missing = client.post("/v1/admin/accounts", json={"name": "X"}, headers=ADMIN)
    assert error_code(missing) == "invalid_request"


def test_list_accounts_with_filter_and_pages(client, account, other):
    client.post(f"/v1/admin/accounts/{other.id}/suspend", headers=ADMIN)
    everyone = client.get("/v1/admin/accounts", headers=ADMIN).get_json()
    assert [a["name"] for a in everyone["data"]] == ["Acme Robotics", "Globex"]
    suspended = client.get("/v1/admin/accounts?status=suspended", headers=ADMIN).get_json()
    assert [a["id"] for a in suspended["data"]] == [other.id]
    by_name = client.get("/v1/admin/accounts?sort=-name&per_page=1", headers=ADMIN).get_json()
    assert [a["name"] for a in by_name["data"]] == ["Globex"]
    assert by_name["pagination"]["total_pages"] == 2


def test_suspend_and_reactivate(client, account):
    suspended = client.post(f"/v1/admin/accounts/{account.id}/suspend", headers=ADMIN)
    assert suspended.get_json()["data"]["status"] == "suspended"
    active = client.post(f"/v1/admin/accounts/{account.id}/reactivate", headers=ADMIN)
    assert active.get_json()["data"]["status"] == "active"
    missing = client.post("/v1/admin/accounts/77/suspend", headers=ADMIN)
    assert (missing.status_code, error_code(missing)) == (404, "account_not_found")


# -- suites -----------------------------------------------------------------


def test_create_suite_and_see_it_in_both_catalogs(client, account, fleet):
    response = client.post("/v1/admin/suites", json=SUITE, headers=ADMIN)
    assert response.status_code == 201
    assert response.get_json()["data"] == {
        **SUITE,
        "active": True,
        "created_at": "2026-03-02T09:00:00Z",
    }
    admin_view = client.get("/v1/admin/suites", headers=ADMIN).get_json()["data"]
    assert [s["gpu_type"] for s in admin_view] == ["l4"]
    customer_view = client.get("/v1/suites", headers=auth(account)).get_json()["data"]
    assert customer_view == [
        {**{k: SUITE[k] for k in ("slug", "name", "description")}, "usd_per_trial": None}
    ]


@pytest.mark.parametrize(
    "change, status, code",
    [
        ({"slug": "Bad Slug"}, 400, "invalid_suite"),
        ({"trials_per_shard": 0}, 400, "invalid_suite"),
        ({"gpu_type": "tpu"}, 400, "unknown_gpu_type"),
        ({"shard_runtime_s": "900"}, 400, "invalid_request"),
        ({"gpu_type": None}, 400, "invalid_request"),
    ],
)
def test_create_suite_validation(client, change, status, code):
    response = client.post("/v1/admin/suites", json={**SUITE, **change}, headers=ADMIN)
    assert (response.status_code, error_code(response)) == (status, code)


def test_duplicate_suite_is_400(client, suite):
    body = {**SUITE, "slug": "swe-long-horizon"}
    response = client.post("/v1/admin/suites", json=body, headers=ADMIN)
    assert (response.status_code, error_code(response)) == (400, "invalid_suite")


def test_retire_and_restore_a_suite(client, account, suite):
    evaluation = order(client, account, trials=5)
    retired = client.post("/v1/admin/suites/swe-long-horizon/retire", headers=ADMIN)
    assert retired.get_json()["data"]["active"] is False
    assert client.get("/v1/suites", headers=auth(account)).get_json()["data"] == []
    listed = client.get("/v1/admin/suites", headers=ADMIN).get_json()["data"]
    assert [(s["slug"], s["active"]) for s in listed] == [("swe-long-horizon", False)]
    refused = client.post(
        "/v1/evaluations",
        json={"suite": "swe-long-horizon", "model_name": "m", "trials": 5},
        headers=auth(account),
    )
    assert refused.status_code == 400
    # The evaluation ordered before the suite was retired still runs.
    tick(client)
    assert show(client, account, evaluation["id"])["status"] == "running"

    restored = client.post("/v1/admin/suites/swe-long-horizon/restore", headers=ADMIN)
    assert restored.get_json()["data"]["active"] is True
    assert len(client.get("/v1/suites", headers=auth(account)).get_json()["data"]) == 1
    missing = client.post("/v1/admin/suites/nope/retire", headers=ADMIN)
    assert (missing.status_code, error_code(missing)) == (404, "suite_not_found")


# -- evaluations ------------------------------------------------------------


def test_admin_lists_evaluations_across_accounts(client, account, other, suite):
    mine = order(client, account, trials=5)
    theirs = order(client, other, trials=5)
    client.post(f"/v1/admin/evaluations/{theirs['id']}/cancel", headers=ADMIN)
    everything = client.get("/v1/admin/evaluations", headers=ADMIN).get_json()
    assert [(e["id"], e["account_id"]) for e in everything["data"]] == [
        (theirs["id"], other.id),
        (mine["id"], account.id),
    ]
    one = client.get(f"/v1/admin/evaluations?account_id={other.id}", headers=ADMIN).get_json()
    assert [e["id"] for e in one["data"]] == [theirs["id"]]
    queued = client.get("/v1/admin/evaluations?status=queued&suite=swe-long-horizon", headers=ADMIN)
    assert [e["id"] for e in queued.get_json()["data"]] == [mine["id"]]
    by_account = client.get("/v1/admin/evaluations?sort=account_id", headers=ADMIN).get_json()
    assert by_account["pagination"]["mode"] == "page"
    assert [e["account_id"] for e in by_account["data"]] == [account.id, other.id]


def test_admin_evaluation_detail_shows_shards_jobs_and_gpu_seconds(client, account, suite, aws):
    evaluation = order(client, account, trials=20)
    tick(client)
    first, lost = shard_jobs(client, evaluation["id"])
    clock.advance(600)
    report(client, first, 8)
    lost_job = client.get(f"/v1/admin/jobs/{lost}", headers=ADMIN).get_json()["data"]
    aws.interrupt(lost_job["instances"][0]["instance_id"])
    tick(client)

    detail = client.get(f"/v1/admin/evaluations/{evaluation['id']}", headers=ADMIN).get_json()
    detail = detail["data"]
    assert detail["account_id"] == account.id
    assert (detail["status"], detail["trials_completed"], detail["score"]) == ("running", 10, 0.8)
    assert detail["gpu_seconds"] == 2 * 2 * 600
    assert [(s["index"], s["status"], s["attempts"]) for s in detail["shards"]] == [
        (0, "succeeded", 1),
        (1, "running", 2),
    ]
    assert [(j["status"], j["failure_reason"]) for j in detail["jobs"]] == [
        ("succeeded", None),
        ("failed", "instance_lost"),
        ("running", None),
    ]
    retry = detail["jobs"][2]
    assert retry["name"] == f"eval-{evaluation['id']}-shard-1"
    assert (retry["gpu_type"], retry["gpu_count"]) == ("a10g", 2)
    assert (retry["evaluation_id"], retry["shard_id"]) == (
        evaluation["id"],
        detail["shards"][1]["id"],
    )
    assert retry["region"] == "us-east-1"
    assert retry["zone"].startswith("us-east-1")
    assert len(retry["instances"]) == 2
    assert retry["instances"][0]["instance_type"] == "g5.xlarge"
    assert all(i["terminated_at"] for i in detail["jobs"][1]["instances"])


def test_admin_cancels_an_evaluation(client, conn, account, suite):
    evaluation = order(client, account)
    tick(client)
    response = client.post(f"/v1/admin/evaluations/{evaluation['id']}/cancel", headers=ADMIN)
    assert response.status_code == 200
    assert response.get_json()["data"]["status"] == "cancelled"
    assert response.get_json()["data"]["account_id"] == account.id
    assert show(client, account, evaluation["id"])["status"] == "cancelled"
    again = client.post(f"/v1/admin/evaluations/{evaluation['id']}/cancel", headers=ADMIN)
    assert (again.status_code, error_code(again)) == (409, "evaluation_finished")
    missing = client.get("/v1/admin/evaluations/99", headers=ADMIN)
    assert (missing.status_code, error_code(missing)) == (404, "evaluation_not_found")


# -- jobs -------------------------------------------------------------------


def test_result_reports_a_finished_shard(client, account, suite):
    evaluation = order(client, account, trials=10)
    tick(client)
    (job_id,) = shard_jobs(client, evaluation["id"])
    clock.advance(1200)
    response = client.post(
        f"/v1/admin/jobs/{job_id}/result", json={"trials_passed": 6}, headers=ADMIN
    )
    assert response.status_code == 200
    body = response.get_json()
    assert (body["data"]["id"], body["data"]["status"]) == (job_id, "succeeded")
    assert body["data"]["ended_at"] == "2026-03-02T09:20:00Z"
    assert (body["evaluation"]["status"], body["evaluation"]["trials_passed"]) == ("completed", 6)


def test_result_errors(client, conn, account, suite):
    evaluation = order(client, account, trials=10)
    tick(client)
    (job_id,) = shard_jobs(client, evaluation["id"])
    url = f"/v1/admin/jobs/{job_id}/result"
    too_many = client.post(url, json={"trials_passed": 11}, headers=ADMIN)
    assert (too_many.status_code, error_code(too_many)) == (400, "invalid_evaluation")
    no_body = client.post(url, headers=ADMIN)
    assert (no_body.status_code, error_code(no_body)) == (400, "invalid_request")
    assert client.post(url, json={"trials_passed": 10}, headers=ADMIN).status_code == 200
    twice = client.post(url, json={"trials_passed": 10}, headers=ADMIN)
    assert (twice.status_code, error_code(twice)) == (400, "invalid_evaluation")

    loose = adhoc(conn, account)
    not_a_shard = client.post(
        f"/v1/admin/jobs/{loose.id}/result", json={"trials_passed": 0}, headers=ADMIN
    )
    assert (not_a_shard.status_code, error_code(not_a_shard)) == (400, "invalid_evaluation")
    missing = client.post("/v1/admin/jobs/999/result", json={"trials_passed": 0}, headers=ADMIN)
    assert (missing.status_code, error_code(missing)) == (404, "job_not_found")


def test_adhoc_job_complete_fail_and_cancel(client, conn, account, fleet):
    done, broken, stopped = (adhoc(conn, account, name=n) for n in ("a", "b", "c"))
    early = client.post(f"/v1/admin/jobs/{done.id}/complete", headers=ADMIN)
    assert (early.status_code, error_code(early)) == (409, "invalid_transition")
    tick(client)
    clock.advance(hours=2)

    completed = client.post(f"/v1/admin/jobs/{done.id}/complete", headers=ADMIN)
    assert completed.get_json()["data"]["status"] == "succeeded"
    assert completed.get_json()["data"]["evaluation_id"] is None
    failed = client.post(
        f"/v1/admin/jobs/{broken.id}/fail", json={"reason": "oom_killed"}, headers=ADMIN
    )
    assert failed.get_json()["data"]["failure_reason"] == "oom_killed"
    cancelled = client.post(f"/v1/admin/jobs/{stopped.id}/cancel", headers=ADMIN)
    assert cancelled.get_json()["data"]["status"] == "cancelled"
    again = client.post(f"/v1/admin/jobs/{stopped.id}/cancel", headers=ADMIN)
    assert (again.status_code, error_code(again)) == (409, "invalid_transition")
    assert client.post("/v1/admin/jobs/4242/complete", headers=ADMIN).status_code == 404


def test_fail_without_a_body_uses_the_default_reason(client, conn, account, fleet):
    job = adhoc(conn, account)
    tick(client)
    response = client.post(f"/v1/admin/jobs/{job.id}/fail", headers=ADMIN)
    assert response.get_json()["data"]["failure_reason"] == "worker_error"


def test_admin_job_list_filters_and_sorts(client, conn, account, other, suite):
    evaluation = order(client, account, trials=20)
    loose = adhoc(conn, other, gpu_type="l4", gpu_count=1)
    tick(client)
    everything = client.get("/v1/admin/jobs", headers=ADMIN).get_json()
    assert len(everything["data"]) == 3
    assert everything["data"][0]["id"] == loose.id
    assert everything["pagination"]["mode"] == "cursor"

    of_evaluation = client.get(
        f"/v1/admin/jobs?evaluation_id={evaluation['id']}&sort=id", headers=ADMIN
    ).get_json()["data"]
    assert [j["name"] for j in of_evaluation] == [
        f"eval-{evaluation['id']}-shard-0",
        f"eval-{evaluation['id']}-shard-1",
    ]
    l4 = client.get("/v1/admin/jobs?gpu_type=l4&status=running", headers=ADMIN).get_json()
    assert [j["id"] for j in l4["data"]] == [loose.id]
    theirs = client.get(f"/v1/admin/jobs?account_id={other.id}", headers=ADMIN).get_json()
    assert [j["account_id"] for j in theirs["data"]] == [other.id]
    paged = client.get("/v1/admin/jobs?sort=-gpu_count&per_page=2", headers=ADMIN).get_json()
    assert [j["gpu_count"] for j in paged["data"]] == [2, 2]
    assert paged["pagination"]["total"] == 3
    bad = client.get("/v1/admin/jobs?status=exploded", headers=ADMIN)
    assert (bad.status_code, error_code(bad)) == (400, "invalid_filter")


def test_capacity_shortage_shows_as_last_error_to_operators_only(client, account, suite, aws):
    aws.set_capacity("g5.xlarge", 0)
    evaluation = order(client, account, trials=10)
    assert len(tick(client)["deferred"]) == 1
    (job_id,) = shard_jobs(client, evaluation["id"], status="pending")
    detail = client.get(f"/v1/admin/jobs/{job_id}", headers=ADMIN).get_json()["data"]
    assert detail["start_attempts"] == 1
    assert detail["last_error"].startswith("InsufficientInstanceCapacity")
    assert show(client, account, evaluation["id"])["status"] == "queued"


# -- GPUs and EC2 -----------------------------------------------------------


def test_gpu_types_and_capacity(client, account, suite):
    order(client, account, trials=20)
    tick(client)
    gpu_types = client.get("/v1/admin/gpu-types", headers=ADMIN).get_json()["data"]
    assert [g["name"] for g in gpu_types] == ["a10g", "h100", "l4"]
    assert gpu_types[0] == {
        "name": "a10g",
        "display_name": "NVIDIA A10G",
        "instance_type": "g5.xlarge",
        "vram_gb": 24,
        "available": 4,
    }
    capacity = client.get("/v1/admin/capacity", headers=ADMIN).get_json()["data"]
    assert capacity == [
        {"gpu_type": "a10g", "quota": 8, "in_use": 4, "available": 4},
        {"gpu_type": "h100", "quota": 2, "in_use": 0, "available": 2},
        {"gpu_type": "l4", "quota": 4, "in_use": 0, "available": 4},
    ]


def test_set_and_list_quota(client):
    response = client.put("/v1/admin/quota/a10g", json={"quota": 6}, headers=ADMIN)
    assert response.status_code == 200
    assert response.get_json()["data"]["quota"] == 6
    listed = client.get("/v1/admin/quota", headers=ADMIN).get_json()["data"]
    assert {q["gpu_type"]: q["quota"] for q in listed} == {"a10g": 6, "h100": 0, "l4": 0}
    assert set(listed[0]) == {"gpu_type", "quota", "in_use", "available", "updated_at"}


def test_quota_errors(client, account, suite):
    unknown = client.put("/v1/admin/quota/tpu", json={"quota": 1}, headers=ADMIN)
    assert (unknown.status_code, error_code(unknown)) == (400, "unknown_gpu_type")
    negative = client.put("/v1/admin/quota/a10g", json={"quota": -1}, headers=ADMIN)
    assert (negative.status_code, error_code(negative)) == (400, "invalid_request")
    order(client, account, trials=20)
    tick(client)
    below = client.put("/v1/admin/quota/a10g", json={"quota": 2}, headers=ADMIN)
    assert (below.status_code, error_code(below)) == (409, "quota_conflict")


def test_usage_across_accounts_with_summary(client, conn, account, other, suite):
    evaluation = order(client, account, trials=20)
    loose = adhoc(conn, other, gpu_type="h100", gpu_count=2)
    tick(client)
    clock.advance(hours=1)
    for job_id in shard_jobs(client, evaluation["id"]):
        report(client, job_id, 5)
    clock.advance(hours=1)
    client.post(f"/v1/admin/jobs/{loose.id}/complete", headers=ADMIN)

    body = client.get("/v1/admin/usage", headers=ADMIN).get_json()
    assert [(r["account_id"], r["gpu_seconds"]) for r in body["data"]] == [
        (account.id, 7200),
        (account.id, 7200),
        (other.id, 14400),
    ]
    assert body["data"][0]["gpu_hours"] == 2.0
    assert body["summary"]["by_gpu_type"] == [
        {
            "gpu_type": "a10g",
            "instance_type": "g5.xlarge",
            "jobs": 2,
            "gpu_seconds": 14400,
            "gpu_hours": 4.0,
        },
        {
            "gpu_type": "h100",
            "instance_type": "p5.4xlarge",
            "jobs": 1,
            "gpu_seconds": 14400,
            "gpu_hours": 4.0,
        },
    ]
    assert body["summary"]["total_gpu_hours"] == 8.0

    one = client.get(f"/v1/admin/usage?account_id={other.id}", headers=ADMIN).get_json()
    assert [r["job_id"] for r in one["data"]] == [loose.id]
    assert (one["summary"]["account_id"], one["summary"]["total_gpu_hours"]) == (other.id, 4.0)
    assert client.get("/v1/admin/usage?account_id=99", headers=ADMIN).status_code == 404


def test_usage_date_range_is_half_open_on_ended_at(client, conn, account, fleet):
    for hours in (2, 24):
        job = adhoc(conn, account)
        tick(client)
        clock.advance(hours=hours)
        client.post(f"/v1/admin/jobs/{job.id}/complete", headers=ADMIN)
    # The jobs ended at 2026-03-02T11:00:00Z and 2026-03-03T11:00:00Z.
    day_one = client.get("/v1/admin/usage?start=2026-03-02&end=2026-03-03", headers=ADMIN)
    assert [r["ended_at"] for r in day_one.get_json()["data"]] == ["2026-03-02T11:00:00Z"]
    assert day_one.get_json()["summary"]["start"] == "2026-03-02T00:00:00Z"
    later = client.get("/v1/admin/usage?start=2026-03-02T11:00:01Z", headers=ADMIN).get_json()
    assert [r["ended_at"] for r in later["data"]] == ["2026-03-03T11:00:00Z"]
    exact_end = client.get("/v1/admin/usage?end=2026-03-03T11:00:00Z", headers=ADMIN).get_json()
    assert len(exact_end["data"]) == 1
    for query in ("start=yesterday", "end=2026-13-01", "start=2026-03-03&end=2026-03-02"):
        bad = client.get(f"/v1/admin/usage?{query}", headers=ADMIN)
        assert (bad.status_code, error_code(bad)) == (400, "invalid_parameter")


def test_tick_reports_what_it_did(client, conn, account, fleet):
    first = adhoc(conn, account, gpu_type="h100", gpu_count=2)
    second = adhoc(conn, account, gpu_type="h100", gpu_count=1)
    result = tick(client)
    assert result["started"] == [first.id]
    assert result["deferred"] == [second.id]
    assert set(result) == {"started", "deferred", "failed_to_launch", "timed_out", "lost"}


def test_fleet_lists_instances_with_owner(client, account, suite):
    evaluation = order(client, account, trials=10)
    tick(client)
    (job_id,) = shard_jobs(client, evaluation["id"])
    body = client.get("/v1/admin/fleet", headers=ADMIN).get_json()
    assert body["region"] == "us-east-1"
    assert body["aws_account_id"] == "481516234200"
    assert len(body["data"]) == 2
    instance = body["data"][0]
    assert instance["state"] == "running"
    assert instance["zone"] == "us-east-1a"
    assert (instance["job_id"], instance["account_id"]) == (job_id, account.id)
    assert aws_mod.parse_arn(instance["arn"])["instance_id"] == instance["instance_id"]


def test_fleet_filters_by_state(client, conn, account, fleet):
    job = adhoc(conn, account)
    tick(client)
    client.post(f"/v1/admin/jobs/{job.id}/complete", headers=ADMIN)
    adhoc(conn, account, gpu_count=1)
    tick(client)
    running = client.get("/v1/admin/fleet?state=running", headers=ADMIN).get_json()["data"]
    terminated = client.get("/v1/admin/fleet?state=terminated", headers=ADMIN).get_json()["data"]
    assert (len(running), len(terminated)) == (1, 2)
    bad = client.get("/v1/admin/fleet?state=stopped", headers=ADMIN)
    assert (bad.status_code, error_code(bad)) == (400, "invalid_filter")


def test_migration_0003_goes_down_and_up_again(conn):
    tables = ("api_idempotency_keys", "api_request_log")
    assert all(db.table_exists(conn, t) for t in tables)
    assert "evaluation_id" in db.columns(conn, "api_idempotency_keys")
    assert "job_id" not in db.columns(conn, "api_idempotency_keys")
    newest = migrate.current(conn)
    steps = len([v for v in migrate.applied(conn) if v >= "0003"])
    migrate.downgrade(conn, steps=steps)
    assert not any(db.table_exists(conn, t) for t in tables)
    assert db.table_exists(conn, "evaluations")
    migrate.upgrade(conn)
    assert migrate.current(conn) == newest
    assert all(db.table_exists(conn, t) for t in tables)
