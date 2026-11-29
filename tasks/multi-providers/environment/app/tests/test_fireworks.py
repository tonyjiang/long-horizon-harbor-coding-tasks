import pytest

from plentiful.providers import fireworks as fireworks_mod
from plentiful.providers.fireworks import FireworksError


@pytest.fixture
def fireworks():
    return fireworks_mod.get_client()


def test_reserve_nodes_returns_ready_nodes_in_the_region(fireworks):
    nodes = fireworks.reserve_nodes("NVIDIA_H100_80GB", 2, "us-iowa-1", labels={"job": "9"})
    assert len(nodes) == 2
    assert {n["state"] for n in nodes} == {"READY"}
    assert {n["region"] for n in nodes} == {"us-iowa-1"}
    assert all(n["name"].startswith("accounts/plentiful/nodes/n-") for n in nodes)
    assert len({n["name"] for n in nodes}) == 2


def test_state_is_shared_between_clients(fireworks):
    node = fireworks.reserve_nodes("NVIDIA_L4_24GB", 1, "eu-frankfurt-1")[0]
    other = fireworks_mod.get_client()
    assert other.list_nodes([node["name"]])[0]["state"] == "READY"


def test_unknown_accelerator_and_region_rejected(fireworks):
    with pytest.raises(FireworksError) as excinfo:
        fireworks.reserve_nodes("NVIDIA_A10G_24GB", 1, "us-iowa-1")
    assert excinfo.value.code == "INVALID_ARGUMENT"
    with pytest.raises(FireworksError):
        fireworks.reserve_nodes("NVIDIA_L4_24GB", 1, "us-east-1")


def test_capacity_limit_is_all_or_nothing_across_regions(fireworks):
    fireworks.set_capacity("NVIDIA_H100_80GB", 2)
    fireworks.reserve_nodes("NVIDIA_H100_80GB", 1, "us-iowa-1")
    with pytest.raises(FireworksError) as excinfo:
        fireworks.reserve_nodes("NVIDIA_H100_80GB", 2, "eu-frankfurt-1")
    assert excinfo.value.code == "RESOURCE_EXHAUSTED"
    assert len(fireworks.list_nodes()) == 1


def test_release_is_idempotent_and_frees_capacity(fireworks):
    fireworks.set_capacity("NVIDIA_L4_24GB", 1)
    name = fireworks.reserve_nodes("NVIDIA_L4_24GB", 1, "us-iowa-1")[0]["name"]
    fireworks.release_nodes([name])
    fireworks.release_nodes([name])
    assert fireworks.list_nodes([name])[0]["state"] == "RELEASED"
    fireworks.reserve_nodes("NVIDIA_L4_24GB", 1, "us-iowa-1")


def test_release_unknown_node_fails(fireworks):
    with pytest.raises(FireworksError) as excinfo:
        fireworks.release_nodes(["accounts/plentiful/nodes/n-000000000000"])
    assert excinfo.value.code == "NOT_FOUND"


def test_preempted_node_stays_preempted_when_released(fireworks):
    name = fireworks.reserve_nodes("NVIDIA_H100_80GB", 1, "us-iowa-1")[0]["name"]
    fireworks.preempt(name)
    fireworks.release_nodes([name])
    assert fireworks.list_nodes([name])[0]["state"] == "PREEMPTED"
