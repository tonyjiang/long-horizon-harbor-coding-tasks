"""The GPU types Plentiful sells, and the EC2 instance type behind each.

Every instance type here carries exactly one GPU, so a job that asks for
four GPUs gets four instances.
"""

from __future__ import annotations

from dataclasses import dataclass


class UnknownGpuType(ValueError):
    pass


@dataclass(frozen=True)
class GpuType:
    name: str
    display_name: str
    instance_type: str
    vram_gb: int


CATALOG: dict[str, GpuType] = {
    "a10g": GpuType("a10g", "NVIDIA A10G", "g5.xlarge", 24),
    "l4": GpuType("l4", "NVIDIA L4", "g6.xlarge", 24),
    "h100": GpuType("h100", "NVIDIA H100", "p5.4xlarge", 80),
}

_BY_INSTANCE_TYPE = {g.instance_type: g for g in CATALOG.values()}


def get(name: str) -> GpuType:
    try:
        return CATALOG[name]
    except KeyError:
        raise UnknownGpuType(f"unknown gpu type: {name!r}") from None


def names() -> list[str]:
    return sorted(CATALOG)


def instance_type_for(name: str) -> str:
    return get(name).instance_type


def gpu_type_for_instance(instance_type: str) -> str:
    try:
        return _BY_INSTANCE_TYPE[instance_type].name
    except KeyError:
        raise UnknownGpuType(f"no gpu type uses {instance_type!r}") from None
