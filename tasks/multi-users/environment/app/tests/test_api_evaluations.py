import hashlib

import pytest

from plentiful import accounts, clock, db, migrate, quota, suites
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

EVALUATION_KEYS = {
    "id",
    "suite",
    "model_name",
    "status",
    "priority",
    "trials_requested",
    "trials_completed",
    "trials_passed",
    "progress",
    "score",
    "submitted_at",
    "started_at",
    "finished_at",
}


# -- catalog ----------------------------------------------------------------


def test_suites_lists_the_active_catalog_without_gpu_fields(client, conn, account, suite):
    suites.create(conn, "old-bench", "Old bench", "l4", 1, 50, 600)
    suites.set_active(conn, "old-bench", False)
    response = client.get("/v1/suites", headers=auth(account))
    assert response.get_json()["data"] == [
        {
            "slug": "swe-long-horizon",
            "name": "Long-horizon SWE",
            "description": "Multi-hour software engineering tasks.",
            "usd_per_trial": None,
        }
    ]


# -- submit -----------------------------------------------------------------


def test_submit_returns_201_and_a_queued_evaluation(client, account, suite):
    evaluation = order(client, account, priority=3)
    assert set(evaluation) == EVALUATION_KEYS
    assert evaluation["status"] == "queued"
    assert evaluation["suite"] == "swe-long-horizon"
    assert evaluation["model_name"] == "acme-coder-v3"
    assert (evaluation["trials_requested"], evaluation["trials_completed"]) == (25, 0)
    assert (evaluation["progress"], evaluation["score"]) == (0.0, None)
    assert evaluation["priority"] == 3
    assert evaluation["submitted_at"] == "2026-03-02T09:00:00Z"


@pytest.mark.parametrize(
    "body, status, code",
    [
        ({"suite": "swe-long-horizon", "trials": 5}, 400, "invalid_request"),
        ({"suite": "swe-long-horizon", "model_name": "m", "trials": "5"}, 400, "invalid_request"),
        ({"suite": "swe-long-horizon", "model_name": "m", "trials": True}, 400, "invalid_request"),
        (
            {"suite": "swe-long-horizon", "model_name": "m", "trials": 5, "gpu_type": "h100"},
            400,
            "invalid_request",
        ),
        ({"suite": "swe-long-horizon", "model_name": " ", "trials": 5}, 400, "invalid_evaluation"),
        ({"suite": "swe-long-horizon", "model_name": "m", "trials": 0}, 400, "invalid_evaluation"),
        (
            {"suite": "swe-long-horizon", "model_name": "m", "trials": 5001},
            400,
            "invalid_evaluation",
        ),
        (
            {"suite": "swe-long-horizon", "model_name": "m", "trials": 5, "priority": 11},
            400,
            "invalid_evaluation",
        ),
        ({"suite": "nope", "model_name": "m", "trials": 5}, 404, "suite_not_found"),
    ],
)
def test_submit_errors(client, conn, account, suite, body, status, code):
    response = client.post("/v1/evaluations", json=body, headers=auth(account))
    assert (response.status_code, error_code(response)) == (status, code)
    assert conn.execute("SELECT COUNT(*) FROM evaluations").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0


def test_submit_to_a_retired_suite_is_400(client, conn, account, suite):
    suites.set_active(conn, "swe-long-horizon", False)
    response = client.post(
        "/v1/evaluations",
        json={"suite": "swe-long-horizon", "model_name": "m", "trials": 5},
        headers=auth(account),
    )
    assert (response.status_code, error_code(response)) == (400, "invalid_evaluation")
    assert "retired" in response.get_json()["error"]["message"]


def test_submit_rejects_a_body_that_is_not_json(client, account, suite):
    response = client.post(
        "/v1/evaluations", data="suite=x", headers=auth(account), content_type="application/json"
    )
    assert (response.status_code, error_code(response)) == (400, "invalid_request")
    response = client.post("/v1/evaluations", json=["swe"], headers=auth(account))
    assert response.status_code == 400


