import pytest

from plentiful.providers import baseten as baseten_mod
from plentiful.providers.baseten import BasetenError


@pytest.fixture
def baseten():
    return baseten_mod.get_client()


def test_create_deployment_returns_one_replica_per_gpu(baseten):
    deployment = baseten.create_deployment("A10Gx1", 3, metadata={"plentiful:job": "7"})
    assert deployment["deployment_id"].startswith("dep_")
    assert deployment["status"] == "ACTIVE"
    assert [r["status"] for r in deployment["replicas"]] == ["ACTIVE"] * 3
    assert len({r["replica_id"] for r in deployment["replicas"]}) == 3
    assert deployment["metadata"] == {"plentiful:job": "7"}


def test_state_is_shared_between_clients(baseten):
    deployment = baseten.create_deployment("H100x1", 1)
    other = baseten_mod.get_client()
    assert other.get_deployment(deployment["deployment_id"])["status"] == "ACTIVE"


def test_unknown_sku_rejected(baseten):
    with pytest.raises(BasetenError) as excinfo:
        baseten.create_deployment("L4x1", 1)
    assert excinfo.value.status_code == 422


def test_capacity_limit_is_all_or_nothing(baseten):
    baseten.set_capacity("H100x1", 2)
    baseten.create_deployment("H100x1", 1)
    with pytest.raises(BasetenError) as excinfo:
        baseten.create_deployment("H100x1", 2)
    assert (excinfo.value.status_code, excinfo.value.detail) == (409, "capacity_unavailable")
    assert len(baseten.list_deployments()) == 1


def test_deleting_frees_capacity(baseten):
    baseten.set_capacity("A10Gx1", 2)
    first = baseten.create_deployment("A10Gx1", 2)
    baseten.delete_deployment(first["deployment_id"])
    assert baseten.get_deployment(first["deployment_id"])["status"] == "DELETED"
    baseten.create_deployment("A10Gx1", 2)


def test_delete_twice_is_not_found(baseten):
    deployment = baseten.create_deployment("A10Gx1", 1)
    baseten.delete_deployment(deployment["deployment_id"])
    with pytest.raises(BasetenError) as excinfo:
        baseten.delete_deployment(deployment["deployment_id"])
    assert excinfo.value.status_code == 404


def test_failed_replica_fails_the_deployment(baseten):
    deployment = baseten.create_deployment("A10Gx1", 2)
    baseten.fail_replica(deployment["replicas"][1]["replica_id"])
    after = baseten.get_deployment(deployment["deployment_id"])
    assert after["status"] == "FAILED"
    assert [r["status"] for r in after["replicas"]] == ["ACTIVE", "FAILED"]


def test_failed_deployment_can_still_be_deleted(baseten):
    deployment = baseten.create_deployment("A10Gx1", 1)
    baseten.fail_replica(deployment["replicas"][0]["replica_id"])
    baseten.delete_deployment(deployment["deployment_id"])
    assert baseten.get_deployment(deployment["deployment_id"])["status"] == "DELETED"
