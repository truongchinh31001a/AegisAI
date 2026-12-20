"""Atomic scoped reservation, conservative settlement and local concurrency."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Context, Decimal, localcontext
from threading import Barrier

import pytest

from aegis.core.contracts import Usage
from aegis.core.dispatch import DispatchBudget, DispatchCharge
from aegis.core.errors import (
    BudgetExceededError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.gateway.dispatch_budget import LocalDispatchBudgetLedger
from apps.fake_dispatch_smoke import demo_budget, demo_scope


def ledger() -> LocalDispatchBudgetLedger:
    return LocalDispatchBudgetLedger(demo_scope(), demo_budget(), clock=lambda: 10.0)


def reserve(book: LocalDispatchBudgetLedger, *, cost: str = "0.003", tokens: int = 1100):
    return book.reserve(
        "local",
        "a" * 64,
        DispatchCharge(calls=1, tokens=tokens, cost_usd=Decimal(cost)),
        expected_revision=book.snapshot.revision,
    )


def measured(**changes: object) -> Usage:
    return Usage.model_validate(
        {
            "llm_calls": 1,
            "tool_calls": 0,
            "input_tokens": 50,
            "output_tokens": 10,
            "total_tokens": 60,
            "cost_usd": "0.0001",
        }
        | changes
    )


def test_reservation_holds_full_capacity_and_release_refunds_only_unstarted_work() -> None:
    book = ledger()
    held = reserve(book)
    assert book.snapshot.charged == held.bound and book.snapshot.pending == 1
    assert book.snapshot.usage.llm_calls == 0
    released = book.release(held)
    assert released.state == "RELEASED" and book.snapshot.charged == DispatchCharge()
    with pytest.raises(VerificationFailedError):
        book.release(held)
    held = reserve(book)
    started = book.dispatched(held)
    with pytest.raises(VerificationFailedError):
        book.release(started)
    book.settle(started, measured())
    assert book.snapshot.pending == 0 and book.snapshot.charged.calls == 1


def test_receipt_is_exact_ledger_scoped_and_cannot_settle_twice() -> None:
    book, foreign = ledger(), ledger()
    held = reserve(book)
    for receipt in [held.model_copy(update={"target_id": "other"}), held]:
        with pytest.raises(VerificationFailedError):
            foreign.dispatched(receipt)
    with pytest.raises(VerificationFailedError):
        book.dispatched(held.model_copy(update={"input_digest": "b" * 64}))
    started = book.dispatched(held)
    book.settle(started, measured())
    before = book.snapshot
    with pytest.raises(VerificationFailedError):
        book.settle(started, measured())
    assert book.snapshot == before


def test_concurrent_reservations_cannot_share_stale_capacity_revision() -> None:
    book = ledger()
    barrier = Barrier(2)
    revision = book.snapshot.revision

    def attempt() -> str:
        barrier.wait(timeout=5)
        try:
            book.reserve(
                "local",
                "a" * 64,
                DispatchCharge(calls=1, tokens=1100, cost_usd=Decimal("0.003")),
                expected_revision=revision,
            )
            return "reserved"
        except BudgetExceededError:
            return "denied"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: attempt(), range(2)))
    assert sorted(results) == ["denied", "reserved"]
    assert book.snapshot.pending == 1 and book.snapshot.charged.calls == 1


@pytest.mark.parametrize(
    "caps",
    [
        {"max_calls": 0},
        {"max_tokens": 1099},
        {"max_cost_usd": "0.0029"},
    ],
)
def test_insufficient_reservation_mutates_nothing(caps: dict[str, object]) -> None:
    book = LocalDispatchBudgetLedger(
        demo_scope(),
        DispatchBudget.model_validate(demo_budget().model_dump() | caps),
        clock=lambda: 10.0,
    )
    before = book.snapshot
    with pytest.raises(BudgetExceededError):
        reserve(book)
    assert book.snapshot == before


@pytest.mark.parametrize(
    "usage,tokens,cost",
    [
        (None, 1100, "0.003"),
        (measured(cost_usd=None), 60, "0.003"),
        (measured(total_tokens=None), 60, "0.0001"),
        (measured(input_tokens=None, total_tokens=None), 1100, "0.0001"),
    ],
)
def test_missing_measurements_are_unknown_and_charged_conservatively(
    usage: Usage | None, tokens: int, cost: str
) -> None:
    book = ledger()
    done = book.settle(book.dispatched(reserve(book)), usage)
    assert done.charged == DispatchCharge(calls=1, tokens=tokens, cost_usd=Decimal(cost))
    assert book.snapshot.usage.llm_calls == 1
    if usage is None or usage.cost_usd is None:
        assert book.snapshot.usage.cost_usd is None


@pytest.mark.parametrize(
    "usage",
    [
        measured(input_tokens=1100, output_tokens=10, total_tokens=1110),
        measured(cost_usd="0.0031"),
    ],
)
def test_false_trusted_bound_retains_overrun_and_blocks_future_reservation(usage: Usage) -> None:
    book = ledger()
    started = book.dispatched(reserve(book))
    with pytest.raises(BudgetExceededError):
        book.settle(started, usage)
    assert book.snapshot.pending == 0 and book.snapshot.blocked is not None
    assert book.read(started.reservation_id).usage == usage
    with pytest.raises(BudgetExceededError):
        reserve(book)


@pytest.mark.parametrize(
    "usage",
    [
        {"llm_calls": 2},
        {"tool_calls": 1},
        {"total_tokens": -1},
        {"cost_usd": "NaN"},
    ],
)
def test_invalid_measurement_keeps_bound_blocks_ledger_and_has_no_pending_leak(
    usage: object,
) -> None:
    book = ledger()
    started = book.dispatched(reserve(book))
    with pytest.raises(VerificationFailedError):
        book.settle(started, usage)
    assert book.snapshot.charged == started.bound and book.snapshot.usage.cost_usd is None
    assert book.snapshot.pending == 0
    with pytest.raises(VerificationFailedError):
        reserve(book)


def test_aggregate_unknown_never_becomes_zero_and_decimal_context_does_not_change_charge() -> None:
    book = ledger()
    book.settle(book.dispatched(reserve(book)), None)
    with localcontext(Context(prec=1)):
        book.settle(book.dispatched(reserve(book)), measured())
    assert book.snapshot.charged.cost_usd == Decimal("0.0031")
    assert book.snapshot.charged.tokens == 1160 and book.snapshot.usage.cost_usd is None
    assert book.snapshot.usage.total_tokens is None and book.snapshot.usage.llm_calls == 2


def test_released_history_is_bounded_and_scope_caps_are_read_only() -> None:
    book = ledger()
    for _ in range(128):
        book.release(reserve(book))
    with pytest.raises(BudgetExceededError):
        reserve(book)
    assert book.snapshot.charged == DispatchCharge()
    with pytest.raises(AttributeError):
        book.budget = demo_budget()
    with pytest.raises(VerificationFailedError):
        book.assert_scope(demo_scope().model_copy(update={"tenant_id": "B"}))


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1.0, True, 10**1000])
def test_invalid_clock_cannot_issue_reservations(bad: object) -> None:
    with pytest.raises(ProviderUnavailableError):
        LocalDispatchBudgetLedger(demo_scope(), demo_budget(), clock=lambda: bad)


def test_task_deadline_and_clock_regression_do_not_reset_between_calls() -> None:
    now = [10.0]
    book = LocalDispatchBudgetLedger(demo_scope(), demo_budget(), clock=lambda: now[0])
    now[0] = 9.0
    with pytest.raises(ProviderUnavailableError):
        reserve(book)
    now[0] = 40.0
    with pytest.raises(OperationTimeoutError):
        reserve(book)
    assert book.snapshot.charged == DispatchCharge()


def test_invalid_bound_precision_cannot_escape_conservative_ledger() -> None:
    book = ledger()
    with pytest.raises(InvalidInputError):
        reserve(book, cost="0.0000000000000000001")
    assert book.snapshot.charged == DispatchCharge()