def test_suite_we_cannot_run_is_a_503_that_says_nothing_about_gpus(client, conn, account, fleet):
    suites.create(conn, "huge", "Huge", "h100", 4, 10, 600)
    response = client.post(
        "/v1/evaluations",
        json={"suite": "huge", "model_name": "m", "trials": 10},
        headers=auth(account),
    )
    assert response.status_code == 503
    assert response.get_json() == {
        "error": {
            "code": "unavailable",
            "message": "the request could not be completed; try again later",
        }
    }
    assert conn.execute("SELECT COUNT(*) FROM evaluations").fetchone()[0] == 0


# -- flows ------------------------------------------------------------------


def test_full_flow_submit_run_report_complete(client, conn, account, suite):
    evaluation = order(client, account)
    assert len(tick(client)["started"]) == 3

    running = show(client, account, evaluation["id"])
    assert running["status"] == "running"
    assert running["started_at"] == "2026-03-02T09:00:00Z"
    assert [s["status"] for s in running["shards"]] == ["running"] * 3

    clock.advance(1800)
    jobs = shard_jobs(client, evaluation["id"])
    report(client, jobs[0], 7)
    midway = show(client, account, evaluation["id"])
    assert (midway["status"], midway["progress"], midway["score"]) == ("running", 0.4, 0.7)
    assert midway["shards"][0] == {
        "index": 0,
        "status": "succeeded",
        "trials": 10,
        "trials_completed": 10,
        "trials_passed": 7,
        "finished_at": "2026-03-02T09:30:00Z",
    }

    report(client, jobs[1], 4)
    final = report(client, jobs[2], 5)
    assert final["status"] == "completed"
    done = show(client, account, evaluation["id"])
    assert done["status"] == "completed"
    assert (done["trials_completed"], done["trials_passed"]) == (25, 16)
    assert (done["progress"], done["score"]) == (1.0, 0.64)
    assert done["finished_at"] == "2026-03-02T09:30:00Z"
    assert quota.get(conn, "a10g").in_use == 0


def test_lost_shard_is_retried_without_the_customer_seeing_it(client, account, suite, aws):
    evaluation = order(client, account, trials=10)
    tick(client)
    (lost,) = shard_jobs(client, evaluation["id"])
    instances = client.get(f"/v1/admin/jobs/{lost}", headers=ADMIN).get_json()["data"]["instances"]
    clock.advance(600)
    aws.interrupt(instances[0]["instance_id"])
    assert tick(client)["lost"] == [lost]

    during = show(client, account, evaluation["id"])
    assert during["status"] == "running"
    assert during["shards"] == [
        {
            "index": 0,
            "status": "running",
            "trials": 10,
            "trials_completed": 0,
            "trials_passed": 0,
            "finished_at": None,
        }
    ]
    (retry,) = shard_jobs(client, evaluation["id"])
    assert retry != lost
    clock.advance(900)
    assert report(client, retry, 8)["status"] == "completed"
    done = show(client, account, evaluation["id"])
    assert (done["trials_completed"], done["trials_passed"], done["score"]) == (10, 8, 0.8)
    events = client.get("/v1/events", headers=auth(account)).get_json()["data"]
    assert [e["name"] for e in events] == [
        "evaluation.submitted",
        "evaluation.started",
        "evaluation.completed",
    ]


def test_worker_failure_gives_a_partial_evaluation(client, account, suite):
    evaluation = order(client, account, trials=20)
    tick(client)
    good, bad = shard_jobs(client, evaluation["id"])
    report(client, good, 6)
    client.post(f"/v1/admin/jobs/{bad}/fail", json={"reason": "oom_killed"}, headers=ADMIN)
    tick(client)
    done = show(client, account, evaluation["id"])
    assert done["status"] == "partial"
    assert (done["trials_completed"], done["trials_passed"], done["progress"]) == (10, 6, 0.5)
    assert [s["status"] for s in done["shards"]] == ["succeeded", "failed"]
    assert all("failure_reason" not in s and "attempts" not in s for s in done["shards"])


def test_shards_queue_when_the_fleet_is_full(client, account, suite):
    evaluation = order(client, account, trials=60)
    assert len(tick(client)["started"]) == 4
    statuses = [s["status"] for s in show(client, account, evaluation["id"])["shards"]]
    assert statuses == ["running"] * 4 + ["pending"] * 2
    for job in shard_jobs(client, evaluation["id"]):
        report(client, job, 10)
    assert len(tick(client)["started"]) == 2
    assert show(client, account, evaluation["id"])["progress"] == pytest.approx(40 / 60)


