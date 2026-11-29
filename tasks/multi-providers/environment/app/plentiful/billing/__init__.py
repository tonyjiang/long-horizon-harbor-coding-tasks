"""Billing: what customers pay us for evaluations.

    delivered shards ──charges.charge_trials──> trial_charges
                     ──invoices.run_month──> invoices

A customer pays per completed trial, at the suite's price when the evaluation
was submitted. Nothing here knows what an evaluation cost us to run: GPU time
is never billed to anyone. Costs live in ``costs``, and ``finance`` puts the
two side by side.

Most of the work is done in SQL. The Python around each query validates
input, opens the transaction and emits events.
"""

from . import charges, credits, discounts, invoices, prices
from .errors import BillingError, InvoiceNotFound, InvoiceStateError, SuitePriceNotFound

__all__ = [
    "charges",
    "credits",
    "discounts",
    "invoices",
    "prices",
    "BillingError",
    "InvoiceNotFound",
    "InvoiceStateError",
    "SuitePriceNotFound",
]
