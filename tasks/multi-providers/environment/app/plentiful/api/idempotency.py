"""Idempotent evaluation submission.

A client that retries ``POST /v1/evaluations`` with the same ``Idempotency-Key``
gets the evaluation it ordered the first time. Keys are scoped to the account.
"""

from __future__ import annotations

import hashlib
import json

from .. import clock, evaluations
from ..db import transaction
from .errors import ApiError

MAX_KEY_LENGTH = 255


def request_hash(params: dict) -> str:
    return hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()


def find(conn, account_id: int, key: str):
    return conn.execute(
        "SELECT * FROM api_idempotency_keys WHERE account_id = ? AND key = ?",
        (account_id, key),
    ).fetchone()


def submit_once(
    conn, account_id: int, key: str, params: dict
) -> tuple[evaluations.Evaluation, bool]:
    """Submit an evaluation unless this key already did. Returns ``(evaluation, replayed)``."""
    key = key.strip()
    if not key or len(key) > MAX_KEY_LENGTH:
        raise ApiError(
            400, "invalid_idempotency_key", "Idempotency-Key must be 1 to 255 characters"
        )
    digest = request_hash(params)
    with transaction(conn):
        existing = find(conn, account_id, key)
        if existing is not None:
            if existing["request_hash"] != digest:
                raise ApiError(
                    422,
                    "idempotency_key_reused",
                    "Idempotency-Key was already used with a different request body",
                )
            return evaluations.get(conn, existing["evaluation_id"]), True
        evaluation = evaluations.submit(conn, account_id, **params)
        conn.execute(
            "INSERT INTO api_idempotency_keys (account_id, key, request_hash,"
            " evaluation_id, created_at) VALUES (?, ?, ?, ?, ?)",
            (account_id, key, digest, evaluation.id, clock.now_iso()),
        )
    return evaluation, False
