"""Bounded, thread-safe local task ledger; no durable/distributed reservation claims."""

import math
from collections.abc import Callable
from decimal import Context, Decimal, localcontext
from threading import RLock
from time import monotonic
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import Field

from aegis.core.contracts import Usage, validate_contract
from aegis.core.dispatch import (
    DispatchBudget,
    DispatchBudgetSnapshot,
    DispatchCharge,
    DispatchReservation,
    DispatchScope,
)
from aegis.core.errors import (
    BudgetExceededError,
    ErrorCode,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.routing import RoutingCost, routing_hash


class _Measurement(Usage):
    llm_calls: Annotated[int, Field(strict=True, ge=1, le=1)] | None = None
    tool_calls: Annotated[int, Field(strict=True, ge=0, le=0)] | None = None
    input_tokens: Annotated[int, Field(strict=True, ge=0, le=1_000_000)] | None = None
    output_tokens: Annotated[int, Field(strict=True, ge=0, le=1_000_000)] | None = None
    total_tokens: Annotated[int, Field(strict=True, ge=0, le=2_000_000)] | None = None
    cost_usd: RoutingCost | None = None


class _ReservationBound(DispatchCharge):
    calls: Annotated[int, Field(strict=True, ge=1, le=1)]
    tokens: Annotated[int, Field(strict=True, ge=16, le=2_000_000)]
    cost_usd: RoutingCost


class LocalDispatchBudgetLedger:
    def __init__(
        self,
        scope: DispatchScope,
        budget: DispatchBudget,
        *,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self._scope = validate_contract(DispatchScope, scope)
        self._budget = validate_contract(DispatchBudget, budget)
        self._scope_hash = routing_hash(self.scope)
        self._id, self._revision = uuid4().hex, 0
        self._lock = RLock()
        self._records: dict[str, DispatchReservation] = {}
        self._charged = DispatchCharge()
        self._usage = Usage(
            llm_calls=0,
            tool_calls=0,
            input_tokens=0,
            output_tokens=0,
            total_tokens=0,
            cost_usd=Decimal(0),
        )
        self._blocked: Literal[ErrorCode.BUDGET_EXCEEDED, ErrorCode.VERIFICATION_FAILED] | None = (
            None
        )
        self._clock, self._last_now = clock, 0.0
        start = self._now()
        self._deadline = start + budget.max_duration_seconds
        if not math.isfinite(self._deadline) or self._deadline <= start:
            raise ProviderUnavailableError()

    def _now(self) -> float:
        try:
            value = self._clock()
            if (
                type(value) not in {int, float}
                or not math.isfinite(value)
                or value < self._last_now
            ):
                raise ValueError()
            self._last_now = float(value)
            return self._last_now
        except Exception:
            raise ProviderUnavailableError() from None

    @property
    def scope(self) -> DispatchScope:
        return self._scope

    @property
    def budget(self) -> DispatchBudget:
        return self._budget

    def remaining_seconds(self) -> float:
        with self._lock:
            remaining = self._deadline - self._now()
            if remaining <= 0:
                raise OperationTimeoutError()
            return remaining

    def assert_scope(self, scope: DispatchScope) -> None:
        if validate_contract(DispatchScope, scope) != self.scope:
            raise VerificationFailedError()

    @property
    def snapshot(self) -> DispatchBudgetSnapshot:
        with self._lock:
            return DispatchBudgetSnapshot(
                ledger_id=self._id,
                scope_hash=self._scope_hash,
                revision=self._revision,
                budget=self.budget,
                charged=self._charged,
                usage=self._usage,
                pending=sum(r.state in {"RESERVED", "DISPATCHED"} for r in self._records.values()),
                blocked=self._blocked,
            )

    def block(self, code: ErrorCode) -> None:
        if code not in {ErrorCode.BUDGET_EXCEEDED, ErrorCode.VERIFICATION_FAILED}:
            raise InvalidInputError()
        with self._lock:
            self._blocked = (
                ErrorCode.BUDGET_EXCEEDED
                if code == ErrorCode.BUDGET_EXCEEDED
                else ErrorCode.VERIFICATION_FAILED
            )
            self._revision += 1

    def _ready(self) -> None:
        if self._blocked == ErrorCode.BUDGET_EXCEEDED:
            raise BudgetExceededError()
        if self._blocked is not None:
            raise VerificationFailedError()

    def reserve(
        self, target_id: str, input_digest: str, bound: DispatchCharge, *, expected_revision: int
    ) -> DispatchReservation:
        checked = validate_contract(DispatchCharge, bound)
        validate_contract(_ReservationBound, checked.model_dump())
        bound = checked
        with self._lock, localcontext(Context(prec=50)):
            self.remaining_seconds()
            self._ready()
            if (
                type(expected_revision) is not int
                or expected_revision != self._revision
                or len(self._records) >= 128
            ):
                raise BudgetExceededError()
            proposed = DispatchCharge(
                calls=self._charged.calls + 1,
                tokens=self._charged.tokens + bound.tokens,
                cost_usd=self._charged.cost_usd + bound.cost_usd,
            )
            if (
                proposed.calls > self.budget.max_calls
                or proposed.tokens > self.budget.max_tokens
                or proposed.cost_usd > self.budget.max_cost_usd
            ):
                raise BudgetExceededError()
            receipt = DispatchReservation(
                ledger_id=self._id,
                reservation_id=uuid4().hex,
                scope_hash=self._scope_hash,
                target_id=target_id,
                input_digest=input_digest,
                bound=bound,
                state="RESERVED",
                charged=bound,
            )
            if receipt.reservation_id in self._records:
                raise VerificationFailedError()
            self._records[receipt.reservation_id] = receipt
            self._charged, self._revision = proposed, self._revision + 1
            return receipt

    def _exact(self, receipt: DispatchReservation, state: str) -> DispatchReservation:
        receipt = validate_contract(DispatchReservation, receipt)
        if self._records.get(receipt.reservation_id) != receipt or receipt.state != state:
            raise VerificationFailedError()
        return receipt

    def dispatched(self, receipt: DispatchReservation) -> DispatchReservation:
        with self._lock:
            self._ready()
            receipt = self._exact(receipt, "RESERVED")
            updated = DispatchReservation.model_validate(
                receipt.model_dump() | {"state": "DISPATCHED"}
            )
            self._records[receipt.reservation_id] = updated
            self._revision += 1
            return updated

    def read(self, reservation_id: str) -> DispatchReservation:
        with self._lock:
            if reservation_id not in self._records:
                raise VerificationFailedError()
            return self._records[reservation_id].model_copy(deep=True)

    def _replace_charge(self, old: DispatchCharge, new: DispatchCharge) -> None:
        with localcontext(Context(prec=50)):
            self._charged = DispatchCharge(
                calls=self._charged.calls - old.calls + new.calls,
                tokens=self._charged.tokens - old.tokens + new.tokens,
                cost_usd=self._charged.cost_usd - old.cost_usd + new.cost_usd,
            )

    def release(self, receipt: DispatchReservation) -> DispatchReservation:
        with self._lock:
            receipt = self._exact(receipt, "RESERVED")
            updated = DispatchReservation.model_validate(
                receipt.model_dump()
                | {
                    "state": "RELEASED",
                    "charged": DispatchCharge(),
                }
            )
            self._replace_charge(receipt.bound, updated.charged)
            self._records[receipt.reservation_id] = updated
            self._revision += 1
            return updated

    def settle(self, receipt: DispatchReservation, measurement: object) -> DispatchReservation:
        with self._lock, localcontext(Context(prec=50)):
            receipt = self._exact(receipt, "DISPATCHED")
            invalid = False
            try:
                source = (
                    {}
                    if measurement is None
                    else measurement.model_dump()
                    if isinstance(measurement, Usage)
                    else measurement
                )
                reported = validate_contract(_Measurement, source)
            except Exception:
                reported, invalid = _Measurement(), True
            usage = Usage(
                llm_calls=1,
                tool_calls=0,
                input_tokens=reported.input_tokens,
                output_tokens=reported.output_tokens,
                total_tokens=reported.total_tokens,
                cost_usd=reported.cost_usd,
            )
            tokens = usage.total_tokens
            if tokens is None:
                lower = (usage.input_tokens or 0) + (usage.output_tokens or 0)
                tokens = (
                    lower
                    if usage.input_tokens is not None and usage.output_tokens is not None
                    else max(receipt.bound.tokens, lower)
                )
            charge = DispatchCharge(
                calls=1,
                tokens=tokens,
                cost_usd=usage.cost_usd if usage.cost_usd is not None else receipt.bound.cost_usd,
            )
            updated = DispatchReservation.model_validate(
                receipt.model_dump()
                | {
                    "state": "SETTLED",
                    "charged": charge,
                    "usage": usage,
                }
            )
            self._replace_charge(receipt.bound, charge)
            self._usage = Usage.model_validate(
                {
                    name: None
                    if getattr(self._usage, name) is None or getattr(usage, name) is None
                    else getattr(self._usage, name) + getattr(usage, name)
                    for name in Usage.model_fields
                }
            )
            self._records[receipt.reservation_id] = updated
            self._revision += 1
            if charge.tokens > receipt.bound.tokens or charge.cost_usd > receipt.bound.cost_usd:
                self._blocked = ErrorCode.BUDGET_EXCEEDED
                raise BudgetExceededError()
            if invalid:
                self._blocked = ErrorCode.VERIFICATION_FAILED
                raise VerificationFailedError()
            return updated