# -- cancel -----------------------------------------------------------------


def test_cancel_keeps_delivered_trials_and_frees_the_gpus(client, conn, account, suite):
    evaluation = order(client, account, trials=50)
    tick(client)
    report(client, shard_jobs(client, evaluation["id"])[0], 3)
    clock.advance(300)
    response = client.post(f"/v1/evaluations/{evaluation['id']}/cancel", headers=auth(account))
    assert response.status_code == 200
    cancelled = response.get_json()["data"]
    assert set(cancelled) == EVALUATION_KEYS
    assert cancelled["status"] == "cancelled"
    assert (cancelled["trials_completed"], cancelled["trials_passed"]) == (10, 3)
    assert cancelled["finished_at"] == "2026-03-02T09:05:00Z"
    assert quota.get(conn, "a10g").in_use == 0
    assert shard_jobs(client, evaluation["id"]) == []
    shards = show(client, account, evaluation["id"])["shards"]
    assert [s["status"] for s in shards] == ["succeeded"] + ["cancelled"] * 4
    assert tick(client)["started"] == []


def test_cancel_a_queued_evaluation(client, account, suite):
    evaluation = order(client, account)
    response = client.post(f"/v1/evaluations/{evaluation['id']}/cancel", headers=auth(account))
    assert response.get_json()["data"]["status"] == "cancelled"
    assert tick(client)["started"] == []


def test_cancel_twice_is_409(client, account, suite):
    evaluation = order(client, account)
    url = f"/v1/evaluations/{evaluation['id']}/cancel"
    assert client.post(url, headers=auth(account)).status_code == 200
    again = client.post(url, headers=auth(account))
    assert (again.status_code, error_code(again)) == (409, "evaluation_finished")


def test_ec2_failure_during_cancel_is_a_plain_503(client, account, suite, monkeypatch):
    evaluation = order(client, account, trials=10)
    tick(client)

    def refuse(self, instance_ids):
        raise aws_mod.AwsError("RequestLimitExceeded", "slow down")

    monkeypatch.setattr(aws_mod.AwsClient, "terminate_instances", refuse)
    response = client.post(f"/v1/evaluations/{evaluation['id']}/cancel", headers=auth(account))
    assert (response.status_code, error_code(response)) == (503, "unavailable")
    assert "RequestLimitExceeded" not in response.get_data(as_text=True)
    assert show(client, account, evaluation["id"])["status"] == "running"
    as_admin = client.post(f"/v1/admin/evaluations/{evaluation['id']}/cancel", headers=ADMIN)
    assert (as_admin.status_code, error_code(as_admin)) == (502, "ec2_error")


def test_unknown_evaluation_is_404(client, account):
    response = client.get("/v1/evaluations/4242", headers=auth(account))
    assert (response.status_code, error_code(response)) == (404, "evaluation_not_found")
    response = client.post("/v1/evaluations/4242/cancel", headers=auth(account))
    assert response.status_code == 404


# -- isolation --------------------------------------------------------------


def test_other_accounts_evaluation_is_404_not_403(client, account, other, suite):
    evaluation = order(client, account)
    for method, path in [
        ("GET", f"/v1/evaluations/{evaluation['id']}"),
        ("POST", f"/v1/evaluations/{evaluation['id']}/cancel"),
    ]:
        response = client.open(path, method=method, headers=auth(other))
        assert (response.status_code, error_code(response)) == (404, "evaluation_not_found")
    assert show(client, account, evaluation["id"])["status"] == "queued"


def test_list_only_shows_the_callers_evaluations(client, account, other, suite):
    mine = order(client, account)
    theirs = order(client, other)
    listed = client.get("/v1/evaluations", headers=auth(account)).get_json()["data"]
    assert [e["id"] for e in listed] == [mine["id"]]
    listed = client.get("/v1/evaluations?page=1", headers=auth(other)).get_json()
    assert [e["id"] for e in listed["data"]] == [theirs["id"]]
    assert listed["pagination"]["total"] == 1


