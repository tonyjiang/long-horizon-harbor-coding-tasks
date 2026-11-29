"""One row per API request."""

from __future__ import annotations

from .. import clock
from ..db import transaction


def write(
    conn,
    method: str,
    path: str,
    account_id: int | None,
    actor: str,
    status: int,
    duration_ms: int,
) -> None:
    with transaction(conn):
        conn.execute(
            "INSERT INTO api_request_log (method, path, account_id, actor, status,"
            " duration_ms, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (method, path, account_id, actor, status, duration_ms, clock.now_iso()),
        )

