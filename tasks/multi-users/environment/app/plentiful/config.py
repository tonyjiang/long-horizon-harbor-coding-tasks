"""Runtime settings, read from the environment.

Call ``load()`` wherever settings are needed. It is cheap, and reading the
environment on each call keeps tests and one-off scripts honest.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Settings:
    var_dir: Path
    db_path: Path
    aws_region: str
    aws_account_id: str
    aws_state_path: Path
    max_start_attempts: int
    ops_email: str
    low_quota_threshold: int
    aws_bills_dir: Path
    legacy_costing: bool
    cost_rate_sources: tuple[str, ...]
    zone_health_window_days: int
    zone_loss_threshold_percent: int
    zone_health_min_instances: int
    webhooks_dir: Path


def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def load() -> Settings:
    var_dir = Path(os.environ.get("PLENTIFUL_VAR_DIR", BASE_DIR / "var"))
    return Settings(
        var_dir=var_dir,
        db_path=Path(os.environ.get("PLENTIFUL_DB", var_dir / "plentiful.db")),
        aws_region=os.environ.get("PLENTIFUL_AWS_REGION", "us-east-1"),
        aws_account_id=os.environ.get("PLENTIFUL_AWS_ACCOUNT_ID", "481516234200"),
        aws_state_path=Path(
            os.environ.get("PLENTIFUL_AWS_STATE", var_dir / "aws_state.json")
        ),
        max_start_attempts=int(os.environ.get("PLENTIFUL_MAX_START_ATTEMPTS", "3")),
        ops_email=os.environ.get("PLENTIFUL_OPS_EMAIL", "ops@plentiful.ai"),
        low_quota_threshold=int(os.environ.get("PLENTIFUL_LOW_QUOTA_THRESHOLD", "2")),
        aws_bills_dir=Path(os.environ.get("PLENTIFUL_AWS_BILLS_DIR", var_dir / "aws-bills")),
        # Cost every job at the on-demand list price and keep commitments off
        # the books, as we did before 0.9. Finance still uses it to reproduce
        # figures they reported in 2025.
        legacy_costing=_flag("PLENTIFUL_LEGACY_COSTING"),
        # Names in costs.rates.SOURCES, asked in this order for each job.
        cost_rate_sources=tuple(
            name.strip()
            for name in os.environ.get(
                "PLENTIFUL_COST_RATE_SOURCES", "reserved,on_demand"
            ).split(",")
            if name.strip()
        ),
        zone_health_window_days=int(os.environ.get("PLENTIFUL_ZONE_HEALTH_WINDOW_DAYS", "7")),
        zone_loss_threshold_percent=int(
            os.environ.get("PLENTIFUL_ZONE_LOSS_THRESHOLD_PERCENT", "5")
        ),
        zone_health_min_instances=int(
            os.environ.get("PLENTIFUL_ZONE_HEALTH_MIN_INSTANCES", "20")
        ),
        # Webhook requests are written here, one file per delivery (see webhooks).
        webhooks_dir=Path(os.environ.get("PLENTIFUL_WEBHOOKS_DIR", var_dir / "webhooks")),
    )
