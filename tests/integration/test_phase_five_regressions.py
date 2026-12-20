"""P5-04 review: local failures/accounting; no live provider, Redis or runtime."""

import asyncio
from decimal import Decimal

import pytest
from pydantic import ValidationError
from test_fake_dispatch import build as dispatch_case
from test_fake_dispatch import calls, usage

from aegis.core.cache import CacheGrant, CacheLimits, CacheValue, ExactCacheContext
from aegis.core.contracts import Principal
from aegis.core.dispatch import DispatchCharge, DispatchReservation, FakeDispatchResult
from aegis.core.errors import (
    BudgetExceededError,
    ErrorCode,
    ForbiddenError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.llm import ModelResponse
from aegis.gateway.cache_policy import InMemoryCachePolicy
from aegis.gateway.dispatch_budget import LocalDispatchBudgetLedger
from aegis.gateway.exact_cache import InMemoryExactCache
from aegis.gateway.router import PolicyFirstModelRouter
from aegis.gateway.routing_policy import InMemoryRoutingPolicy
from apps.cache_smoke import demo_admin as cache_admin
from apps.cache_smoke import demo_context as cache_context
from apps.cache_smoke import demo_grant as cache_grant
from apps.cache_smoke import demo_principal as cache_principal
from apps.fake_dispatch_smoke import demo_budget, demo_intent, demo_scope
from apps.routing_smoke import demo_catalog, demo_grant, demo_principal, demo_request


def cancel_then_raise(error: type[Exception]) -> None:
    task = asyncio.current_task()
    assert task is not None
    task.cancel()
    raise error()


@pytest.mark.parametrize(
    "operation,phase",
    [
        ("get", "authorize"),
        ("get", "check1"),
        ("get", "check2"),
        ("put", "authorize"),
        ("put", "check1"),
        ("put", "check2"),
        ("invalidate", "authorize"),
        ("invalidate", "check1"),
    ],
)
@pytest.mark.parametrize("error", [ForbiddenError, RuntimeError])
@pytest.mark.asyncio
async def test_cache_pending_cancel_is_not_masked_by_policy_failure(
    monkeypatch: pytest.MonkeyPatch, operation: str, phase: str, error: type[Exception]
) -> None:
    policy = InMemoryCachePolicy(version="synthetic-v1", grants=(cache_grant(),))
    cache = InMemoryExactCache(policy=policy, clock=lambda: 10.0)
    await cache.put(cache_context(), CacheValue(data={"text": "retained"}), cache_principal())
    before = cache.entry_count, cache.total_bytes
    method = "authorize" if phase == "authorize" else "check"
    original = getattr(policy, method)
    count = [0]

    def failing(*args: object) -> object:
        count[0] += 1
        if count[0] == (2 if phase == "check2" else 1):
            cancel_then_raise(error)
        return original(*args)

    async def work() -> None:
        if operation == "get":
            await cache.get(cache_context(), cache_principal())
        elif operation == "put":
            await cache.put(
                cache_context(), CacheValue(data={"text": "replacement"}), cache_principal()
            )
        else:
            await cache.invalidate(cache_context(), cache_admin())

    with monkeypatch.context() as patch:
        patch.setattr(policy, method, failing)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.create_task(work())
    assert (cache.entry_count, cache.total_bytes) == before
    hit = await cache.get(cache_context(), cache_principal())
    assert hit is not None and hit.value.data == {"text": "retained"}


@pytest.mark.parametrize("operation", ["get", "put"])
@pytest.mark.parametrize("failure", ["raise", "nan"])
@pytest.mark.asyncio
async def test_cache_cancel_wins_over_failed_clock(operation: str, failure: str) -> None:
    policy = InMemoryCachePolicy(version="synthetic-v1", grants=(cache_grant(),))
    cache = InMemoryExactCache(policy=policy, clock=lambda: 10.0)
    await cache.put(cache_context(), CacheValue(data={"text": "retained"}), cache_principal())
    before = cache.entry_count, cache.total_bytes

    def clock() -> float:
        task = asyncio.current_task()
        assert task is not None
        task.cancel()
        if failure == "raise":
            raise RuntimeError("private clock")
        return float("nan")

    cache._clock = clock

    async def work() -> None:
        if operation == "get":
            await cache.get(cache_context(), cache_principal())
        else:
            await cache.put(
                cache_context(), CacheValue(data={"text": "replacement"}), cache_principal()
            )

    with pytest.raises(asyncio.CancelledError):
        await asyncio.create_task(work())
    assert (cache.entry_count, cache.total_bytes) == before


@pytest.mark.parametrize(
    "operation,phase",
    [
        ("select", "authorize"),
        ("select", "check1"),
        ("select", "check2"),
        ("check", "check1"),
        ("check", "check2"),
    ],
)
@pytest.mark.parametrize("error", [ForbiddenError, RuntimeError])
@pytest.mark.asyncio
async def test_router_pending_cancel_is_not_masked_by_policy_failure(
    monkeypatch: pytest.MonkeyPatch, operation: str, phase: str, error: type[Exception]
) -> None:
    policy = InMemoryRoutingPolicy(version="synthetic-v1", grants=(demo_grant(),))
    router = PolicyFirstModelRouter(demo_catalog(), policy=policy)
    decision = await router.select(demo_request(), demo_principal())
    method = "authorize" if phase == "authorize" else "check"
    original = getattr(policy, method)
    count = [0]
    published: list[object] = []

    def failing(*args: object) -> object:
        count[0] += 1
        if count[0] == (2 if phase == "check2" else 1):
            cancel_then_raise(error)
        return original(*args)

    async def work() -> None:
        if operation == "select":
            published.append(await router.select(demo_request(), demo_principal()))
        else:
            router.check(decision, demo_request(), demo_principal())
            published.append("checked")

    with monkeypatch.context() as patch:
        patch.setattr(policy, method, failing)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.create_task(work())
    assert published == []
    router.check(decision, demo_request(), demo_principal())


def book() -> LocalDispatchBudgetLedger:
    return LocalDispatchBudgetLedger(demo_scope(), demo_budget(), clock=lambda: 10.0)


def reserve(ledger: LocalDispatchBudgetLedger) -> DispatchReservation:
    return ledger.reserve(
        "target",
        "a" * 64,
        DispatchCharge(calls=1, tokens=1100, cost_usd=Decimal("0.003")),
        expected_revision=ledger.snapshot.revision,
    )


@pytest.mark.parametrize("later", ["explicit_block", "invalid_settlement"])
def test_original_budget_breach_cannot_be_downgraded_by_later_failure(later: str) -> None:
    ledger = book()
    first = ledger.dispatched(reserve(ledger))
    second = ledger.dispatched(reserve(ledger))
    with pytest.raises(BudgetExceededError):
        ledger.settle(first, usage(cost_usd="0.0031"))
    if later == "explicit_block":
        ledger.block(ErrorCode.VERIFICATION_FAILED)
        ledger.settle(second, usage())
    else:
        with pytest.raises(VerificationFailedError):
            ledger.settle(second, {"cost_usd": "NaN"})
    assert ledger.snapshot.blocked == ErrorCode.BUDGET_EXCEEDED
    assert ledger.snapshot.pending == 0
    with pytest.raises(BudgetExceededError):
        reserve(ledger)


@pytest.mark.parametrize("measurement", ["known", "partial", "unknown"])
@pytest.mark.parametrize("field", ["tokens", "cost_usd"])
def test_settled_receipt_cannot_undercharge_known_or_unknown_usage(
    measurement: str, field: str
) -> None:
    ledger = book()
    data = (
        usage()
        if measurement == "known"
        else usage(output_tokens=None, total_tokens=None, cost_usd=None)
        if measurement == "partial"
        else None
    )
    receipt = ledger.settle(ledger.dispatched(reserve(ledger)), data)
    forged = receipt.charged.model_dump() | {field: 0}
    with pytest.raises(ValidationError):
        DispatchReservation.model_validate(receipt.model_dump() | {"charged": forged})


def test_settled_receipt_cannot_claim_hidden_tool_usage() -> None:
    ledger = book()
    receipt = ledger.settle(ledger.dispatched(reserve(ledger)), usage())
    forged = receipt.usage.model_dump() | {"tool_calls": 1}
    with pytest.raises(ValidationError):
        DispatchReservation.model_validate(receipt.model_dump() | {"usage": forged})


@pytest.mark.parametrize("field", ["tokens", "cost_usd"])
@pytest.mark.asyncio
async def test_result_task_charge_must_cover_its_local_attempts(field: str) -> None:
    c = dispatch_case()
    result = await c.dispatcher.generate(demo_intent(), c.principal, c.ledger)
    charged = result.accounting.charged.model_dump() | {field: 0}
    snapshot = result.accounting.model_dump() | {"charged": charged}
    with pytest.raises(ValidationError):
        FakeDispatchResult.model_validate(result.model_dump() | {"accounting": snapshot})


@pytest.mark.asyncio
async def test_result_cannot_alias_one_reservation_as_two_attempts() -> None:
    c = dispatch_case(first=ProviderUnavailableError(retryable=True, usage=usage()))
    result = await c.dispatcher.generate(demo_intent(), c.principal, c.ledger)
    first, second = result.attempts
    changed = second.reservation.model_copy(
        update={"reservation_id": first.reservation.reservation_id}
    )
    attempts = (first, second.model_copy(update={"reservation": changed}))
    with pytest.raises(ValidationError):
        FakeDispatchResult.model_validate(result.model_dump() | {"attempts": attempts})


def pipeline_principal() -> Principal:
    from apps.fake_dispatch_smoke import demo_principal as dispatch_principal

    p = dispatch_principal()
    return Principal.model_validate(
        p.model_dump() | {"scopes": (*p.scopes, "cache:read", "cache:write")}
    )


def pipeline_context(model: str = "local-standard") -> ExactCacheContext:
    return ExactCacheContext.model_validate(
        cache_context().model_dump()
        | {
            "input_digest": demo_intent().routing.input_digest,
            "model_provider": "fake",
            "model_name": model,
            "model_revision": "v1",
        }
    )


@pytest.mark.asyncio
async def test_explicit_cold_fake_pipeline_and_authorized_warm_hit_preserve_task_budget() -> None:
    principal = pipeline_principal()
    c = dispatch_case(principal=principal, budget=demo_budget().model_copy(update={"max_calls": 1}))
    policy = InMemoryCachePolicy(version="synthetic-v1", grants=(cache_grant(),))
    cache = InMemoryExactCache(policy=policy)
    ctx = pipeline_context()
    assert await cache.get(ctx, principal) is None
    response = await c.dispatcher.generate(demo_intent(), principal, c.ledger)
    assert response.response.model == ctx.model_name
    await cache.put(
        ctx, CacheValue(data={"text": response.response.messages[0].content}), principal
    )
    before = c.ledger.snapshot
    assert before.charged.calls == before.budget.max_calls
    hit = await cache.get(ctx, principal)
    assert hit is not None and hit.value.data["text"] == response.response.messages[0].content
    assert c.ledger.snapshot == before and sum(calls(c).values()) == 1
    policy.set_grant(
        CacheGrant.model_validate(cache_grant().model_dump() | {"roles": ()}), cache_admin()
    )
    with pytest.raises(ForbiddenError):
        await cache.get(ctx, principal)
    assert c.ledger.snapshot == before and sum(calls(c).values()) == 1


@pytest.mark.parametrize("cache_failure", ["revoke", "capacity"])
@pytest.mark.asyncio
async def test_cache_publication_failure_never_refunds_or_retries_completed_fake_work(
    cache_failure: str,
) -> None:
    principal = pipeline_principal()
    c = dispatch_case(principal=principal)
    policy = InMemoryCachePolicy(version="synthetic-v1", grants=(cache_grant(),))
    cache = InMemoryExactCache(
        policy=policy,
        limits=CacheLimits(max_entry_bytes=1) if cache_failure == "capacity" else None,
    )
    assert await cache.get(pipeline_context(), principal) is None

    if cache_failure == "revoke":

        def revoke(response: ModelResponse) -> ModelResponse:
            policy.set_grant(
                CacheGrant.model_validate(cache_grant().model_dump() | {"roles": ()}), cache_admin()
            )
            return response

        c.providers["local-standard"].after = revoke

    result = await c.dispatcher.generate(demo_intent(), principal, c.ledger)
    expected = ForbiddenError if cache_failure == "revoke" else BudgetExceededError
    with pytest.raises(expected):
        await cache.put(
            pipeline_context(),
            CacheValue(data={"text": result.response.messages[0].content}),
            principal,
        )
    assert cache.entry_count == 0 and cache.total_bytes == 0
    assert c.ledger.snapshot.charged.calls == 1 and c.ledger.snapshot.pending == 0
    assert c.ledger.snapshot.usage == usage() and sum(calls(c).values()) == 1


@pytest.mark.asyncio
async def test_fallback_result_is_cached_under_actual_final_model_only() -> None:
    principal = pipeline_principal()
    c = dispatch_case(
        principal=principal, first=ProviderUnavailableError(retryable=True, usage=usage())
    )
    policy = InMemoryCachePolicy(version="synthetic-v1", grants=(cache_grant(),))
    cache = InMemoryExactCache(policy=policy)
    result = await c.dispatcher.generate(demo_intent(), principal, c.ledger)
    assert result.response.model == "local-fast"
    ctx = pipeline_context(result.response.model)
    await cache.put(ctx, CacheValue(data={"text": result.response.messages[0].content}), principal)
    assert await cache.get(pipeline_context("local-standard"), principal) is None
    hit = await cache.get(ctx, principal)
    assert hit is not None and hit.key.context.model_name == "local-fast"
    assert sum(calls(c).values()) == 2 and c.ledger.snapshot.usage.llm_calls == 2


@pytest.mark.asyncio
async def test_policy_outage_at_warm_cache_fails_without_new_fake_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    principal = pipeline_principal()
    c = dispatch_case(principal=principal)
    policy = InMemoryCachePolicy(version="synthetic-v1", grants=(cache_grant(),))
    cache = InMemoryExactCache(policy=policy)
    await cache.put(pipeline_context(), CacheValue(data={"text": "retained"}), principal)

    def unavailable(*args: object) -> None:
        raise RuntimeError("private policy connection")

    monkeypatch.setattr(policy, "authorize", unavailable)
    with pytest.raises(ProviderUnavailableError) as error:
        await cache.get(pipeline_context(), principal)
    assert "private" not in str(error.value) and sum(calls(c).values()) == 0
    assert c.ledger.snapshot.charged == DispatchCharge()


@pytest.mark.asyncio
async def test_task_snapshot_may_include_other_settled_attempts_without_requiring_equality() -> (
    None
):
    c = dispatch_case()
    other = reserve(c.ledger)
    c.ledger.settle(c.ledger.dispatched(other), usage())
    result = await c.dispatcher.generate(demo_intent(), c.principal, c.ledger)
    assert result.response.usage.llm_calls == 1 and result.accounting.usage.llm_calls == 2
    assert result.accounting.charged.tokens == 120
    assert result.accounting.charged.cost_usd == Decimal("0.0002")
    FakeDispatchResult.model_validate(result.model_dump())


@pytest.mark.parametrize("measurement", ["zero", "partial", "unknown", "overrun"])
def test_valid_conservative_or_overrun_receipts_still_decode(measurement: str) -> None:
    ledger = book()
    started = ledger.dispatched(reserve(ledger))
    value = {
        "zero": usage(input_tokens=0, output_tokens=0, total_tokens=0, cost_usd="0"),
        "partial": usage(total_tokens=None, cost_usd=None),
        "unknown": None,
        "overrun": usage(cost_usd="0.0031"),
    }[measurement]
    if measurement == "overrun":
        with pytest.raises(BudgetExceededError):
            ledger.settle(started, value)
        receipt = ledger.read(started.reservation_id)
    else:
        receipt = ledger.settle(started, value)
    assert DispatchReservation.model_validate(receipt.model_dump()) == receipt