def test_events_are_isolated_and_stripped(client, account, other, suite):
    mine = order(client, account, trials=10)
    theirs = order(client, other, trials=10)
    tick(client)
    report(client, shard_jobs(client, mine["id"])[0], 9)
    body = client.get("/v1/events", headers=auth(account)).get_json()
    assert [(e["name"], e["payload"]) for e in body["data"]] == [
        (
            "evaluation.submitted",
            {"evaluation_id": mine["id"], "suite": "swe-long-horizon", "trials": 10},
        ),
        ("evaluation.started", {"evaluation_id": mine["id"]}),
        (
            "evaluation.completed",
            {"evaluation_id": mine["id"], "trials_completed": 10, "trials_passed": 9},
        ),
    ]
    assert body["pagination"]["mode"] == "cursor"
    peek = client.get(f"/v1/events?evaluation_id={theirs['id']}", headers=auth(account))
    assert peek.get_json()["data"] == []


def test_events_filter_and_paginate(client, account, suite):
    first = order(client, account, trials=5)
    second = order(client, account, trials=5)
    client.post(f"/v1/evaluations/{second['id']}/cancel", headers=auth(account))
    headers = auth(account)
    by_name = client.get("/v1/events?name=evaluation.cancelled", headers=headers).get_json()
    assert [e["payload"]["evaluation_id"] for e in by_name["data"]] == [second["id"]]
    by_evaluation = client.get(f"/v1/events?evaluation_id={first['id']}", headers=headers)
    assert [e["name"] for e in by_evaluation.get_json()["data"]] == ["evaluation.submitted"]

    page = client.get("/v1/events?limit=2", headers=headers).get_json()
    assert page["pagination"]["has_more"] is True
    rest = client.get(
        f"/v1/events?limit=2&cursor={page['pagination']['next_cursor']}", headers=headers
    ).get_json()
    ids = [e["id"] for e in page["data"] + rest["data"]]
    assert len(ids) == 3 and ids == sorted(ids)

    for hidden in ("job.started", "aws.instance.launched", "evaluation.shard_retried"):
        response = client.get(f"/v1/events?name={hidden}", headers=headers)
        assert (response.status_code, error_code(response)) == (400, "invalid_filter")


# -- list: filter, sort, pagination -----------------------------------------


def test_list_defaults_to_newest_first(client, account, suite):
    ids = [order(client, account, trials=5)["id"] for _ in range(3)]
    body = client.get("/v1/evaluations", headers=auth(account)).get_json()
    assert [e["id"] for e in body["data"]] == ids[::-1]
    assert set(body["data"][0]) == EVALUATION_KEYS
    assert body["pagination"] == {
        "mode": "cursor",
        "limit": 50,
        "has_more": False,
        "next_cursor": None,
    }


def test_list_filters_by_status_and_suite(client, conn, account, suite):
    suites.create(conn, "quick-check", "Quick check", "l4", 1, 50, 600)
    first = order(client, account)
    second = order(client, account, suite="quick-check")
    client.post(f"/v1/evaluations/{first['id']}/cancel", headers=auth(account))
    headers = auth(account)
    cancelled = client.get("/v1/evaluations?status=cancelled", headers=headers).get_json()
    assert [e["id"] for e in cancelled["data"]] == [first["id"]]
    quick = client.get("/v1/evaluations?suite=quick-check&status=queued", headers=headers)
    assert [e["id"] for e in quick.get_json()["data"]] == [second["id"]]
    assert client.get("/v1/evaluations?suite=nope", headers=headers).get_json()["data"] == []


@pytest.mark.parametrize(
    "query, code",
    [
        ("status=exploded", "invalid_filter"),
        ("sort=account_id", "invalid_sort"),
        ("sort=gpu_type", "invalid_sort"),
        ("limit=abc", "invalid_parameter"),
        ("limit=0", "invalid_parameter"),
        ("page=0", "invalid_parameter"),
        ("cursor=!!!", "invalid_cursor"),
        ("sort=priority&cursor=aWQ6MQ", "invalid_cursor"),
    ],
)
def test_list_rejects_bad_parameters(client, account, query, code):
    response = client.get(f"/v1/evaluations?{query}", headers=auth(account))
    assert (response.status_code, error_code(response)) == (400, code)


