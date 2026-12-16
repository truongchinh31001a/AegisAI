from decimal import Decimal

import pytest

from aegis.core.contracts import Budget, Usage
from aegis.core.errors import BudgetExceededError, InvalidInputError, VerificationFailedError
from aegis.core.harness import BudgetCharge
from aegis.harness.budget import BudgetLedger


def caps(**updates: object) -> Budget:
    return Budget.model_validate({"max_cost_usd": "1", **updates})


def test_reserve_then_settle_refunds_only_known_capacity_and_preserves_decimal_cost() -> None:
    ledger = BudgetLedger(
        caps(max_llm_calls=1, max_tool_calls=1, max_tokens=100, max_cost_usd="0.3")
    )
    call = ledger.reserve("llm", BudgetCharge(llm_calls=1, tokens=100, cost_usd=Decimal("0.1")))
    assert ledger.charged.tokens == 100
    assert ledger.usage.llm_calls == 0
    ledger.settle(
        call, Usage(input_tokens=12, output_tokens=8, total_tokens=20, cost_usd=Decimal("0.01"))
    )
    tool = ledger.reserve("tool", BudgetCharge(tool_calls=1, cost_usd=Decimal("0.2")))
    ledger.settle(tool, Usage(cost_usd=Decimal("0.02")))
    assert ledger.charged == BudgetCharge(
        llm_calls=1, tool_calls=1, tokens=20, cost_usd=Decimal("0.03")
    )
    assert ledger.usage == Usage(
        llm_calls=1,
        tool_calls=1,
        input_tokens=12,
        output_tokens=8,
        total_tokens=20,
        cost_usd=Decimal("0.03"),
    )


@pytest.mark.parametrize(
    "budget,resource,bound",
    [
        (caps(max_llm_calls=0), "llm", BudgetCharge(llm_calls=1)),
        (caps(max_tool_calls=0), "tool", BudgetCharge(tool_calls=1)),
        (caps(max_tokens=99), "llm", BudgetCharge(llm_calls=1, tokens=100)),
        (caps(max_cost_usd="0.09"), "llm", BudgetCharge(llm_calls=1, cost_usd=Decimal("0.1"))),
    ],
)
def test_deny_before_reservation_leaves_ledger_unchanged(
    budget: Budget, resource: str, bound: BudgetCharge
) -> None:
    ledger = BudgetLedger(budget)
    with pytest.raises(BudgetExceededError):
        ledger.reserve(resource, bound)
    assert ledger.charged == BudgetCharge()
    assert ledger.usage.llm_calls == ledger.usage.tool_calls == 0


def test_pending_reservations_count_against_the_same_run_budget() -> None:
    ledger = BudgetLedger(caps(max_llm_calls=2, max_tokens=100))
    first = ledger.reserve("llm", BudgetCharge(llm_calls=1, tokens=100))
    with pytest.raises(BudgetExceededError):
        ledger.reserve("llm", BudgetCharge(llm_calls=1, tokens=1))
    ledger.settle(first, Usage(input_tokens=10, output_tokens=10, total_tokens=20))
    ledger.reserve("llm", BudgetCharge(llm_calls=1, tokens=80))
    assert ledger.charged.tokens == 100


def test_unknown_measurements_retain_full_reservation_instead_of_zero_cost() -> None:
    ledger = BudgetLedger(caps(max_tokens=100, max_cost_usd="0.5"))
    reservation = ledger.reserve(
        "llm", BudgetCharge(llm_calls=1, tokens=100, cost_usd=Decimal("0.5"))
    )
    ledger.settle(reservation, None)
    assert ledger.usage == Usage(llm_calls=1, tool_calls=0)
    assert ledger.charged.tokens == 100
    assert ledger.charged.cost_usd == Decimal("0.5")
    with pytest.raises(BudgetExceededError):
        ledger.reserve("llm", BudgetCharge(llm_calls=1, tokens=1))


def test_partial_token_measurements_keep_the_bound_and_known_lower_limit() -> None:
    ledger = BudgetLedger(caps())
    reservation = ledger.reserve("llm", BudgetCharge(llm_calls=1, tokens=40))
    ledger.settle(reservation, Usage(input_tokens=12, cost_usd=Decimal(0)))
    assert ledger.charged.tokens == 40
    assert ledger.usage.input_tokens == 12
    assert ledger.usage.total_tokens is None


@pytest.mark.parametrize(
    "observed", [Usage(input_tokens=50), Usage(total_tokens=50), Usage(cost_usd=Decimal("0.2"))]
)
def test_false_bound_preserves_observed_usage_and_stops(observed: Usage) -> None:
    ledger = BudgetLedger(caps())
    reservation = ledger.reserve(
        "llm", BudgetCharge(llm_calls=1, tokens=40, cost_usd=Decimal("0.1"))
    )
    with pytest.raises(BudgetExceededError):
        ledger.settle(reservation, observed)
    assert ledger.usage.llm_calls == 1
    assert ledger.charged.tokens >= (observed.input_tokens or observed.total_tokens or 0)
    if observed.cost_usd is not None:
        assert ledger.charged.cost_usd == observed.cost_usd


def test_known_split_can_refund_tokens_without_fabricating_a_reported_total() -> None:
    ledger = BudgetLedger(caps())
    reservation = ledger.reserve("llm", BudgetCharge(llm_calls=1, tokens=100))
    ledger.settle(reservation, Usage(input_tokens=12, output_tokens=8))
    assert ledger.charged.tokens == 20
    assert ledger.usage.total_tokens is None


def test_reservation_can_only_be_settled_once() -> None:
    ledger = BudgetLedger(caps())
    reservation = ledger.reserve("llm", BudgetCharge(llm_calls=1))
    ledger.settle(reservation, None)
    with pytest.raises(InvalidInputError):
        ledger.settle(reservation, None)
    assert ledger.usage.llm_calls == 1


@pytest.mark.parametrize(
    "observed",
    [
        Usage.model_construct(llm_calls=-1),
        Usage(llm_calls=2),
        Usage(tool_calls=1),
    ],
)
def test_malformed_or_hidden_operation_usage_fails_with_dispatch_still_counted(
    observed: Usage,
) -> None:
    ledger = BudgetLedger(caps())
    reservation = ledger.reserve("llm", BudgetCharge(llm_calls=1, tokens=100))
    with pytest.raises(VerificationFailedError):
        ledger.settle(reservation, observed)
    assert ledger.usage.llm_calls == 1


@pytest.mark.parametrize(
    "resource,bound",
    [
        ("unknown", BudgetCharge()),
        ("llm", BudgetCharge(tool_calls=1)),
        ("tool", BudgetCharge(tool_calls=1, tokens=1)),
    ],
)
def test_invalid_reservation_shapes_are_rejected(resource: str, bound: BudgetCharge) -> None:
    with pytest.raises(InvalidInputError):
        BudgetLedger(caps()).reserve(resource, bound)


def test_unstarted_reservation_is_released_without_fabricating_usage() -> None:
    ledger = BudgetLedger(caps())
    reservation = ledger.reserve(
        "llm", BudgetCharge(llm_calls=1, tokens=100, cost_usd=Decimal("0.1"))
    )
    ledger.release(reservation)
    assert ledger.charged == BudgetCharge()
    assert ledger.usage.llm_calls == ledger.usage.total_tokens == 0
    assert ledger.usage.cost_usd == Decimal(0)
    with pytest.raises(InvalidInputError):
        ledger.release(reservation)
