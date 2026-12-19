"""Explicit exact-cache composition with synthetic grants and a fake LLM only."""

import asyncio
from datetime import UTC, datetime
from hashlib import sha256

from aegis.core.cache import CacheDependency, CacheGrant, CacheValue, ExactCacheContext
from aegis.core.contracts import Principal, Role
from aegis.core.errors import ForbiddenError
from aegis.core.json import canonical_json
from aegis.core.llm import ModelMessage, ModelRequest
from aegis.gateway import InMemoryCachePolicy, InMemoryExactCache, cache_input_digest
from aegis.llm.fake import FakeCompletion, FakeLLMProvider


def demo_principal(*, tenant: str = "A", user: str = "analyst") -> Principal:
    return Principal(
        user_id=user,
        tenant_id=tenant,
        roles=(Role.ANALYST,),
        scopes=("cache:read", "cache:write"),
        policy_version="synthetic-v1",
    )


def demo_admin(*, tenant: str = "A") -> Principal:
    return Principal(
        user_id="admin",
        tenant_id=tenant,
        roles=(Role.ADMIN,),
        scopes=("cache:read", "cache:write", "cache:invalidate", "cache:manage_grants"),
        policy_version="synthetic-v1",
    )


def demo_input() -> dict[str, str]:
    return {
        "question": "review window",
        "currency": "VND",
        "source_text": "Synthetic review window: fourteen days.",
    }


def demo_context() -> ExactCacheContext:
    return ExactCacheContext(
        namespace="synthetic-policy",
        task_type="read_summary",
        input_digest=cache_input_digest(demo_input()),
        snapshot_id="snapshot-v1",
        as_of=datetime(2026, 6, 1, tzinfo=UTC),
        prompt_hash=sha256(b"Summarize the synthetic policy.").hexdigest(),
        model_provider="fake",
        model_name="synthetic-model",
        model_revision="v1",
        retrieval_version="synthetic-retrieval-v1",
        configuration_hash=cache_input_digest({"max_output_tokens": 256}),
        output_schema_hash=cache_input_digest({"type": "object", "required": ["text"]}),
        dependencies=(
            CacheDependency(
                resource_id="synthetic-policy:chunk-1",
                version="v1",
                checksum=sha256(b"Synthetic review window: fourteen days.").hexdigest(),
            ),
        ),
    )


def demo_grant(*, tenant: str = "A") -> CacheGrant:
    return CacheGrant(
        tenant_id=tenant,
        namespace="synthetic-policy",
        task_type="read_summary",
        snapshot_id="snapshot-v1",
        roles=(Role.ANALYST, Role.ADMIN),
        user_ids=("analyst", "second-analyst", "admin"),
        dependencies=demo_context().dependencies,
        effective_from=datetime(2026, 1, 1, tzinfo=UTC),
        effective_until=datetime(2027, 1, 1, tzinfo=UTC),
    )


async def run_smoke() -> dict[str, object]:
    context, reader, admin = demo_context(), demo_principal(), demo_admin()
    policy = InMemoryCachePolicy(
        version="synthetic-v1", grants=(demo_grant(), demo_grant(tenant="B"))
    )
    now = [0.0]
    cache = InMemoryExactCache(policy=policy, clock=lambda: now[0])
    provider = FakeLLMProvider([FakeCompletion(text="Synthetic review window: fourteen days.")])
    cold = await cache.get(context, reader)
    if cold is None:
        response = await provider.generate(
            ModelRequest(
                model=context.model_name,
                messages=(
                    ModelMessage(role="developer", content="Summarize the synthetic policy."),
                    ModelMessage(role="user", content=canonical_json(demo_input())),
                ),
            )
        )
        await cache.put(context, CacheValue(data={"text": response.messages[0].content}), reader)
    warm = await cache.get(context, reader)
    foreign = await cache.get(context, demo_principal(tenant="B"))
    viewer_denied = False
    viewer = Principal.model_validate(reader.model_dump() | {"roles": (Role.VIEWER,)})
    try:
        await cache.get(context, viewer)
    except ForbiddenError:
        viewer_denied = True
    policy.set_grant(CacheGrant.model_validate(demo_grant().model_dump() | {"roles": ()}), admin)
    revoke_denied = False
    try:
        await cache.get(context, reader)
    except ForbiddenError:
        revoke_denied = True
    policy.set_grant(demo_grant(), admin)
    regrant = await cache.get(context, reader)
    await cache.put(context, CacheValue(data={"text": "Synthetic result"}), reader)
    await cache.invalidate(context, admin)
    invalidated = await cache.get(context, reader)
    await cache.put(context, CacheValue(data={"text": "Synthetic result"}), reader, ttl_seconds=1.0)
    now[0] = 1.0
    expired = await cache.get(context, reader)
    return {
        "mode": "offline-exact-read-cache",
        "cold": "MISS" if cold is None else "HIT",
        "warm": "HIT" if warm is not None else "MISS",
        "fake_provider_calls": len(provider.requests),
        "cross_tenant": "MISS" if foreign is None else "HIT",
        "viewer_denied": viewer_denied,
        "revoked_denied": revoke_denied,
        "regrant_miss": regrant is None,
        "invalidation_miss": invalidated is None,
        "ttl_boundary_miss": expired is None,
        "backend": "in-memory",
        "semantic_cache": "DISABLED",
        "redis": "NOT_IMPLEMENTED",
        "router": "NOT_IMPLEMENTED",
        "live_provider": "PENDING",
        "live_bnpl": "PENDING",
        "real_runtime_isolation": "PENDING",
    }


def main() -> None:
    print(canonical_json(asyncio.run(run_smoke())))


if __name__ == "__main__":
    main()
