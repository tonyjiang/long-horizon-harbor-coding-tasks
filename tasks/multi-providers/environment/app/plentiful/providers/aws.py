"""EC2 client.

This is a stand-in that behaves like the slice of EC2 we use: launch,
terminate and describe GPU instances. Its state lives in a JSON file so that
the API server, the scheduler and the CLI all see the same fleet.

The ``set_capacity`` and ``interrupt`` methods do not exist on real EC2. They
let operators and tests rehearse a capacity shortage or a lost instance.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from .. import clock, config

KNOWN_INSTANCE_TYPES = ("g5.xlarge", "g6.xlarge", "p5.4xlarge")
AZ_SUFFIXES = ("a", "b", "c")

_ARN_RE = re.compile(
    r"^arn:aws:ec2:(?P<region>[a-z0-9-]+):(?P<account>\d{12}):instance/(?P<id>i-[0-9a-f]{17})$"
)


class AwsError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def instance_arn(region: str, account_id: str, instance_id: str) -> str:
    return f"arn:aws:ec2:{region}:{account_id}:instance/{instance_id}"


def parse_arn(arn: str) -> dict[str, str]:
    match = _ARN_RE.match(arn)
    if not match:
        raise ValueError(f"not an EC2 instance ARN: {arn!r}")
    return {
        "region": match["region"],
        "account_id": match["account"],
        "instance_id": match["id"],
    }


class AwsClient:
    def __init__(self, region: str, account_id: str, state_path: Path):
        self.region = region
        self.account_id = account_id
        self.state_path = Path(state_path)

    # -- state file ---------------------------------------------------------

    def _load(self) -> dict:
        if not self.state_path.exists():
            return {"seq": 0, "instances": {}, "capacity": {}}
        return json.loads(self.state_path.read_text())

    def _save(self, state: dict) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=1, sort_keys=True))
        tmp.replace(self.state_path)

    def _new_instance_id(self, seq: int) -> str:
        digest = hashlib.sha1(f"{self.account_id}:{self.region}:{seq}".encode())
        return "i-" + digest.hexdigest()[:17]

    # -- EC2 calls ----------------------------------------------------------

    def availability_zones(self) -> list[str]:
        return [self.region + suffix for suffix in AZ_SUFFIXES]

    def run_instances(
        self,
        instance_type: str,
        count: int,
        az: str | None = None,
        tags: dict[str, str] | None = None,
    ) -> list[dict]:
        """Launch ``count`` instances, all or nothing."""
        if instance_type not in KNOWN_INSTANCE_TYPES:
            raise AwsError("InvalidParameterValue", f"bad instance type {instance_type}")
        if count < 1:
            raise AwsError("InvalidParameterValue", "count must be at least 1")
        az = az or self.availability_zones()[0]
        if az not in self.availability_zones():
            raise AwsError("InvalidParameterValue", f"bad availability zone {az}")

        state = self._load()
        limit = state["capacity"].get(instance_type)
        running = sum(
            1
            for inst in state["instances"].values()
            if inst["instance_type"] == instance_type and inst["state"] == "running"
        )
        if limit is not None and running + count > limit:
            raise AwsError(
                "InsufficientInstanceCapacity",
                f"cannot launch {count} x {instance_type} in {self.region}",
            )

        launched = []
        for _ in range(count):
            state["seq"] += 1
            instance_id = self._new_instance_id(state["seq"])
            instance = {
                "instance_id": instance_id,
                "arn": instance_arn(self.region, self.account_id, instance_id),
                "instance_type": instance_type,
                "az": az,
                "state": "running",
                "state_reason": None,
                "launched_at": clock.now_iso(),
                "terminated_at": None,
                "tags": dict(tags or {}),
            }
            state["instances"][instance_id] = instance
            launched.append(dict(instance))
        self._save(state)
        return launched

    def terminate_instances(self, instance_ids: list[str]) -> list[str]:
        """Terminate instances. Terminating a dead instance is not an error."""
        state = self._load()
        for instance_id in instance_ids:
            if instance_id not in state["instances"]:
                raise AwsError("InvalidInstanceID.NotFound", instance_id)
        for instance_id in instance_ids:
            instance = state["instances"][instance_id]
            if instance["state"] == "running":
                instance["state"] = "terminated"
                instance["state_reason"] = "Client.UserInitiatedShutdown"
                instance["terminated_at"] = clock.now_iso()
        self._save(state)
        return list(instance_ids)

    def describe_instances(self, instance_ids: list[str] | None = None) -> list[dict]:
        state = self._load()
        if instance_ids is None:
            return [dict(i) for i in state["instances"].values()]
        missing = [i for i in instance_ids if i not in state["instances"]]
        if missing:
            raise AwsError("InvalidInstanceID.NotFound", ", ".join(missing))
        return [dict(state["instances"][i]) for i in instance_ids]

    # -- rehearsal hooks ----------------------------------------------------

    def set_capacity(self, instance_type: str, limit: int | None) -> None:
        """Cap how many instances of a type can run. ``None`` removes the cap."""
        state = self._load()
        if limit is None:
            state["capacity"].pop(instance_type, None)
        else:
            state["capacity"][instance_type] = limit
        self._save(state)

    def interrupt(self, instance_id: str, reason: str = "Server.InternalError") -> None:
        """Kill an instance from the AWS side, as a hardware fault would."""
        state = self._load()
        if instance_id not in state["instances"]:
            raise AwsError("InvalidInstanceID.NotFound", instance_id)
        instance = state["instances"][instance_id]
        instance["state"] = "terminated"
        instance["state_reason"] = reason
        instance["terminated_at"] = clock.now_iso()
        self._save(state)


def get_client(settings: config.Settings | None = None) -> AwsClient:
    settings = settings or config.load()
    return AwsClient(settings.aws_region, settings.aws_account_id, settings.aws_state_path)
