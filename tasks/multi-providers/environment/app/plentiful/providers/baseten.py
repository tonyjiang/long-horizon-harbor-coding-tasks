"""Baseten client for dedicated GPU capacity.

A stand-in that behaves like the slice of Baseten we will use. Baseten does
not hand out single machines: we create one *deployment* of a hardware SKU
with a number of replicas, and each replica is one GPU. There are no regions
or zones to choose.

State lives in a JSON file, like the EC2 stand-in, so every process sees the
same fleet. ``set_capacity`` and ``fail_replica`` are rehearsal hooks.

Nothing in the control plane calls this module yet.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .. import clock, config

SKUS = {"a10g": "A10Gx1", "h100": "H100x1"}
STATE_FILE = "baseten_state.json"

ACTIVE = "ACTIVE"
FAILED = "FAILED"
DELETED = "DELETED"


class BasetenError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(f"{status_code} {detail}")
        self.status_code = status_code
        self.detail = detail


class BasetenClient:
    def __init__(self, workspace: str, state_path: Path):
        self.workspace = workspace
        self.state_path = Path(state_path)

    def _load(self) -> dict:
        if not self.state_path.exists():
            return {"seq": 0, "deployments": {}, "capacity": {}}
        return json.loads(self.state_path.read_text())

    def _save(self, state: dict) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=1, sort_keys=True))
        tmp.replace(self.state_path)

    def _new_id(self, prefix: str, seq: int) -> str:
        digest = hashlib.sha1(f"{self.workspace}:{prefix}:{seq}".encode())
        return f"{prefix}_{digest.hexdigest()[:10]}"

    @staticmethod
    def _live_replicas(state: dict, sku: str) -> int:
        return sum(
            1
            for dep in state["deployments"].values()
            if dep["sku"] == sku
            for rep in dep["replicas"]
            if rep["status"] == ACTIVE
        )

    def create_deployment(
        self, sku: str, replicas: int, metadata: dict[str, str] | None = None
    ) -> dict:
        """Create a deployment with ``replicas`` GPUs of ``sku``, all or nothing."""
        if sku not in SKUS.values():
            raise BasetenError(422, f"unknown sku {sku}")
        if replicas < 1:
            raise BasetenError(422, "replicas must be at least 1")
        state = self._load()
        limit = state["capacity"].get(sku)
        if limit is not None and self._live_replicas(state, sku) + replicas > limit:
            raise BasetenError(409, "capacity_unavailable")

        state["seq"] += 1
        deployment_id = self._new_id("dep", state["seq"])
        now = clock.now_iso()
        deployment = {
            "deployment_id": deployment_id,
            "sku": sku,
            "status": ACTIVE,
            "created_at": now,
            "deleted_at": None,
            "metadata": dict(metadata or {}),
            "replicas": [],
        }
        for _ in range(replicas):
            state["seq"] += 1
            deployment["replicas"].append(
                {"replica_id": self._new_id("rep", state["seq"]), "status": ACTIVE}
            )
        state["deployments"][deployment_id] = deployment
        self._save(state)
        return json.loads(json.dumps(deployment))

    def get_deployment(self, deployment_id: str) -> dict:
        state = self._load()
        if deployment_id not in state["deployments"]:
            raise BasetenError(404, f"no deployment {deployment_id}")
        return json.loads(json.dumps(state["deployments"][deployment_id]))

    def list_deployments(self) -> list[dict]:
        return json.loads(json.dumps(list(self._load()["deployments"].values())))

    def delete_deployment(self, deployment_id: str) -> None:
        """Delete a deployment and all its replicas. Deleting twice is a 404."""
        state = self._load()
        deployment = state["deployments"].get(deployment_id)
        if deployment is None or deployment["status"] == DELETED:
            raise BasetenError(404, f"no deployment {deployment_id}")
        deployment["status"] = DELETED
        deployment["deleted_at"] = clock.now_iso()
        for replica in deployment["replicas"]:
            replica["status"] = DELETED
        self._save(state)

    # -- rehearsal hooks ----------------------------------------------------

    def set_capacity(self, sku: str, limit: int | None) -> None:
        """Cap how many replicas of a SKU can be live. ``None`` removes the cap."""
        state = self._load()
        if limit is None:
            state["capacity"].pop(sku, None)
        else:
            state["capacity"][sku] = limit
        self._save(state)

    def fail_replica(self, replica_id: str) -> None:
        """Kill one replica from Baseten's side. Its deployment becomes FAILED."""
        state = self._load()
        for deployment in state["deployments"].values():
            for replica in deployment["replicas"]:
                if replica["replica_id"] == replica_id:
                    replica["status"] = FAILED
                    if deployment["status"] == ACTIVE:
                        deployment["status"] = FAILED
                    self._save(state)
                    return
        raise BasetenError(404, f"no replica {replica_id}")


def get_client(settings: config.Settings | None = None) -> BasetenClient:
    settings = settings or config.load()
    return BasetenClient("plentiful", settings.var_dir / STATE_FILE)
