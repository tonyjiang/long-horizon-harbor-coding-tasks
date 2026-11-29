class BillingError(ValueError):
    pass


class SuitePriceNotFound(BillingError):
    """No price per trial was in effect for the suite at the time asked about."""


class InvoiceNotFound(LookupError):
    pass


class InvoiceStateError(BillingError):
    """The invoice is not in a status that allows the operation."""
