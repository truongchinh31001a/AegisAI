"""GAT-06 synthetic routed dispatch: real local reservations, fake provider calls only."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal

import pytest
from pydantic import ValidationError

from aegis.core.contracts import Principal, Usage
from aegis.core.dispatch import (
    DispatchBudget,
    DispatchCharge,
    DispatchConfig,
    DispatchRequest,
    SyntheticProviderBinding,
    dispatch_input_digest,
)
from aegis.core.errors import (
    AegisError,
    BudgetExceededError,
    ForbiddenError,
    InternalError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.llm import GenerationAttempt, ModelMessage, ModelRequest, ModelResponse
from aegis.core.routing import RoutingAuthorization, RoutingCatalog, RoutingGrant, RoutingRequest
from aegis.gateway.dispatch_budget import LocalDispatchBudgetLedger
from aegis.gateway.fake_dispatch import BoundedFakeDispatcher
from aegis.gateway.routing_policy import InMemoryRoutingPolicy
from aegis.llm.fake import FakeCompletion, FakeLLMProvider
from apps.adapters.fake_dispatch_provider import FakeDispatchProvider
from apps.fake_dispatch_smoke import (
    demo_budget,
    demo_dispatch_grant,
    demo_intent,
    demo_principal,
    demo_scope,
    run_smoke,
)
from apps.routing_smoke import demo_admin, demo_catalog


def usage(**changes: object) -> Usage:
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


class HookPolicy(InMemoryRoutingPolicy):
    checks = 0
    callback: Callable[[], None] | None = None
    at = 0

    def check_dispatch(
        self,
        auth: RoutingAuthorization,
        request: RoutingRequest,
        catalog: RoutingCatalog,
        principal: Principal,
    ) -> None:
        self.checks += 1
        if self.callback is not None and self.at == self.checks:
            callback, self.callback = self.callback, None
            callback()
        super().check_dispatch(auth, request, catalog, principal)


class Probe:
    def __init__(
        self, adapter: FakeDispatchProvider, ledger: LocalDispatchBudgetLedger, policy: HookPolicy
    ) -> None:
        self.adapter, self.ledger, self.policy = adapter, ledger, policy
        self.calls, self.binding_reads = 0, 0
        self.before: Callable[[ModelRequest], Awaitable[None]] | None = None
        self.after: Callable[[ModelResponse], object] | None = None
        self.read_hook: Callable[[], None] | None = None
        self.read_at = 0
        self.binding_override: SyntheticProviderBinding | None = None

    @property
    def binding(self) -> SyntheticProviderBinding:
        self.binding_reads += 1
        if self.read_hook is not None and self.binding_reads == self.read_at:
            hook, self.read_hook = self.read_hook, None
            hook()
        return self.binding_override or self.adapter.binding

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.calls += 1
        snapshot = self.ledger.snapshot
        assert snapshot.pending >= 1 and snapshot.charged.calls >= 1
        assert self.policy.checks >= 2  # Explicit dispatch checks happened before provider entry.
        if self.before is not None:
            await self.before(request)
        result = await self.adapter.generate(request)
        if self.after is not None:
            return self.after(result)
        return result


@dataclass
class Case:
    dispatcher: BoundedFakeDispatcher
    ledger: LocalDispatchBudgetLedger
    providers: dict[str, Probe]
    policy: HookPolicy
    clock: list[float]
    principal: Principal


def build(
    *,
    first: FakeCompletion | AegisError | None = None,
    second: FakeCompletion | AegisError | None = None,
    budget: DispatchBudget | None = None,
    config: DispatchConfig | None = None,
    principal: Principal | None = None,
    grant: RoutingGrant | None = None,
) -> Case:
    p = demo_principal() if principal is None else principal
    clock = [10.0]
    ledger = LocalDispatchBudgetLedger(
        demo_scope(p), demo_budget() if budget is None else budget, clock=lambda: clock[0]
    )
    policy = HookPolicy(
        version="synthetic-v1", grants=(demo_dispatch_grant() if grant is None else grant,)
    )
    providers = {}
    for c in demo_catalog().candidates:
        script = first if c.target.target_id == "local-standard" else second
        adapter = FakeDispatchProvider(
            SyntheticProviderBinding(
                target=c.target, token_bound=1100, cost_bound_usd=Decimal("0.003")
            ),
            [
                FakeCompletion(text="private synthetic result", usage=usage())
                if script is None
                else script
            ],
        )
        providers[c.target.target_id] = Probe(adapter, ledger, policy)
    dispatcher = BoundedFakeDispatcher(
        demo_catalog(), policy=policy, providers=providers, config=config
    )
    return Case(dispatcher, ledger, providers, policy, clock, p)


def calls(c: Case) -> dict[str, int]:
    return {name: provider.calls for name, provider in c.providers.items()}


@pytest.mark.asyncio
async def test_smoke_fallback_accounts_both_calls_and_keeps_real_gates_pending() -> None:
    report = await run_smoke()
    assert report["targets"] == ["local-standard", "local-fast"]
    assert report["provider_calls"] == {"local-standard": 1, "local-fast": 1, "cloud-cheap": 0}
    assert report["usage"]["llm_calls"] == 2 and report["usage"]["cost_usd"] == "0.0003"
    assert report["pending_reservations"] == 0 and report["execution"] == "fake-only"
    assert (
        report["real_provider"]
        == report["durable_distributed_budget"]
        == report["G4_benchmark"]
        == "PENDING"
    )


@pytest.mark.asyncio
async def test_single_success_reserves_before_entry_and_releases_known_unused_capacity() -> None:
    c = build()
    result = await c.dispatcher.generate(demo_intent(), c.principal, c.ledger)
    assert calls(c) == {"cloud-cheap": 0, "local-fast": 0, "local-standard": 1}
    assert result.response.usage == usage()
    assert c.ledger.snapshot.charged == DispatchCharge(
        calls=1, tokens=60, cost_usd=Decimal("0.0001")
    )
    assert c.ledger.snapshot.pending == 0 and len(result.attempts) == 1
    assert "private synthetic result" not in repr(
        result
    ) and "private synthetic result" not in repr(c.ledger.snapshot)


@pytest.mark.parametrize(
    "error",
    [
        ProviderUnavailableError(retryable=True, usage=usage()),
        OperationTimeoutError(retryable=True, usage=usage()),
    ],
)
@pytest.mark.asyncio
async def test_transient_error_falls_back_once_to_fresh_allowed_target(error: AegisError) -> None:
    c = build(first=error)
    result = await c.dispatcher.generate(demo_intent(), c.principal, c.ledger)
    assert [a.target.target_id for a in result.attempts] == ["local-standard", "local-fast"]
    assert result.response.usage.llm_calls == 2 and c.ledger.snapshot.pending == 0
    assert result.attempts[0].error_code == error.code
    assert calls(c)["cloud-cheap"] == 0


@pytest.mark.parametrize(
    "error",
    [
        ForbiddenError(usage=usage()),
        InvalidInputError(usage=usage()),
        VerificationFailedError(retryable=True, usage=usage()),
        InternalError(usage=usage()),
        ProviderUnavailableError(retryable=False, usage=usage()),
    ],
)
@pytest.mark.asyncio
async def test_nontransient_or_forbidden_invalid_output_never_falls_back(error: AegisError) -> None:
    c = build(first=error)
    with pytest.raises(type(error)) as observed:
        await c.dispatcher.generate(demo_intent(), c.principal, c.ledger)
    assert observed.value.usage.llm_calls == 1 and calls(c)["local-fast"] == 0
    assert c.ledger.snapshot.pending == 0


@pytest.mark.parametrize("limit", [1, 2, 4])
@pytest.mark.asyncio
async def test_attempt_limit_and_no_target_replay_bound_fallback(limit: int) -> None:
    c = build(
        first=ProviderUnavailableError(retryable=True, usage=usage()),
        second=ProviderUnavailableError(retryable=True, usage=usage()),
        config=DispatchConfig(max_attempts=limit),
    )
    with pytest.raises(ProviderUnavailableError) as error:
        await c.dispatcher.generate(demo_intent(), c.principal, c.ledger)
    assert calls(c)["local-standard"] == 1 and calls(c)["local-fast"] == int(limit > 1)
    assert calls(c)["cloud-cheap"] == 0 and len(error.value.attempts) == min(limit, 2)


@pytest.mark.parametrize(
    "caps", [{"max_calls": 0}, {"max_tokens": 1099}, {"max_cost_usd": "0.0029"}]
)
@pytest.mark.asyncio
async def test_no_reservation_capacity_means_zero_calls(caps: dict[str, object]) -> None:
    c = build(budget=DispatchBudget.model_validate(demo_budget().model_dump() | caps))
    with pytest.raises(BudgetExceededError):
        await c.dispatcher.generate(demo_intent(), c.principal, c.ledger)
    assert sum(calls(c).values()) == 0 and c.ledger.snapshot.pending == 0


@pytest.mark.asyncio
async def test_missing_failed_usage_retains_full_bound_and_can_block_fallback() -> None:
    budget = DispatchBudget.model_validate(demo_budget().model_dump() | {"max_cost_usd": "0.0031"})
    unknown = build(first=ProviderUnavailableError(retryable=True), budget=budget)
    with pytest.raises(BudgetExceededError) as error:
        await unknown.dispatcher.generate(demo_intent(), unknown.principal, unknown.ledger)
    assert error.value.usage.cost_usd is None and error.value.usage.total_tokens is None
    assert unknown.ledger.snapshot.charged.cost_usd == Decimal("0.003")
    assert calls(unknown)["local-fast"] == 0
    known = build(first=ProviderUnavailableError(retryable=True, usage=usage()), budget=budget)
    result = await known.dispatcher.generate(demo_intent(), known.principal, known.ledger)
    assert result.response.usage.llm_calls == 2 and result.response.usage.cost_usd == Decimal(
        "0.0002"
    )


@pytest.mark.asyncio
async def test_missing_success_usage_stays_unknown_while_charge_holds_full_bound() -> None:
    c = build(first=FakeCompletion(text="unknown measurements"))
    result = await c.dispatcher.generate(demo_intent(), c.principal, c.ledger)
    assert result.response.usage.cost_usd is None and result.response.usage.total_tokens is None
    assert c.ledger.snapshot.charged == DispatchCharge(
        calls=1, tokens=1100, cost_usd=Decimal("0.003")
    )


@pytest.mark.parametrize(
    "reported",
    [usage(cost_usd="0.0031"), usage(input_tokens=1100, output_tokens=100, total_tokens=1200)],
)
@pytest.mark.asyncio
async def test_usage_overrun_is_retained_and_stops_all_further_calls(reported: Usage) -> None:
    c = build(first=FakeCompletion(text="overrun", usage=reported))
    with pytest.raises(BudgetExceededError):
        await c.dispatcher.generate(demo_intent(), c.principal, c.ledger)
    assert c.ledger.snapshot.usage == reported and c.ledger.snapshot.pending == 0
    assert calls(c)["local-fast"] == 0
    with pytest.raises(BudgetExceededError):
        await c.dispatcher.generate(demo_intent(), c.principal, c.ledger)
    assert calls(c)["local-standard"] == 1


@pytest.mark.parametrize("flag,scope", [(False, True), (True, False)])
@pytest.mark.asyncio
async def test_selection_permission_is_not_dispatch_permission(flag: bool, scope: bool) -> None:
    p = (
        demo_principal()
        if scope
        else Principal.model_validate(
            demo_principal().model_dump() | {"scopes": ("routing:select",)}
        )
    )
    grant = RoutingGrant.model_validate(
        demo_dispatch_grant().model_dump() | {"allow_fake_dispatch": flag}
    )
    c = build(principal=p, grant=grant)
    with pytest.raises(ForbiddenError):
        await c.dispatcher.generate(demo_intent(), p, c.ledger)
    assert sum(calls(c).values()) == 0 and c.ledger.snapshot.charged == DispatchCharge()


@pytest.mark.parametrize("at", [2, 4])
@pytest.mark.asyncio
async def test_revocation_after_reserve_or_before_fallback_prevents_next_call(at: int) -> None:
    c = build(first=ProviderUnavailableError(retryable=True, usage=usage()))
    c.policy.at = at
    c.policy.callback = lambda: c.policy.set_grant(
        RoutingGrant.model_validate(
            demo_dispatch_grant().model_dump() | {"allow_fake_dispatch": False}
        ),
        demo_admin(),
    )
    with pytest.raises(ForbiddenError):
        await c.dispatcher.generate(demo_intent(), c.principal, c.ledger)
    assert calls(c)["local-standard"] == int(at == 4) and calls(c)["local-fast"] == 0
    assert c.ledger.snapshot.pending == 0
    if at == 2:
        assert c.ledger.snapshot.charged == DispatchCharge()


@pytest.mark.asyncio
async def test_inflight_revocation_withholds_success_but_keeps_incured_usage() -> None:
    c = build()

    def revoke(response: ModelResponse) -> ModelResponse:
        c.policy.set_grant(
            RoutingGrant.model_validate(
                demo_dispatch_grant().model_dump() | {"allow_fake_dispatch": False}
            ),
            demo_admin(),
        )
        return response

    c.providers["local-standard"].after = revoke
    with pytest.raises(ForbiddenError) as error:
        await c.dispatcher.generate(demo_intent(), c.principal, c.ledger)
    assert error.value.usage == usage() and c.ledger.snapshot.usage == usage()
    assert c.ledger.snapshot.pending == 0 and calls(c)["local-fast"] == 0


@pytest.mark.asyncio
async def test_actual_messages_scope_and_input_hash_cannot_be_rebound() -> None:
    c = build()
    for intent in [
        demo_intent().model_copy(update={"task_id": "other"}),
        demo_intent().model_copy(
            update={"messages": (ModelMessage(role="user", content="different data"),)}
        ),
    ]:
        with pytest.raises(VerificationFailedError):
            await c.dispatcher.generate(intent, c.principal, c.ledger)
    other = Principal.model_validate(c.principal.model_dump() | {"tenant_id": "B"})
    with pytest.raises(VerificationFailedError) as error:
        await c.dispatcher.generate(demo_intent(), other, c.ledger)
    assert error.value.usage is None and sum(calls(c).values()) == 0


@pytest.mark.asyncio
async def test_incoming_call_ceiling_cannot_increase_or_ignore_actual_ledger_budget() -> None:
    c = build()
    intent = DispatchRequest.model_validate(
        demo_intent().model_dump()
        | {"routing": demo_intent().routing.model_dump() | {"remaining_llm_calls": 0}}
    )
    with pytest.raises(BudgetExceededError):
        await c.dispatcher.generate(intent, c.principal, c.ledger)
    assert sum(calls(c).values()) == 0


@pytest.mark.asyncio
async def test_concurrent_call_sees_reserved_capacity_and_cannot_overspend() -> None:
    caps = DispatchBudget.model_validate(
        demo_budget().model_dump() | {"max_calls": 1, "max_tokens": 1100, "max_cost_usd": "0.003"}
    )
    c = build(budget=caps)
    entered, release = asyncio.Event(), asyncio.Event()

    async def pause(_: ModelRequest) -> None:
        entered.set()
        await release.wait()

    c.providers["local-standard"].before = pause
    task = asyncio.create_task(c.dispatcher.generate(demo_intent(), c.principal, c.ledger))
    await asyncio.wait_for(entered.wait(), 1.0)
    try:
        with pytest.raises(BudgetExceededError):
            await c.dispatcher.generate(demo_intent(), c.principal, c.ledger)
        assert c.ledger.snapshot.pending == 1 and calls(c)["local-standard"] == 1
    finally:
        release.set()
        await task
    assert c.ledger.snapshot.pending == 0 and c.ledger.snapshot.charged.calls == 1


@pytest.mark.parametrize("when", ["reserved", "inflight"])
@pytest.mark.asyncio
async def test_cancellation_refunds_only_never_dispatched_work(when: str) -> None:
    c = build()
    entered = asyncio.Event()

    async def wait(_: ModelRequest) -> None:
        entered.set()
        await asyncio.Event().wait()

    if when == "reserved":
        c.policy.at = 2
        c.policy.callback = lambda: asyncio.current_task().cancel()
    else:
        c.providers["local-standard"].before = wait
    task = asyncio.create_task(c.dispatcher.generate(demo_intent(), c.principal, c.ledger))
    if when == "inflight":
        await asyncio.wait_for(entered.wait(), 1.0)
        task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert c.ledger.snapshot.pending == 0 and calls(c)["local-fast"] == 0
    assert c.ledger.snapshot.charged.calls == int(when == "inflight")
    if when == "inflight":
        assert (
            c.ledger.snapshot.usage.cost_usd is None
            and c.ledger.snapshot.charged.cost_usd == Decimal("0.003")
        )


@pytest.mark.asyncio
async def test_real_async_timeout_falls_back_with_unknown_first_usage() -> None:
    c = build(config=DispatchConfig(attempt_timeout_seconds=0.01))

    async def slow(_: ModelRequest) -> None:
        await asyncio.sleep(10.0)

    c.providers["local-standard"].before = slow
    result = await c.dispatcher.generate(demo_intent(), c.principal, c.ledger)
    assert [a.error_code for a in result.attempts] == [OperationTimeoutError.code, None]
    assert result.response.usage.cost_usd is None and result.response.usage.llm_calls == 2
    assert c.ledger.snapshot.pending == 0


@pytest.mark.parametrize("elapsed", [2.0, 31.0])
@pytest.mark.asyncio
async def test_no_yield_completion_obeys_attempt_and_task_deadline(elapsed: float) -> None:
    c = build(config=DispatchConfig(attempt_timeout_seconds=1.0))

    async def advance(_: ModelRequest) -> None:
        c.clock[0] += elapsed

    c.providers["local-standard"].before = advance
    if elapsed < 30:
        result = await c.dispatcher.generate(demo_intent(), c.principal, c.ledger)
        assert result.attempts[0].error_code == OperationTimeoutError.code
        assert len(result.attempts) == 2
    else:
        with pytest.raises(OperationTimeoutError) as error:
            await c.dispatcher.generate(demo_intent(), c.principal, c.ledger)
        assert error.value.usage.llm_calls == 1 and calls(c)["local-fast"] == 0
    assert c.ledger.snapshot.pending == 0


@pytest.mark.asyncio
async def test_deadline_crossing_during_final_auth_releases_reservation_without_call() -> None:
    c = build()
    c.policy.at = 2
    c.policy.callback = lambda: c.clock.__setitem__(0, 40.0)
    with pytest.raises(OperationTimeoutError):
        await c.dispatcher.generate(demo_intent(), c.principal, c.ledger)
    assert sum(calls(c).values()) == 0 and c.ledger.snapshot.charged == DispatchCharge()


@pytest.mark.parametrize("wrong", ["model", "attempts", "mode", "usage"])
@pytest.mark.asyncio
async def test_wrong_identity_hidden_retries_or_invalid_measurements_stop_dispatch(
    wrong: str,
) -> None:
    c = build()

    def change(response: ModelResponse) -> ModelResponse:
        update = {
            "model": {"model": "foreign-model"},
            "attempts": {"attempts": (GenerationAttempt(attempt=1, usage=usage()),)},
            "mode": {"messages": (), "structured_action": {"type": "STOP", "reason": "forged"}},
            "usage": {"usage": {"llm_calls": 2}},
        }[wrong]
        return response.model_copy(update=update)

    c.providers["local-standard"].after = change
    with pytest.raises(VerificationFailedError):
        await c.dispatcher.generate(demo_intent(), c.principal, c.ledger)
    assert c.ledger.snapshot.blocked is not None and c.ledger.snapshot.pending == 0
    assert calls(c)["local-fast"] == 0


@pytest.mark.parametrize("at", [2, 3])
@pytest.mark.asyncio
async def test_rotated_provider_pin_is_rejected_before_entry_or_refunded(at: int) -> None:
    c = build()
    p = c.providers["local-standard"]
    p.read_at = at
    p.read_hook = lambda: setattr(
        p,
        "binding_override",
        p.adapter.binding.model_copy(update={"cost_bound_usd": Decimal("0.004")}),
    )
    with pytest.raises(VerificationFailedError):
        await c.dispatcher.generate(demo_intent(), c.principal, c.ledger)
    assert p.calls == 0 and c.ledger.snapshot.charged == DispatchCharge()


def test_registry_does_not_accept_raw_unbounded_provider_or_mismatched_target() -> None:
    policy = HookPolicy(version="synthetic-v1", grants=(demo_dispatch_grant(),))
    with pytest.raises(InvalidInputError):
        BoundedFakeDispatcher(
            demo_catalog(), policy=policy, providers={"local-standard": FakeLLMProvider([])}
        )
    c = build()
    with pytest.raises(InvalidInputError):
        BoundedFakeDispatcher(
            demo_catalog(), policy=policy, providers={"local-standard": c.providers["local-fast"]}
        )


@pytest.mark.asyncio
async def test_unknown_provider_failure_is_safe_and_not_retried() -> None:
    c = build()

    async def crash(_: ModelRequest) -> None:
        raise RuntimeError("private fake provider details")

    c.providers["local-standard"].before = crash
    with pytest.raises(InternalError) as error:
        await c.dispatcher.generate(demo_intent(), c.principal, c.ledger)
    assert "private" not in str(error.value) and error.value.usage.cost_usd is None
    assert c.ledger.snapshot.pending == 0 and calls(c)["local-fast"] == 0


@pytest.mark.asyncio
async def test_suppressed_timeout_cancellation_cannot_publish_late_success() -> None:
    c = build(config=DispatchConfig(attempt_timeout_seconds=0.01))

    async def suppress(_: ModelRequest) -> None:
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            pass

    c.providers["local-standard"].before = suppress
    result = await c.dispatcher.generate(demo_intent(), c.principal, c.ledger)
    assert len(result.attempts) == 2
    assert result.attempts[0].error_code == OperationTimeoutError.code
    assert c.ledger.snapshot.pending == 0


@pytest.mark.asyncio
async def test_another_inflight_bound_violation_blocks_publication_for_shared_task() -> None:
    c = build()
    c.providers["local-standard"].adapter._provider = FakeLLMProvider(
        [
            FakeCompletion(text="bad bound", usage=usage(cost_usd="0.0031")),
            FakeCompletion(text="otherwise valid", usage=usage()),
        ]
    )
    entered, release = asyncio.Event(), asyncio.Event()

    async def pause_first(_: ModelRequest) -> None:
        if c.providers["local-standard"].calls == 1:
            entered.set()
            await release.wait()

    c.providers["local-standard"].before = pause_first
    first = asyncio.create_task(c.dispatcher.generate(demo_intent(), c.principal, c.ledger))
    await asyncio.wait_for(entered.wait(), 1.0)
    try:
        with pytest.raises(BudgetExceededError):
            await c.dispatcher.generate(demo_intent(), c.principal, c.ledger)
    finally:
        release.set()
        with pytest.raises(BudgetExceededError):
            await first
    assert c.ledger.snapshot.pending == 0 and c.ledger.snapshot.usage.llm_calls == 2
    assert calls(c)["local-fast"] == 0


@pytest.mark.asyncio
async def test_hidden_retry_trace_on_error_is_accounted_but_never_falls_back() -> None:
    error = ProviderUnavailableError(
        retryable=True, usage=usage(), attempts=(GenerationAttempt(attempt=1, usage=usage()),)
    )
    c = build(first=error)
    with pytest.raises(VerificationFailedError):
        await c.dispatcher.generate(demo_intent(), c.principal, c.ledger)
    assert c.ledger.snapshot.pending == 0 and c.ledger.snapshot.blocked is not None
    assert calls(c)["local-fast"] == 0


@pytest.mark.asyncio
async def test_action_response_is_a_proposal_and_no_tool_or_code_executor_is_present() -> None:
    c = build(
        first=FakeCompletion(text='{"action":{"type":"STOP","reason":"synthetic"}}', usage=usage())
    )
    intent = demo_intent()
    routing = RoutingRequest.model_validate(
        intent.routing.model_dump()
        | {
            "output_mode": "action",
            "input_digest": dispatch_input_digest(intent.messages, "action", 100),
        }
    )
    result = await c.dispatcher.generate(
        DispatchRequest(task_id=intent.task_id, routing=routing, messages=intent.messages),
        c.principal,
        c.ledger,
    )
    assert result.response.structured_action is not None and not result.response.messages
    assert result.response.usage.llm_calls == 1 and calls(c)["local-fast"] == 0


@pytest.mark.asyncio
async def test_result_contract_refuses_wrong_scope_or_unaccounted_success() -> None:
    c = build()
    result = await c.dispatcher.generate(demo_intent(), c.principal, c.ledger)
    for accounting in [
        result.accounting.model_copy(update={"scope_hash": "b" * 64}),
        result.accounting.model_copy(update={"charged": DispatchCharge()}),
    ]:
        with pytest.raises(ValidationError):
            type(result).model_validate(result.model_dump() | {"accounting": accounting})


@pytest.mark.asyncio
async def test_pending_cancel_wins_over_clock_deadline_error_without_spending() -> None:
    c = build()

    def cancel_and_expire() -> float:
        task = asyncio.current_task()
        assert task is not None
        task.cancel()
        return 40.0

    c.ledger._clock = cancel_and_expire
    with pytest.raises(asyncio.CancelledError):
        await asyncio.create_task(c.dispatcher.generate(demo_intent(), c.principal, c.ledger))
    assert sum(calls(c).values()) == 0 and c.ledger.snapshot.charged == DispatchCharge()
