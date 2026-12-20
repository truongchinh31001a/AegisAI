"""Synthetic-only routed dispatch and local budget accounting contracts."""

from decimal import Context, Decimal, localcontext
from hashlib import sha256
from typing import Annotated, Literal, Protocol, Self

from pydantic import Field, model_validator

from aegis.core.contracts import SHA256, Contract, Principal, Usage, USDCost
from aegis.core.errors import ErrorCode
from aegis.core.json import canonical_json
from aegis.core.llm import GenerationAttempt, ModelMessage, ModelRequest, ModelResponse
from aegis.core.routing import (
    DataClass,
    RoutingAuthorization,
    RoutingCatalog,
    RoutingCost,
    RoutingID,
    RoutingPolicy,
    RoutingRequest,
    RoutingTarget,
)


class DispatchScope(Contract):
    task_id: RoutingID
    tenant_id: RoutingID
    principal_hash: SHA256
    policy_version: RoutingID
    task_type: RoutingID
    data_class: DataClass


class DispatchBudget(Contract):
    max_calls: Annotated[int, Field(strict=True, ge=0, le=64)]
    max_tokens: Annotated[int, Field(strict=True, ge=0, le=1_000_000_000)]
    max_cost_usd: RoutingCost
    max_duration_seconds: Annotated[float, Field(strict=True, gt=0, le=180)] = 30.0


class DispatchCharge(Contract):
    calls: Annotated[int, Field(strict=True, ge=0)] = 0
    tokens: Annotated[int, Field(strict=True, ge=0)] = 0
    cost_usd: USDCost = Decimal(0)


def settled_dispatch_charge(bound: DispatchCharge, usage: Usage) -> DispatchCharge:
    """Exact settlement: unknown capacity stays reserved; known fake counts are fixed."""
    if usage.llm_calls != 1 or usage.tool_calls != 0:
        raise ValueError("Settled fake usage must represent one call without tools")
    tokens = usage.total_tokens
    if tokens is None:
        lower = (usage.input_tokens or 0) + (usage.output_tokens or 0)
        tokens = (
            lower
            if usage.input_tokens is not None and usage.output_tokens is not None
            else max(bound.tokens, lower)
        )
    return DispatchCharge(
        calls=1,
        tokens=tokens,
        cost_usd=usage.cost_usd if usage.cost_usd is not None else bound.cost_usd,
    )


class SyntheticProviderBinding(Contract):
    mode: Literal["synthetic-only"] = "synthetic-only"
    attempts: Literal["single"] = "single"
    target: RoutingTarget
    token_bound: Annotated[int, Field(strict=True, ge=16, le=2_000_000)]
    cost_bound_usd: RoutingCost

    @model_validator(mode="after")
    def fake_provider_only(self) -> Self:
        if self.target.provider != "fake":
            raise ValueError("This reference accepts fake provider bindings only")
        return self

    def charge(self) -> DispatchCharge:
        return DispatchCharge(calls=1, tokens=self.token_bound, cost_usd=self.cost_bound_usd)


class DispatchRequest(Contract):
    task_id: RoutingID
    routing: RoutingRequest
    messages: Annotated[tuple[ModelMessage, ...], Field(min_length=1, max_length=128, repr=False)]


def dispatch_input_digest(messages: tuple[ModelMessage, ...], mode: str, max_output: int) -> str:
    """Bind actual messages and output settings, independent of selected model/timeout."""
    return sha256(
        canonical_json(
            {
                "messages": [m.model_dump(mode="json") for m in messages],
                "output_mode": mode,
                "max_output_tokens": max_output,
            }
        ).encode()
    ).hexdigest()


class DispatchConfig(Contract):
    max_attempts: Annotated[int, Field(strict=True, ge=1, le=4)] = 2
    attempt_timeout_seconds: Annotated[float, Field(strict=True, gt=0, le=180)] = 10.0
    max_input_chars: Annotated[int, Field(strict=True, ge=1, le=131072)] = 32768
    max_output_chars: Annotated[int, Field(strict=True, ge=1, le=131072)] = 65536


class DispatchReservation(Contract):
    ledger_id: Annotated[str, Field(strict=True, pattern=r"^[0-9a-f]{32}$")]
    reservation_id: Annotated[str, Field(strict=True, pattern=r"^[0-9a-f]{32}$")]
    scope_hash: SHA256
    target_id: RoutingID
    input_digest: SHA256
    bound: DispatchCharge
    state: Literal["RESERVED", "DISPATCHED", "SETTLED", "RELEASED"]
    charged: DispatchCharge
    usage: Usage | None = None

    @model_validator(mode="after")
    def reservation_shape(self) -> Self:
        if self.bound.calls != 1:
            raise ValueError("One reservation covers exactly one fake attempt")
        if self.state in {"RESERVED", "DISPATCHED"}:
            if self.charged != self.bound or self.usage is not None:
                raise ValueError("Pending attempts retain their complete reservation")
        elif self.state == "RELEASED":
            if self.charged != DispatchCharge() or self.usage is not None:
                raise ValueError("Only never-dispatched work can be refunded")
        elif self.usage is None or self.charged != settled_dispatch_charge(self.bound, self.usage):
            raise ValueError("Settled charge must match measured or conservatively retained usage")
        return self


