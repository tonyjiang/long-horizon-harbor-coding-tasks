"""Fireworks client for reserved GPU nodes.

A stand-in that behaves like the slice of Fireworks we will use. We reserve
*nodes*, one GPU each, of a named accelerator in a region. Fireworks has
regions but no availability zones. A node is addressed by its full resource
name, ``accounts/<account>/nodes/<id>``.

State lives in a JSON file, like the EC2 stand-in. ``set_capacity`` and
``preempt`` are rehearsal hooks.

Nothing in the control plane calls this module yet.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .. import clock, config

ACCELERATORS = {"l4": "NVIDIA_L4_24GB", "h100": "NVIDIA_H100_80GB"}
REGIONS = ("eu-frankfurt-1", "us-iowa-1")
STATE_FILE = "fireworks_state.json"

READY = "READY"
RELEASED = "RELEASED"
PREEMPTED = "PREEMPTED"


class FireworksError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class FireworksClient:
    def __init__(self, account: str, state_path: Path):
        self.account = account
        self.state_path = Path(state_path)

    def _load(self) -> dict:
        if not self.state_path.exists():
            return {"seq": 0, "nodes": {}, "capacity": {}}
        return json.loads(self.state_path.read_text())

    def _save(self, state: dict) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=1, sort_keys=True))
        tmp.replace(self.state_path)

    def _new_name(self, seq: int) -> str:
        digest = hashlib.sha1(f"{self.account}:{seq}".encode())
        return f"accounts/{self.account}/nodes/n-{digest.hexdigest()[:12]}"

    def regions(self) -> list[str]:
        return list(REGIONS)

    def reserve_nodes(
        self,
        accelerator: str,
        count: int,
        region: str,
        labels: dict[str, str] | None = None,
    ) -> list[dict]:
        """Reserve ``count`` nodes in one region, all or nothing."""
        if accelerator not in ACCELERATORS.values():
            raise FireworksError("INVALID_ARGUMENT", f"unknown accelerator {accelerator}")
        if count < 1:
            raise FireworksError("INVALID_ARGUMENT", "count must be at least 1")
        if region not in REGIONS:
            raise FireworksError("INVALID_ARGUMENT", f"unknown region {region}")
        state = self._load()
        limit = state["capacity"].get(accelerator)
        ready = sum(
            1
            for node in state["nodes"].values()
            if node["accelerator"] == accelerator and node["state"] == READY
        )
        if limit is not None and ready + count > limit:
            raise FireworksError(
                "RESOURCE_EXHAUSTED", f"cannot reserve {count} x {accelerator}"
            )

        reserved = []
        for _ in range(count):
            state["seq"] += 1
            name = self._new_name(state["seq"])
            node = {
                "name": name,
                "accelerator": accelerator,
                "region": region,
                "state": READY,
                "create_time": clock.now_iso(),
                "release_time": None,
                "labels": dict(labels or {}),
            }
            state["nodes"][name] = node
            reserved.append(dict(node))
        self._save(state)
        return reserved

    def release_nodes(self, names: list[str]) -> None:
        """Release nodes. Releasing a node that is no longer READY is not an error."""
        state = self._load()
        for name in names:
            if name not in state["nodes"]:
                raise FireworksError("NOT_FOUND", name)
        for name in names:
            node = state["nodes"][name]
            if node["state"] == READY:
                node["state"] = RELEASED
                node["release_time"] = clock.now_iso()
        self._save(state)

    def list_nodes(self, names: list[str] | None = None) -> list[dict]:
        state = self._load()
        if names is None:
            return [dict(n) for n in state["nodes"].values()]
        missing = [n for n in names if n not in state["nodes"]]
        if missing:
            raise FireworksError("NOT_FOUND", ", ".join(missing))
        return [dict(state["nodes"][n]) for n in names]

    # -- rehearsal hooks ----------------------------------------------------

    def set_capacity(self, accelerator: str, limit: int | None) -> None:
        """Cap how many nodes of an accelerator can be READY. ``None`` removes the cap."""
        state = self._load()
        if limit is None:
            state["capacity"].pop(accelerator, None)
        else:
            state["capacity"][accelerator] = limit
        self._save(state)

    def preempt(self, name: str) -> None:
        """Take a node away from Fireworks' side."""
        state = self._load()
        if name not in state["nodes"]:
            raise FireworksError("NOT_FOUND", name)
        node = state["nodes"][name]
        node["state"] = PREEMPTED
        node["release_time"] = clock.now_iso()
        self._save(state)


def get_client(settings: config.Settings | None = None) -> FireworksClient:
    settings = settings or config.load()
    return FireworksClient("plentiful", settings.var_dir / STATE_FILE)
