class QuotaError(Exception):
    """Tenant would exceed its GPU quota."""


class NotFound(Exception):
    pass


class Conflict(Exception):
    pass
