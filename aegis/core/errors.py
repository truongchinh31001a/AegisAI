"""Framework-independent error codes and safe, serializable application failures."""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, ClassVar, TypedDict

if TYPE_CHECKING:
    from aegis.core.contracts import Usage
    from aegis.core.llm import GenerationAttempt


class ErrorCode(StrEnum):
    INVALID_INPUT = "INVALID_INPUT"
    FORBIDDEN = "FORBIDDEN"
    TIMEOUT = "TIMEOUT"
    PROVIDER_UNAVAILABLE = "PROVIDER_UNAVAILABLE"
    BUDGET_EXCEEDED = "BUDGET_EXCEEDED"
    VERIFICATION_FAILED = "VERIFICATION_FAILED"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class ErrorPayload(TypedDict):
    code: str
    message: str
    retryable: bool


_MESSAGES: dict[ErrorCode, str] = {
    ErrorCode.INVALID_INPUT: "Input does not satisfy the required contract.",
    ErrorCode.FORBIDDEN: "The requested action is not permitted.",
    ErrorCode.TIMEOUT: "The operation timed out.",
    ErrorCode.PROVIDER_UNAVAILABLE: "The provider is unavailable.",
    ErrorCode.BUDGET_EXCEEDED: "The task budget has been exceeded.",
    ErrorCode.VERIFICATION_FAILED: "The result did not pass verification.",
    ErrorCode.INTERNAL_ERROR: "An internal error occurred.",
}
_RETRYABLE_CODES = frozenset(
    {ErrorCode.TIMEOUT, ErrorCode.PROVIDER_UNAVAILABLE, ErrorCode.VERIFICATION_FAILED}
)


class AegisError(Exception):
    """Expose a fixed safe message; keep provider/input details in the private cause.

    Retryability is an explicit hint, not permission to replay an operation. The
    caller must still enforce policy, idempotency, retry limits and remaining budget.
    """

    code: ClassVar[ErrorCode] = ErrorCode.INTERNAL_ERROR

    def __init__(
        self,
        *,
        retryable: bool = False,
        usage: Usage | None = None,
        attempts: tuple[GenerationAttempt, ...] = (),
    ) -> None:
        if not isinstance(retryable, bool):
            raise TypeError("retryable must be a boolean")
        if retryable and self.code not in _RETRYABLE_CODES:
            raise ValueError("This error code cannot be retryable")
        self._retryable = retryable
        # Internal accounting metadata, deliberately excluded from the safe error
        # payload. Generation boundaries validate it before aggregation/serialization.
        self.usage = usage
        self.attempts = attempts
        super().__init__(_MESSAGES[self.code])

    @property
    def retryable(self) -> bool:
        return self._retryable

    def to_dict(self) -> ErrorPayload:
        """Return only public code/message/retryability, never exception details."""
        return {
            "code": self.code.value,
            "message": _MESSAGES[self.code],
            "retryable": self.retryable,
        }


class InvalidInputError(AegisError):
    code = ErrorCode.INVALID_INPUT


class ForbiddenError(AegisError):
    code = ErrorCode.FORBIDDEN


class OperationTimeoutError(AegisError):
    code = ErrorCode.TIMEOUT


class ProviderUnavailableError(AegisError):
    code = ErrorCode.PROVIDER_UNAVAILABLE


class BudgetExceededError(AegisError):
    code = ErrorCode.BUDGET_EXCEEDED


class VerificationFailedError(AegisError):
    code = ErrorCode.VERIFICATION_FAILED


class InternalError(AegisError):
    code = ErrorCode.INTERNAL_ERROR
