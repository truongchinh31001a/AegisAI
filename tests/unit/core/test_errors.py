import json

import pytest

from aegis.core.errors import (
    AegisError,
    BudgetExceededError,
    ErrorCode,
    ForbiddenError,
    InternalError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)


@pytest.mark.parametrize(
    ("error_type", "expected_code"),
    [
        (InvalidInputError, "INVALID_INPUT"),
        (ForbiddenError, "FORBIDDEN"),
        (OperationTimeoutError, "TIMEOUT"),
        (ProviderUnavailableError, "PROVIDER_UNAVAILABLE"),
        (BudgetExceededError, "BUDGET_EXCEEDED"),
        (VerificationFailedError, "VERIFICATION_FAILED"),
        (InternalError, "INTERNAL_ERROR"),
    ],
)
def test_typed_errors_have_stable_codes_and_json_payloads(
    error_type: type[AegisError], expected_code: str
) -> None:
    error = error_type()
    assert error.code == ErrorCode(expected_code)
    assert not error.retryable
    assert json.loads(json.dumps(error.to_dict())) == {
        "code": expected_code,
        "message": str(error),
        "retryable": False,
    }
    with pytest.raises(AegisError):
        raise error


@pytest.mark.parametrize(
    "error_type", [InvalidInputError, ForbiddenError, BudgetExceededError, InternalError]
)
def test_permanent_failures_cannot_be_marked_retryable(error_type: type[AegisError]) -> None:
    with pytest.raises(ValueError, match="cannot be retryable"):
        error_type(retryable=True)


@pytest.mark.parametrize(
    "error_type", [OperationTimeoutError, ProviderUnavailableError, VerificationFailedError]
)
def test_retry_requires_explicit_opt_in_after_classifying_failure(
    error_type: type[AegisError],
) -> None:
    assert error_type().retryable is False
    assert error_type(retryable=True).to_dict()["retryable"] is True


def test_error_constructor_does_not_coerce_truthy_strings() -> None:
    with pytest.raises(TypeError, match="boolean"):
        OperationTimeoutError(**{"retryable": "false"})


def test_private_exception_cause_is_not_serialized() -> None:
    canary = "synthetic-provider-credential-DO-NOT-LOG"
    try:
        try:
            raise RuntimeError(canary)
        except RuntimeError as cause:
            raise ProviderUnavailableError() from cause
    except AegisError as error:
        assert error.__cause__ is not None
        assert canary not in str(error)
        assert canary not in repr(error)
        assert canary not in json.dumps(error.to_dict())


def test_generic_application_error_uses_safe_internal_error() -> None:
    assert AegisError().to_dict() == InternalError().to_dict()