class DispatchBudgetSnapshot(Contract):
    ledger_id: Annotated[str, Field(strict=True, pattern=r"^[0-9a-f]{32}$")]
    scope_hash: SHA256
    revision: Annotated[int, Field(strict=True, ge=0)]
    budget: DispatchBudget
    charged: DispatchCharge
    usage: Usage
    pending: Annotated[int, Field(strict=True, ge=0, le=128)]
    blocked: Literal[ErrorCode.BUDGET_EXCEEDED, ErrorCode.VERIFICATION_FAILED] | None = None


class RoutedAttempt(Contract):
    number: Annotated[int, Field(strict=True, ge=1, le=4)]
    target: RoutingTarget
    reservation: DispatchReservation
    error_code: ErrorCode | None = None

    @model_validator(mode="after")
    def settled_attempt(self) -> Self:
        if (
            self.reservation.state != "SETTLED"
            or self.reservation.target_id != self.target.target_id
        ):
            raise ValueError("Attempt must match a settled reservation")
        return self


def dispatch_usage(attempts: tuple[RoutedAttempt, ...]) -> Usage:
    if not attempts:
        return Usage(
            llm_calls=0,
            tool_calls=0,
            input_tokens=0,
            output_tokens=0,
            total_tokens=0,
            cost_usd=Decimal(0),
        )
    rows = [a.reservation.usage for a in attempts]
    result: dict[str, object] = {}
    with localcontext(Context(prec=50)):
        for field in Usage.model_fields:
            values = [getattr(row, field) for row in rows]
            result[field] = None if any(v is None for v in values) else sum(values)
    return Usage.model_validate(result)


def generation_attempts(attempts: tuple[RoutedAttempt, ...]) -> tuple[GenerationAttempt, ...]:
    return tuple(
        GenerationAttempt(
            attempt=a.number, usage=a.reservation.usage or Usage(), error_code=a.error_code
        )
        for a in attempts
    )


class FakeDispatchResult(Contract):
    execution: Literal["fake-only"] = "fake-only"
    response: ModelResponse = Field(repr=False)
    attempts: Annotated[tuple[RoutedAttempt, ...], Field(min_length=1, max_length=4)]
    accounting: DispatchBudgetSnapshot

    @model_validator(mode="after")
    def result_binding(self) -> Self:
        ids = [a.target.target_id for a in self.attempts]
        with localcontext(Context(prec=50)):
            local_cost = sum(a.reservation.charged.cost_usd for a in self.attempts)
        local_tokens = sum(a.reservation.charged.tokens for a in self.attempts)
        last = self.attempts[-1]
        if (
            len(set(ids)) != len(ids)
            or len({a.reservation.reservation_id for a in self.attempts}) != len(self.attempts)
            or [a.number for a in self.attempts] != list(range(1, len(ids) + 1))
            or last.error_code is not None
            or self.response.provider != "fake"
            or self.response.model != last.target.model
            or self.response.usage != dispatch_usage(self.attempts)
            or self.response.attempts != generation_attempts(self.attempts)
            or any(a.reservation.ledger_id != self.accounting.ledger_id for a in self.attempts)
            or any(a.reservation.scope_hash != self.accounting.scope_hash for a in self.attempts)
            or len({a.reservation.input_digest for a in self.attempts}) != 1
            or any(
                a.error_code not in {ErrorCode.TIMEOUT, ErrorCode.PROVIDER_UNAVAILABLE}
                for a in self.attempts[:-1]
            )
            or self.accounting.blocked is not None
            or self.accounting.charged.calls > self.accounting.budget.max_calls
            or self.accounting.charged.tokens > self.accounting.budget.max_tokens
            or self.accounting.charged.cost_usd > self.accounting.budget.max_cost_usd
            or self.accounting.charged.calls < len(self.attempts)
            or self.accounting.charged.tokens < local_tokens
            or self.accounting.charged.cost_usd < local_cost
            or self.accounting.usage.llm_calls is None
            or self.accounting.usage.llm_calls < len(self.attempts)
        ):
            raise ValueError("Result must bind its own complete bounded attempt history")
        return self


class SyntheticGenerationPort(Protocol):
    @property
    def binding(self) -> SyntheticProviderBinding: ...

    async def generate(self, request: ModelRequest) -> ModelResponse: ...


class FakeDispatchPolicy(RoutingPolicy, Protocol):
    def check_dispatch(
        self,
        authorization: RoutingAuthorization,
        request: RoutingRequest,
        catalog: RoutingCatalog,
        principal: Principal,
    ) -> None: ...
