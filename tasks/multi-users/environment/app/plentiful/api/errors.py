"""The error envelope, and the table that maps core exceptions onto it.

Every error leaves the API as ``{"error": {"code": ..., "message": ...}}``.
"""

from __future__ import annotations

import logging

from flask import g, jsonify
from werkzeug.exceptions import HTTPException

log = logging.getLogger("plentiful.api")


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, headers: dict | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.headers = headers or {}


# Keyed by exception class name. The handler walks the MRO, so a subclass
# listed here wins over its parent (InvalidTransition before JobError).
ERROR_MAP = {
    "EvaluationNotFound": (404, "evaluation_not_found"),
    "EvaluationError": (400, "invalid_evaluation"),
    "SuiteNotFound": (404, "suite_not_found"),
    "SuiteError": (400, "invalid_suite"),
    "JobNotFound": (404, "job_not_found"),
    "AccountNotFound": (404, "account_not_found"),
    "InvalidTransition": (409, "invalid_transition"),
    "UnknownGpuType": (400, "unknown_gpu_type"),
    "JobError": (400, "invalid_job"),
    "AccountError": (400, "invalid_account"),
    "QuotaError": (409, "quota_conflict"),
    "AwsError": (502, "ec2_error"),
    "InvoiceNotFound": (404, "invoice_not_found"),
    "InvoiceStateError": (409, "invoice_state"),
    "SuitePriceNotFound": (409, "suite_not_priced"),
    "BillingError": (400, "invalid_billing"),
    "AwsPriceNotFound": (409, "aws_price_missing"),
    "CommitmentNotFound": (404, "commitment_not_found"),
    "BudgetError": (400, "invalid_budget"),
    "BillNotFound": (404, "aws_bill_not_found"),
    "BillRejected": (400, "aws_bill_rejected"),
    "ReconcileError": (409, "reconcile_conflict"),
    "ExportError": (409, "export_failed"),
    "CostError": (400, "invalid_cost"),
    "MoneyError": (400, "invalid_amount"),
    "TierNotFound": (404, "tier_not_found"),
    "RateLimitError": (400, "invalid_rate_limit"),
    "FeedError": (400, "invalid_event"),
    "DigestError": (400, "invalid_digest"),
}

# Errors about how we run evaluations and what that costs us. Their messages
# name GPUs, jobs, EC2 and AWS prices, so only admin routes return them; a
# customer gets UNAVAILABLE instead.
INTERNAL_ERRORS = (
    "JobNotFound",
    "InvalidTransition",
    "UnknownGpuType",
    "JobError",
    "QuotaError",
    "AwsError",
    "AwsPriceNotFound",
    "CommitmentNotFound",
    "BudgetError",
    "BillNotFound",
    "BillRejected",
    "ReconcileError",
    "ExportError",
    "CostError",
    "MoneyError",
)

UNAVAILABLE = (503, "unavailable", "the request could not be completed; try again later")

HTTP_CODES = {
    400: "bad_request",
    404: "not_found",
    405: "method_not_allowed",
    415: "unsupported_media_type",
}


def envelope(status: int, code: str, message: str):
    return jsonify({"error": {"code": code, "message": message}}), status


def lookup(exc: Exception) -> tuple[str, int, str] | None:
    """``(class name, status, code)`` for a mapped exception."""
    for cls in type(exc).__mro__:
        if cls.__name__ in ERROR_MAP:
            return (cls.__name__, *ERROR_MAP[cls.__name__])
    return None


def handle_api_error(exc: ApiError):
    response, status = envelope(exc.status, exc.code, exc.message)
    response.headers.update(exc.headers)
    return response, status


def handle_http_error(exc: HTTPException):
    status = exc.code or 500
    return envelope(status, HTTP_CODES.get(status, "http_error"), exc.description or exc.name)


def handle_exception(exc: Exception):
    mapped = lookup(exc)
    if mapped is None:
        log.exception("unhandled error")
        return envelope(500, "internal_error", "internal server error")
    name, status, code = mapped
    if name in INTERNAL_ERRORS and g.get("actor") != "admin":
        log.error("internal error on a customer route: %s: %s", name, exc)
        return envelope(*UNAVAILABLE)
    return envelope(status, code, str(exc))


def register(app) -> None:
    app.register_error_handler(ApiError, handle_api_error)
    app.register_error_handler(HTTPException, handle_http_error)
    app.register_error_handler(Exception, handle_exception)
