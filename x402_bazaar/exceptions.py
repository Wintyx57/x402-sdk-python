"""Typed exception hierarchy for x402 Bazaar SDK."""


class BazaarError(Exception):
    """Base exception for all x402 Bazaar errors."""

    def __init__(self, message: str, code: str = "BAZAAR_ERROR") -> None:
        self.code = code
        super().__init__(message)


class PaymentError(BazaarError):
    """Payment failed."""

    def __init__(
        self,
        message: str,
        *,
        amount: float | None = None,
        recipient: str | None = None,
        tx_hash: str | None = None,
    ) -> None:
        self.amount = amount
        self.recipient = recipient
        self.tx_hash = tx_hash
        super().__init__(message, "PAYMENT_ERROR")


class InsufficientBalanceError(PaymentError):
    """Not enough USDC to pay."""

    def __init__(self, available: float, required: float) -> None:
        self.available = available
        self.required = required
        super().__init__(
            f"Insufficient USDC balance: {available:.6f} USDC available (need: {required} USDC)",
            amount=required,
        )
        self.code = "INSUFFICIENT_BALANCE"


class BudgetExceededError(BazaarError):
    """Spending limit exceeded."""

    def __init__(self, spent: float, limit: float, period: str) -> None:
        self.spent = spent
        self.limit = limit
        self.period = period
        super().__init__(
            f"{period} budget exceeded: {spent:.4f} USDC spent out of {limit} USDC maximum",
            "BUDGET_EXCEEDED",
        )


class PaymentNotChargedError(PaymentError):
    """Server returned HTTP 200 but marked the payment as not_charged.

    The payment was sent on-chain but the backend did not accept it
    (e.g. invalid params, free-tier still active, or a gatekeeper rejection).
    The ``tx_hash`` attribute carries the on-chain transaction that was sent
    so the caller can investigate or retry.
    """

    def __init__(self, tx_hash: str | None = None, amount: float | None = None) -> None:
        super().__init__(
            "Payment sent but server reported _payment_status='not_charged'",
            amount=amount,
            tx_hash=tx_hash,
        )
        self.code = "PAYMENT_NOT_CHARGED"


class PaymentRefundedError(PaymentError):
    """Server returned HTTP 200 but the payment was refunded automatically.

    The backend verified the payment and then refunded it because the upstream
    response was invalid. The budget tracking is reversed automatically.
    """

    def __init__(self, tx_hash: str | None = None, amount: float | None = None) -> None:
        super().__init__(
            "Payment refunded by server (_payment_status='refunded')",
            amount=amount,
            tx_hash=tx_hash,
        )
        self.code = "PAYMENT_REFUNDED"


class ApiError(BazaarError):
    """Backend API returned an error."""

    def __init__(self, message: str, status_code: int, endpoint: str) -> None:
        self.status_code = status_code
        self.endpoint = endpoint
        super().__init__(message, f"API_ERROR_{status_code}")


class NetworkError(BazaarError):
    """Network/RPC error."""

    def __init__(self, message: str, cause: Exception | None = None) -> None:
        self.cause = cause
        super().__init__(message, "NETWORK_ERROR")


class TimeoutError(BazaarError):
    """Request timed out."""

    def __init__(self, endpoint: str, timeout_ms: int) -> None:
        self.endpoint = endpoint
        self.timeout_ms = timeout_ms
        super().__init__(
            f"Timeout after {timeout_ms}ms for {endpoint}",
            "TIMEOUT_ERROR",
        )


class InvalidConfigError(BazaarError):
    """Invalid SDK configuration."""

    def __init__(self, message: str) -> None:
        super().__init__(message, "INVALID_CONFIG")