def test_cursor_pagination_walks_every_evaluation_once(client, account, suite):
    ids = [order(client, account, trials=5)["id"] for _ in range(5)]
    seen, cursor, pages = [], None, 0
    while True:
        url = "/v1/evaluations?limit=2" + (f"&cursor={cursor}" if cursor else "")
        body = client.get(url, headers=auth(account)).get_json()
        seen += [e["id"] for e in body["data"]]
        pages += 1
        cursor = body["pagination"]["next_cursor"]
        if not body["pagination"]["has_more"]:
            break
    assert (seen, pages, cursor) == (ids[::-1], 3, None)


def test_cursor_pagination_ascending(client, account, suite):
    ids = [order(client, account, trials=5)["id"] for _ in range(3)]
    first = client.get("/v1/evaluations?sort=id&limit=2", headers=auth(account)).get_json()
    assert [e["id"] for e in first["data"]] == ids[:2]
    cursor = first["pagination"]["next_cursor"]
    rest = client.get(f"/v1/evaluations?sort=id&limit=2&cursor={cursor}", headers=auth(account))
    assert [e["id"] for e in rest.get_json()["data"]] == ids[2:]


def test_cursor_does_not_leak_other_accounts_evaluations(client, account, other, suite):
    order(client, other, trials=5)
    mine = [order(client, account, trials=5)["id"] for _ in range(2)]
    order(client, other, trials=5)
    first = client.get("/v1/evaluations?limit=1", headers=auth(account)).get_json()
    cursor = first["pagination"]["next_cursor"]
    second = client.get(
        f"/v1/evaluations?limit=1&cursor={cursor}", headers=auth(account)
    ).get_json()
    assert [first["data"][0]["id"], second["data"][0]["id"]] == mine[::-1]
    assert second["pagination"]["has_more"] is False


def test_page_pagination_reports_totals(client, account, suite):
    ids = [order(client, account, trials=5)["id"] for _ in range(5)]
    body = client.get("/v1/evaluations?page=2&per_page=2", headers=auth(account)).get_json()
    assert [e["id"] for e in body["data"]] == [ids[2], ids[1]]
    assert body["pagination"] == {
        "mode": "page",
        "page": 2,
        "per_page": 2,
        "total": 5,
        "total_pages": 3,
    }
    beyond = client.get("/v1/evaluations?page=9&per_page=2", headers=auth(account)).get_json()
    assert beyond["data"] == []


def test_sorting_by_another_column_uses_pages(client, account, suite):
    low = order(client, account, trials=30, priority=-2)
    high = order(client, account, trials=10, priority=5)
    mid = order(client, account, trials=20, priority=1)
    body = client.get("/v1/evaluations?sort=-priority", headers=auth(account)).get_json()
    assert [e["id"] for e in body["data"]] == [high["id"], mid["id"], low["id"]]
    assert body["pagination"]["mode"] == "page"
    by_size = client.get("/v1/evaluations?sort=trials_requested", headers=auth(account))
    assert [e["trials_requested"] for e in by_size.get_json()["data"]] == [10, 20, 30]


def test_limit_is_capped(client, account, suite, monkeypatch):
    monkeypatch.setenv("PLENTIFUL_API_MAX_PAGE_SIZE", "2")
    for _ in range(3):
        order(client, account, trials=5)
    body = client.get("/v1/evaluations?limit=500", headers=auth(account)).get_json()
    assert (len(body["data"]), body["pagination"]["limit"]) == (2, 2)


# -- idempotency ------------------------------------------------------------


def _post(client, account, key, **overrides):
    body = {"suite": "swe-long-horizon", "model_name": "acme-coder-v3", "trials": 25}
    body.update(overrides)
    headers = {**auth(account), "Idempotency-Key": key}
    return client.post("/v1/evaluations", json=body, headers=headers)


