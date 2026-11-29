"""Fixtures and helpers shared by the tests/test_api_*.py files."""

import pytest

from plentiful import accounts, suites
from plentiful.api import create_app

ADMIN_TOKEN = "adm_test_token"
ADMIN = {"Authorization": f"Bearer {ADMIN_TOKEN}"}


def auth(account):
    return {"Authorization": f"Bearer {account.api_key}"}


@pytest.fixture
def client(conn, monkeypatch):
    monkeypatch.setenv("PLENTIFUL_ADMIN_TOKEN", ADMIN_TOKEN)
    app = create_app()
    app.testing = True
    return app.test_client()


@pytest.fixture
def other(conn):
    return accounts.create(conn, "Globex", "it@globex.test")


@pytest.fixture
def suite(conn, fleet):
    """Two a10g GPUs and ten trials per shard; the fleet runs four shards at once."""
    return suites.create(
        conn,
        "swe-long-horizon",
        "Long-horizon SWE",
        gpu_type="a10g",
        gpus_per_shard=2,
        trials_per_shard=10,
        shard_runtime_s=3600,
        description="Multi-hour software engineering tasks.",
    )


def order(client, account, **overrides):
    """Submit an evaluation as a customer and return it."""
    body = {"suite": "swe-long-horizon", "model_name": "acme-coder-v3", "trials": 25}
    body.update(overrides)
    response = client.post("/v1/evaluations", json=body, headers=auth(account))
    assert response.status_code == 201, response.get_json()
    return response.get_json()["data"]


def show(client, account, evaluation_id):
    response = client.get(f"/v1/evaluations/{evaluation_id}", headers=auth(account))
    assert response.status_code == 200, response.get_json()
    return response.get_json()["data"]


def tick(client):
    response = client.post("/v1/admin/scheduler/tick", headers=ADMIN)
    assert response.status_code == 200, response.get_json()
    return response.get_json()["data"]


def shard_jobs(client, evaluation_id, status="running"):
    """Ids of an evaluation's jobs in ``status``, oldest first."""
    response = client.get(
        f"/v1/admin/jobs?evaluation_id={evaluation_id}&status={status}&sort=id", headers=ADMIN
    )
    assert response.status_code == 200, response.get_json()
    return [job["id"] for job in response.get_json()["data"]]


def report(client, job_id, passed):
    """Report a shard result as a worker would. Returns the evaluation."""
    response = client.post(
        f"/v1/admin/jobs/{job_id}/result", json={"trials_passed": passed}, headers=ADMIN
    )
    assert response.status_code == 200, response.get_json()
    return response.get_json()["evaluation"]


def error_code(response):
    return response.get_json()["error"]["code"]
