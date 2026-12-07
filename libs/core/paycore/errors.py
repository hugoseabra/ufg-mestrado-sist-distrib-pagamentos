"""Domain errors shared by every service."""


class PaymentError(Exception):
    """Base class for every error raised by the payment domain."""


class InvalidTransitionError(PaymentError):
    """A payment was asked to move to a state its current state does not allow."""


class UnbalancedTransactionError(PaymentError):
    """A ledger transaction whose debits and credits do not add up to zero."""


class NotFoundError(PaymentError):
    """The payment, account or hold does not exist."""


class ProviderDeclinedError(PaymentError):
    """The external provider answered and refused the operation."""


class IdempotencyConflictError(PaymentError):
    """A key already used for a different request or a different operation (D4)."""
