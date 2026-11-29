class CostError(ValueError):
    pass


class AwsPriceNotFound(CostError):
    """No EC2 on-demand price was in effect at the time asked about."""
