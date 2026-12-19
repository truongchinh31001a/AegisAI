"""GAT-01/02/03/04/07 subset with an exact in-memory cache and explicit policy."""

import asyncio
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace

import pytest

from aegis.core.cache import (
    CacheAuthorization,
    CacheGrant,
    CacheLimits,
    CacheOperation,
    CacheValue,
    ExactCacheContext,
)
from aegis.core.contracts import Principal, Role
from aegis.core.errors import (
    BudgetExceededError,
    ForbiddenError,
    InvalidInputError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.json import parse_json
from aegis.gateway.cache_policy import InMemoryCachePolicy
from aegis.gateway.exact_cache import InMemoryExactCache, _Stored, cache_input_digest
from apps.cache_smoke import demo_admin, demo_context, demo_grant, demo_principal, run_smoke


class HookPolicy:
    def __init__(self, inner: InMemoryCachePolicy) -> None:
        self.inner = inner
        self.before_check: Callable[[], None] | None = None
        self.checks = 0
        self.at_check = 1

    def authorize(
        self, context: ExactCacheContext, principal: Principal, operation: CacheOperation
    ) -> CacheAuthorization:
        return self.inner.authorize(context, principal, operation)

    def check(
        self, authorization: CacheAuthorization, context: ExactCacheContext, principal: Principal
    ) -> None:
        self.checks += 1
        if self.before_check is not None and self.checks == self.at_check:
            callback, self.before_check = self.before_check, None
            callback()
        self.inner.check(authorization, context, principal)

    def arm(self, callback: Callable[[], None], *, at: int = 1) -> None:
        self.checks, self.at_check, self.before_check = 0, at, callback


class SpyEntries(OrderedDict[str, _Stored]):
    reads = 0

    def get(self, key: str, default: _Stored | None = None) -> _Stored | None:
        self.reads += 1
        return super().get(key, default)


@dataclass
class Case:
    cache: InMemoryExactCache
    policy: InMemoryCachePolicy
    hook: HookPolicy
    clock: list[float]


@pytest.fixture
def case() -> Case:
    policy = InMemoryCachePolicy(
        version="synthetic-v1", grants=(demo_grant(), demo_grant(tenant="B"))
    )
    hook = HookPolicy(policy)
    clock = [10.0]
    cache = InMemoryExactCache(policy=hook, clock=lambda: clock[0])
    return Case(cache, policy, hook, clock)


def another(context: ExactCacheContext, **changes: object) -> ExactCacheContext:
    return ExactCacheContext.model_validate(context.model_dump() | changes)


async def populate(c: Case, *, context: ExactCacheContext | None = None) -> None:
    await c.cache.put(
        context or demo_context(), CacheValue(data={"text": "private-output"}), demo_principal()
    )


@pytest.mark.asyncio
async def test_cold_warm_smoke_and_pending_real_gates() -> None:
    report = await run_smoke()
    assert (report["cold"], report["warm"], report["fake_provider_calls"]) == ("MISS", "HIT", 1)
    assert report["cross_tenant"] == "MISS" and report["viewer_denied"] is True
    assert report["revoked_denied"] is True and report["regrant_miss"] is True
    assert report["invalidation_miss"] is True and report["ttl_boundary_miss"] is True
    assert report["semantic_cache"] == "DISABLED"
    assert (
        report["live_provider"]
        == report["live_bnpl"]
        == report["real_runtime_isolation"]
        == "PENDING"
    )


@pytest.mark.parametrize("operation", ["get", "put"])
@pytest.mark.asyncio
async def test_denied_principal_never_reads_or_mutates_warm_entries(
    case: Case, operation: str
) -> None:
    await populate(case)
    spy = SpyEntries(case.cache._entries)
    case.cache._entries = spy
    before = case.cache.entry_count, case.cache.total_bytes
    viewer = Principal.model_validate(demo_principal().model_dump() | {"roles": (Role.VIEWER,)})
    with pytest.raises(ForbiddenError):
        if operation == "get":
            await case.cache.get(demo_context(), viewer)
        else:
            await case.cache.put(demo_context(), CacheValue(data={"text": "attack"}), viewer)
    assert spy.reads == 0 and (case.cache.entry_count, case.cache.total_bytes) == before


@pytest.mark.asyncio
async def test_authorized_different_tenant_user_and_permission_fingerprint_miss(case: Case) -> None:
    await populate(case)
    for reader in [
        demo_principal(tenant="B"),
        demo_principal(user="second-analyst"),
        Principal.model_validate(demo_principal().model_dump() | {"scopes": ("cache:read",)}),
    ]:
        assert await case.cache.get(demo_context(), reader) is None
    assert await case.cache.get(demo_context(), demo_principal()) is not None


@pytest.mark.parametrize(
    "field,value",
    [
        ("input_digest", cache_input_digest({"question": "review  window", "currency": "VND"})),
        ("prompt_hash", "a" * 64),
        ("model_provider", "ollama"),
        ("model_name", "another"),
        ("model_revision", "v2"),
        ("retrieval_version", "v2"),
        ("configuration_hash", "b" * 64),
        ("output_schema_hash", "c" * 64),
    ],
)
@pytest.mark.asyncio
async def test_exact_near_match_cannot_reuse_result(case: Case, field: str, value: object) -> None:
    await populate(case)
    assert await case.cache.get(another(demo_context(), **{field: value}), demo_principal()) is None


@pytest.mark.asyncio
async def test_revoke_regrant_cannot_resurrect_old_entry(case: Case) -> None:
    await populate(case)
    case.policy.set_grant(
        CacheGrant.model_validate(demo_grant().model_dump() | {"roles": ()}), demo_admin()
    )
    spy = SpyEntries(case.cache._entries)
    case.cache._entries = spy
    with pytest.raises(ForbiddenError):
        await case.cache.get(demo_context(), demo_principal())
    assert spy.reads == 0
    case.policy.set_grant(demo_grant(), demo_admin())
    assert await case.cache.get(demo_context(), demo_principal()) is None


@pytest.mark.asyncio
async def test_source_version_change_denies_old_pins_and_new_source_misses(case: Case) -> None:
    await populate(case)
    deps = (
        demo_context().dependencies[0].model_copy(update={"version": "v2", "checksum": "d" * 64}),
    )
    case.policy.set_grant(
        CacheGrant.model_validate(demo_grant().model_dump() | {"dependencies": deps}), demo_admin()
    )
    with pytest.raises(ForbiddenError):
        await case.cache.get(demo_context(), demo_principal())
    assert (
        await case.cache.get(another(demo_context(), dependencies=deps), demo_principal()) is None
    )


@pytest.mark.parametrize("operation", ["get", "put"])
@pytest.mark.parametrize("at", [1, 2])
@pytest.mark.asyncio
async def test_revocation_at_access_or_publication_blocks_hit_and_population(
    case: Case, operation: str, at: int
) -> None:
    await populate(case)
    before = case.cache.entry_count, case.cache.total_bytes
    case.hook.arm(
        lambda: case.policy.set_grant(
            CacheGrant.model_validate(demo_grant().model_dump() | {"roles": ()}), demo_admin()
        ),
        at=at,
    )
    with pytest.raises(ForbiddenError):
        if operation == "get":
            await case.cache.get(demo_context(), demo_principal())
        else:
            await case.cache.put(
                demo_context(), CacheValue(data={"text": "replacement"}), demo_principal()
            )
    assert (case.cache.entry_count, case.cache.total_bytes) == before


@pytest.mark.parametrize("operation", ["get", "put"])
@pytest.mark.asyncio
async def test_pending_task_cancellation_is_checked_before_publication(
    case: Case, operation: str
) -> None:
    await populate(case)
    original = case.cache.entry_count, case.cache.total_bytes

    def cancel() -> None:
        task = asyncio.current_task()
        assert task is not None
        task.cancel()

    case.hook.arm(cancel, at=2)

    async def work() -> None:
        if operation == "get":
            await case.cache.get(demo_context(), demo_principal())
        else:
            await case.cache.put(
                demo_context(), CacheValue(data={"text": "replacement"}), demo_principal()
            )

    with pytest.raises(asyncio.CancelledError):
        await asyncio.create_task(work())
    assert (case.cache.entry_count, case.cache.total_bytes) == original


@pytest.mark.asyncio
async def test_expiry_boundary_and_expiry_during_final_policy_check(case: Case) -> None:
    await case.cache.put(
        demo_context(), CacheValue(data={"text": "data"}), demo_principal(), ttl_seconds=1.0
    )
    case.clock[0] = 10.999
    assert await case.cache.get(demo_context(), demo_principal()) is not None
    case.hook.arm(lambda: case.clock.__setitem__(0, 11.0), at=2)
    assert await case.cache.get(demo_context(), demo_principal()) is None
    assert case.cache.entry_count == 0 and case.cache.total_bytes == 0


@pytest.mark.parametrize("ttl", [0.0, -1.0, 10**1000, float("nan"), float("inf"), True])
@pytest.mark.asyncio
async def test_invalid_ttl_cannot_modify_existing_entry(case: Case, ttl: object) -> None:
    await populate(case)
    original = case.cache.total_bytes
    with pytest.raises(InvalidInputError):
        await case.cache.put(
            demo_context(),
            CacheValue(data={"text": "replacement"}),
            demo_principal(),
            ttl_seconds=ttl,
        )
    assert case.cache.total_bytes == original


@pytest.mark.parametrize("bad", [-1.0, float("nan"), float("inf"), True, "private-clock", 10**1000])
@pytest.mark.asyncio
async def test_invalid_clock_fails_safely(case: Case, bad: object) -> None:
    case.cache._clock = lambda: bad
    with pytest.raises(ProviderUnavailableError) as error:
        await case.cache.get(demo_context(), demo_principal())
    assert "private" not in str(error.value) and case.cache.entry_count == 0


@pytest.mark.asyncio
async def test_clock_regression_cannot_resurrect_expired_entry(case: Case) -> None:
    await populate(case)
    case.clock[0] = 9.0
    with pytest.raises(ProviderUnavailableError):
        await case.cache.get(demo_context(), demo_principal())
    case.clock[0] = 311.0
    assert await case.cache.get(demo_context(), demo_principal()) is None


@pytest.mark.parametrize(
    "corruption", ["json", "duplicate-key", "value", "key", "expiry", "scope", "size"]
)
@pytest.mark.asyncio
async def test_corrupt_entry_is_not_a_hit_or_recompute_and_releases_committed_bytes(
    case: Case, corruption: str
) -> None:
    await populate(case)
    digest, stored = next(iter(case.cache._entries.items()))
    payload = parse_json(stored.raw)
    assert isinstance(payload, dict)
    if corruption == "json":
        raw = stored.raw[:-1] + "x"
    elif corruption == "duplicate-key":
        raw = '{"checksum":"' + "0" * 64 + '",' + stored.raw[1:]
    elif corruption == "value":
        raw = stored.raw.replace("private-output", "PRIVATE-OUTPUT")
    elif corruption == "key":
        raw = stored.raw.replace('"tenant_id":"A"', '"tenant_id":"B"')
    elif corruption == "expiry":
        raw = stored.raw.replace('"expires_at":310.0', '"expires_at":311.0')
    else:
        raw = stored.raw if corruption == "scope" else stored.raw + " "
    case.cache._entries[digest] = replace(
        stored, raw=raw, scope=("B", *stored.scope[1:]) if corruption == "scope" else stored.scope
    )
    with pytest.raises(VerificationFailedError):
        await case.cache.get(demo_context(), demo_principal())
    assert case.cache.entry_count == case.cache.total_bytes == 0


@pytest.mark.asyncio
async def test_payload_and_returned_result_are_detached_from_storage(case: Case) -> None:
    value = CacheValue(data={"nested": ["original"]})
    await case.cache.put(demo_context(), value, demo_principal())
    value.data["nested"] = ["caller-mutated"]
    hit = await case.cache.get(demo_context(), demo_principal())
    assert hit is not None and hit.value.data == {"nested": ["original"]}
    hit.value.data["nested"] = ["reader-mutated"]
    again = await case.cache.get(demo_context(), demo_principal())
    assert again is not None and again.value.data == {"nested": ["original"]}


@pytest.mark.asyncio
async def test_entry_lru_replacement_and_byte_capacity_are_bounded(case: Case) -> None:
    c = InMemoryExactCache(
        policy=case.policy, limits=CacheLimits(max_entries=2), clock=lambda: 10.0
    )
    contexts = [
        another(demo_context(), input_digest=cache_input_digest({"q": i})) for i in range(3)
    ]
    for ctx in contexts[:2]:
        await c.put(ctx, CacheValue(data={"text": "data"}), demo_principal())
    assert await c.get(contexts[0], demo_principal()) is not None
    await c.put(contexts[2], CacheValue(data={"text": "data"}), demo_principal())
    assert await c.get(contexts[1], demo_principal()) is None
    assert c.entry_count == 2
    await c.put(contexts[0], CacheValue(data={"text": "replacement"}), demo_principal())
    assert c.entry_count == 2
    assert c.total_bytes == sum(x.reserved_bytes for x in c._entries.values())
    await populate(case)
    one_size = case.cache.total_bytes
    by_bytes = InMemoryExactCache(
        policy=case.policy, limits=CacheLimits(max_total_bytes=one_size * 2 - 1), clock=lambda: 10.0
    )
    for ctx in contexts[:2]:
        await by_bytes.put(ctx, CacheValue(data={"text": "private-output"}), demo_principal())
    assert by_bytes.entry_count == 1 and by_bytes.total_bytes <= one_size * 2 - 1


@pytest.mark.asyncio
async def test_oversized_write_preserves_existing_entries_without_eviction(case: Case) -> None:
    c = InMemoryExactCache(policy=case.policy, limits=CacheLimits(max_entry_bytes=4096))
    await c.put(demo_context(), CacheValue(data={"text": "small"}), demo_principal())
    before = c.total_bytes
    with pytest.raises(BudgetExceededError):
        await c.put(
            another(demo_context(), input_digest="f" * 64),
            CacheValue(data={"text": "x" * 4096}),
            demo_principal(),
        )
    assert c.total_bytes == before and c.entry_count == 1
    assert await c.get(demo_context(), demo_principal()) is not None


@pytest.mark.parametrize("limits", [CacheLimits(max_entries=0), CacheLimits(max_total_bytes=0)])
@pytest.mark.asyncio
async def test_disabled_cache_still_requires_authorization(case: Case, limits: CacheLimits) -> None:
    c = InMemoryExactCache(policy=case.policy, limits=limits)
    await c.put(demo_context(), CacheValue(data={"text": "data"}), demo_principal())
    assert await c.get(demo_context(), demo_principal()) is None and c.total_bytes == 0
    with pytest.raises(ForbiddenError):
        await c.get(demo_context(), demo_principal(user="unknown"))


@pytest.mark.asyncio
async def test_scoped_invalidation_covers_all_principals_but_not_foreign_tenant_or_namespace(
    case: Case,
) -> None:
    original = demo_context()
    other = another(original, namespace="other")
    case.policy.set_grant(
        CacheGrant.model_validate(demo_grant().model_dump() | {"namespace": "other"}), demo_admin()
    )
    readers = [demo_principal(), demo_principal(user="second-analyst"), demo_principal(tenant="B")]
    for reader in readers:
        await case.cache.put(original, CacheValue(data={"text": "data"}), reader)
    await case.cache.put(other, CacheValue(data={"text": "data"}), readers[0])
    with pytest.raises(ForbiddenError):
        await case.cache.invalidate(original, readers[0])
    await case.cache.invalidate(original, demo_admin())
    assert await case.cache.get(original, readers[0]) is None
    assert await case.cache.get(original, readers[1]) is None
    assert await case.cache.get(original, readers[2]) is not None
    assert await case.cache.get(other, readers[0]) is not None


@pytest.mark.parametrize("operation", ["get", "put"])
@pytest.mark.asyncio
async def test_reentrant_invalidation_fences_in_progress_lookup_or_write(
    case: Case, operation: str
) -> None:
    await populate(case)

    def invalidate() -> None:
        # Fixed callback models an invalidation inside a trusted policy boundary.
        task = case.cache.invalidate(demo_context(), demo_admin())
        with pytest.raises(StopIteration):
            task.send(None)

    case.hook.arm(invalidate, at=2)
    with pytest.raises(VerificationFailedError):
        if operation == "get":
            await case.cache.get(demo_context(), demo_principal())
        else:
            await case.cache.put(demo_context(), CacheValue(data={"text": "new"}), demo_principal())
    assert case.cache.entry_count == case.cache.total_bytes == 0


@pytest.mark.parametrize("operation", ["get", "put"])
@pytest.mark.asyncio
async def test_unknown_policy_failure_is_safe_and_never_falls_back_to_warm_entry(
    case: Case, operation: str
) -> None:
    await populate(case)

    def broken() -> None:
        raise RuntimeError("private source credentials")

    case.hook.arm(broken, at=2)
    with pytest.raises(ProviderUnavailableError) as error:
        if operation == "get":
            await case.cache.get(demo_context(), demo_principal())
        else:
            await case.cache.put(demo_context(), CacheValue(data={"text": "new"}), demo_principal())
    assert "private" not in str(error.value)
    hit = await case.cache.get(demo_context(), demo_principal())
    assert hit is not None and hit.value.data == {"text": "private-output"}


@pytest.mark.parametrize(
    "field,value",
    [
        ("tenant_id", "B"),
        ("principal_hash", "b" * 64),
        ("context_hash", "c" * 64),
        ("policy_version", "wrong"),
        ("operation", "write"),
    ],
)
@pytest.mark.asyncio
async def test_misrouted_authorization_is_denied_before_entry_access(
    case: Case, monkeypatch: pytest.MonkeyPatch, field: str, value: object
) -> None:
    await populate(case)
    spy = SpyEntries(case.cache._entries)
    case.cache._entries = spy

    def wrong(
        context: ExactCacheContext, principal: Principal, operation: CacheOperation
    ) -> CacheAuthorization:
        auth = case.policy.authorize(context, principal, operation)
        return CacheAuthorization.model_validate(auth.model_dump() | {field: value})

    monkeypatch.setattr(case.hook, "authorize", wrong)
    with pytest.raises(ForbiddenError):
        await case.cache.get(demo_context(), demo_principal())
    assert spy.reads == 0


@pytest.mark.asyncio
async def test_replaced_entry_during_publication_is_not_returned_as_current(case: Case) -> None:
    await populate(case)

    def replace_entry() -> None:
        pending = case.cache.put(
            demo_context(), CacheValue(data={"text": "updated"}), demo_principal()
        )
        with pytest.raises(StopIteration):
            pending.send(None)

    case.hook.arm(replace_entry, at=2)
    with pytest.raises(VerificationFailedError):
        await case.cache.get(demo_context(), demo_principal())
    hit = await case.cache.get(demo_context(), demo_principal())
    assert hit is not None and hit.value.data == {"text": "updated"}


@pytest.mark.asyncio
async def test_write_that_expires_before_commit_is_not_published(case: Case) -> None:
    case.hook.arm(lambda: case.clock.__setitem__(0, 310.0), at=2)
    await populate(case)
    assert case.cache.entry_count == case.cache.total_bytes == 0
    assert await case.cache.get(demo_context(), demo_principal()) is None


@pytest.mark.asyncio
async def test_unrepresentable_clock_ttl_interval_fails_without_cache_mutation(case: Case) -> None:
    case.clock[0] = 1e308
    with pytest.raises(ProviderUnavailableError):
        await populate(case)
    assert case.cache.entry_count == case.cache.total_bytes == 0


@pytest.mark.parametrize("forged", ["context", "value"])
@pytest.mark.asyncio
async def test_forged_side_effect_contract_is_revalidated_at_cache_boundary(
    case: Case, forged: str
) -> None:
    context, value = demo_context(), CacheValue(data={"artifact": "not-a-receipt"})
    if forged == "context":
        context = context.model_copy(update={"operation": "create_artifact"})
    else:
        value = value.model_copy(update={"kind": "artifact_receipt"})
    with pytest.raises(InvalidInputError):
        await case.cache.put(context, value, demo_principal())
    assert case.cache.entry_count == 0


def test_concurrent_local_writes_keep_storage_and_result_bindings_bounded(case: Case) -> None:
    cache = InMemoryExactCache(
        policy=case.policy, limits=CacheLimits(max_entries=8), clock=lambda: 10.0
    )

    def write(index: int) -> None:
        context = another(demo_context(), input_digest=cache_input_digest({"index": index}))
        asyncio.run(cache.put(context, CacheValue(data={"index": index}), demo_principal()))

    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(write, range(32)))
    assert cache.entry_count == 8
    assert cache.total_bytes == sum(x.reserved_bytes for x in cache._entries.values())

    async def read_remaining() -> None:
        found = 0
        for index in range(32):
            context = another(demo_context(), input_digest=cache_input_digest({"index": index}))
            hit = await cache.get(context, demo_principal())
            if hit is not None:
                found += 1
                assert hit.value.data == {"index": index}
        assert found == 8

    asyncio.run(read_remaining())


