"""REST API v1.

``create_app()`` builds the Flask app. Each request gets its own SQLite
connection on ``g.conn``, is authenticated according to the route table, is
held to its API key's rate limit if the route is in ``routes.RATE_LIMITED``,
and leaves one row in ``api_request_log``.

Run locally with ``flask --app plentiful.api run``.
"""

from __future__ import annotations

import sqlite3
import time

from flask import Flask, g, request

from .. import db, notifications, ratelimit
from . import auth, errors, requestlog, routes
from .errors import ApiError


def create_app() -> Flask:
    app = Flask("plentiful.api")
    app.json.sort_keys = False
    notifications.register()
    routes.register(app)
    errors.register(app)

    @app.before_request
    def open_request():
        # perf_counter only measures the request; timestamps still come from clock.
        g.started = time.perf_counter()
        g.account = None
        g.actor = "anonymous"
        g.conn = db.connect()
        route = routes.ROUTES.get(request.endpoint)
        if route is not None:
            auth.MODES[route["auth"]]()
        if request.endpoint in routes.RATE_LIMITED:
            wait = ratelimit.take(g.conn, g.api_key, g.account.tier)
            if wait is not None:
                raise ApiError(
                    429,
                    "rate_limited",
                    f"too many requests; try again in {wait} seconds",
                    headers={"Retry-After": str(wait)},
                )

    @app.after_request
    def log_request(response):
        conn = g.get("conn")
        if conn is None:
            return response
        account = g.get("account")
        duration_ms = int((time.perf_counter() - g.started) * 1000)
        try:
            requestlog.write(
                conn,
                request.method,
                request.path,
                account.id if account else None,
                g.get("actor", "anonymous"),
                response.status_code,
                duration_ms,
            )
        except sqlite3.Error:
            errors.log.exception("could not write request log")
        return response

    @app.teardown_request
    def close_request(exc):
        conn = g.pop("conn", None)
        if conn is not None:
            conn.close()

    return app
