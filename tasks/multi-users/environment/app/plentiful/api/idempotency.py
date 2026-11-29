"""Idempotent evaluation submission.

A client that retries ``POST /v1/evaluations`` with the same ``Idempotency-Key``
gets the evaluation it ordered the first time. Keys are scoped to the API key
that sent them: the same string from another API key is a different request.
The API key is stored only as its SHA-256.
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


def api_key_hash(api_key: str) -> str:
    return hashlib.sha256(api_key.encode()).hexdigest()


def find(conn, api_key: str, key: str):
    return conn.execute(
        "SELECT * FROM api_idempotency_keys WHERE api_key_sha256 = ? AND key = ?",
        (api_key_hash(api_key), key),
    ).fetchone()


def submit_once(
    conn, account_id: int, api_key: str, key: str, params: dict
) -> tuple[evaluations.Evaluation, bool]:
    """Submit an evaluation unless this key already did. Returns ``(evaluation, replayed)``."""
    key = key.strip()
    if not key or len(key) > MAX_KEY_LENGTH:
        raise ApiError(
            400, "invalid_idempotency_key", "Idempotency-Key must be 1 to 255 characters"
        )
    digest = request_hash(params)
    with transaction(conn):
        existing = find(conn, api_key, key)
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
            "INSERT INTO api_idempotency_keys (account_id, api_key_sha256, key, request_hash,"
            " evaluation_id, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (account_id, api_key_hash(api_key), key, digest, evaluation.id, clock.now_iso()),
        )
    return evaluation, False