@pytest.mark.parametrize("operation", ["get", "put"])
@pytest.mark.asyncio
async def test_cancellation_during_last_clock_read_cannot_publish_or_write(
    case: Case, operation: str
) -> None:
    await populate(case)
    calls = [0]
    published: list[object] = []

    def clock() -> float:
        calls[0] += 1
        if calls[0] == 2:
            task = asyncio.current_task()
            assert task is not None
            task.cancel()
        return case.clock[0]

    case.cache._clock = clock

    async def work() -> None:
        if operation == "get":
            published.append(await case.cache.get(demo_context(), demo_principal()))
        else:
            await case.cache.put(
                demo_context(), CacheValue(data={"text": "replacement"}), demo_principal()
            )
            published.append("written")

    with pytest.raises(asyncio.CancelledError):
        await asyncio.create_task(work())
    assert published == []
    hit = await case.cache.get(demo_context(), demo_principal())
    assert hit is not None and hit.value.data == {"text": "private-output"}


@pytest.mark.parametrize("operation", ["get", "put"])
@pytest.mark.asyncio
async def test_invalidation_during_last_clock_read_fences_publication(
    case: Case, operation: str
) -> None:
    await populate(case)
    calls = [0]

    def clock() -> float:
        calls[0] += 1
        if calls[0] == 2:
            pending = case.cache.invalidate(demo_context(), demo_admin())
            with pytest.raises(StopIteration):
                pending.send(None)
        return case.clock[0]

    case.cache._clock = clock
    with pytest.raises(VerificationFailedError):
        if operation == "get":
            await case.cache.get(demo_context(), demo_principal())
        else:
            await case.cache.put(
                demo_context(), CacheValue(data={"text": "replacement"}), demo_principal()
            )
    assert case.cache.entry_count == case.cache.total_bytes == 0