def test_same_key_returns_the_original_evaluation(client, conn, account, suite):
    first = _post(client, account, "retry-1")
    second = _post(client, account, "retry-1")
    assert (first.status_code, first.headers["Idempotent-Replay"]) == (201, "false")
    assert (second.status_code, second.headers["Idempotent-Replay"]) == (200, "true")
    assert second.get_json()["data"]["id"] == first.get_json()["data"]["id"]
    assert conn.execute("SELECT COUNT(*) FROM evaluations").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 3
    row = conn.execute("SELECT * FROM api_idempotency_keys").fetchone()
    assert (row["key"], row["evaluation_id"]) == ("retry-1", first.get_json()["data"]["id"])


def test_replay_shows_the_evaluations_current_state(client, account, suite):
    first = _post(client, account, "retry-1").get_json()["data"]
    tick(client)
    replay = _post(client, account, "retry-1").get_json()["data"]
    assert (replay["id"], replay["status"]) == (first["id"], "running")


def test_default_priority_and_explicit_zero_are_the_same_request(client, account, suite):
    first = _post(client, account, "retry-1")
    second = _post(client, account, "retry-1", priority=0)
    assert second.status_code == 200
    assert second.get_json()["data"]["id"] == first.get_json()["data"]["id"]


def test_different_keys_create_different_evaluations(client, account, suite):
    first = _post(client, account, "a").get_json()["data"]
    second = _post(client, account, "b").get_json()["data"]
    assert first["id"] != second["id"]


def test_keys_are_scoped_to_the_account(client, conn, account, other, suite):
    mine = _post(client, account, "shared-key")
    theirs = _post(client, other, "shared-key")
    assert theirs.status_code == 201
    assert theirs.get_json()["data"]["id"] != mine.get_json()["data"]["id"]
    owners = conn.execute("SELECT account_id FROM evaluations ORDER BY id").fetchall()
    assert [r[0] for r in owners] == [account.id, other.id]


def test_keys_are_scoped_to_the_api_key(client, conn, account, suite):
    first = _post(client, account, "nightly")
    row = conn.execute("SELECT * FROM api_idempotency_keys").fetchone()
    assert row["api_key_sha256"] == hashlib.sha256(account.api_key.encode()).hexdigest()
    conn.execute("UPDATE accounts SET api_key = 'pk_live_replaced' WHERE id = ?", (account.id,))
    conn.commit()
    clock.advance(300)  # past the key cache
    replaced = accounts.get(conn, account.id)
    second = _post(client, replaced, "nightly")
    assert second.status_code == 201
    assert second.get_json()["data"]["id"] != first.get_json()["data"]["id"]
    assert _post(client, replaced, "nightly").status_code == 200


def test_same_key_with_a_different_body_is_422(client, conn, account, suite):
    _post(client, account, "retry-1")
    response = _post(client, account, "retry-1", trials=40)
    assert (response.status_code, error_code(response)) == (422, "idempotency_key_reused")
    assert conn.execute("SELECT COUNT(*) FROM evaluations").fetchone()[0] == 1


def test_rejected_submission_does_not_burn_the_key(client, conn, account, suite):
    assert _post(client, account, "retry-1", trials=9999).status_code == 400
    assert conn.execute("SELECT COUNT(*) FROM api_idempotency_keys").fetchone()[0] == 0
    assert _post(client, account, "retry-1").status_code == 201


def test_blank_or_oversized_key_is_400(client, account, suite):
    assert _post(client, account, "  ").status_code == 400
    response = _post(client, account, "k" * 256)
    assert (response.status_code, error_code(response)) == (400, "invalid_idempotency_key")


def test_migration_0011_puts_old_keys_down_to_the_accounts_key(client, conn, account, suite):
    first = _post(client, account, "retry-1").get_json()["data"]
    steps = len([v for v in migrate.applied(conn) if v >= "0011"])
    migrate.downgrade(conn, steps=steps)
    assert "api_key_sha256" not in db.columns(conn, "api_idempotency_keys")
    migrate.upgrade(conn)
    row = conn.execute("SELECT * FROM api_idempotency_keys").fetchone()
    assert (row["key"], row["evaluation_id"]) == ("retry-1", first["id"])
    assert row["api_key_sha256"] == hashlib.sha256(account.api_key.encode()).hexdigest()
    assert _post(client, account, "retry-1").status_code == 200
