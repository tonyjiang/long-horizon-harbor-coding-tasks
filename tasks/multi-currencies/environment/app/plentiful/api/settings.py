"""API settings, read from the environment the same way as ``plentiful.config``."""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class ApiSettings:
    admin_token: str | None
    default_page_size: int
    max_page_size: int


def load() -> ApiSettings:
    return ApiSettings(
        admin_token=os.environ.get("PLENTIFUL_ADMIN_TOKEN") or None,
        default_page_size=int(os.environ.get("PLENTIFUL_API_PAGE_SIZE", "50")),
        max_page_size=int(os.environ.get("PLENTIFUL_API_MAX_PAGE_SIZE", "200")),
    )
