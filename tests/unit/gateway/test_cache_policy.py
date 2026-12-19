"""GAT-01/02 and SEC-03/04 local policy checks; no production auth claims."""

from datetime import timedelta

import pytest

from aegis.core.cache import CacheGrant, ExactCacheContext
from aegis.core.contracts import Principal, Role
from aegis.core.errors import BudgetExceededError, ForbiddenError, InvalidInputError
from aegis.gateway.cache_policy import InMemoryCachePolicy
from apps.cache_smoke import demo_admin, demo_context, demo_grant, demo_principal


@pytest.mark.parametrize(
    "changes",
    [
        {"tenant_id": "B"},
        {"user_id": "unknown"},
        {"roles": (Role.VIEWER,)},
        {"scopes": ()},
        {"policy_version": "old"},
    ],
)
def test_no_tenant_user_role_scope_or_policy_bypass(changes: dict[str, object]) -> None:
    policy = InMemoryCachePolicy(version="synthetic-v1", grants=(demo_grant(),))
    reader = Principal.model_validate(demo_principal().model_dump() | changes)
    with pytest.raises(ForbiddenError):
        policy.authorize(demo_context(), reader, "read")


def test_empty_grants_and_admin_role_do_not_grant_read_access() -> None:
    policy = InMemoryCachePolicy(version="synthetic-v1")
    with pytest.raises(ForbiddenError):
        policy.authorize(demo_context(), demo_admin(), "read")
    restricted = CacheGrant.model_validate(demo_grant().model_dump() | {"roles": (Role.ANALYST,)})
    policy = InMemoryCachePolicy(version="synthetic-v1", grants=(restricted,))
    with pytest.raises(ForbiddenError):
        policy.authorize(demo_context(), demo_admin(), "read")


@pytest.mark.parametrize(
    "change",
    [
        {"snapshot_id": "unknown"},
        {"as_of": demo_grant().effective_from - timedelta(microseconds=1)},
        {"as_of": demo_grant().effective_until},
        {"dependencies": (demo_context().dependencies[0].model_copy(update={"version": "v2"}),)},
        {
            "dependencies": (
                demo_context().dependencies[0].model_copy(update={"checksum": "b" * 64}),
            )
        },
    ],
)
def test_snapshot_effective_date_and_source_pins_are_live_policy_inputs(
    change: dict[str, object],
) -> None:
    policy = InMemoryCachePolicy(version="synthetic-v1", grants=(demo_grant(),))
    context = ExactCacheContext.model_validate(demo_context().model_dump() | change)
    with pytest.raises(ForbiddenError):
        policy.authorize(context, demo_principal(), "read")
    start = ExactCacheContext.model_validate(
        demo_context().model_dump() | {"as_of": demo_grant().effective_from}
    )
    policy.authorize(start, demo_principal(), "read")


@pytest.mark.parametrize(
    "changes",
    [
        {"tenant_id": "B"},
        {"roles": (Role.ANALYST,)},
        {"scopes": ("cache:read",)},
        {"policy_version": "old"},
    ],
)
def test_only_current_same_tenant_grant_manager_can_change_policy(
    changes: dict[str, object],
) -> None:
    policy = InMemoryCachePolicy(version="synthetic-v1", grants=(demo_grant(),))
    original = policy.authorize(demo_context(), demo_principal(), "read")
    manager = Principal.model_validate(demo_admin().model_dump() | changes)
    with pytest.raises(ForbiddenError):
        policy.set_grant(
            CacheGrant.model_validate(demo_grant().model_dump() | {"roles": ()}), manager
        )
    policy.check(original, demo_context(), demo_principal())


def test_revoke_regrant_fences_old_token_but_foreign_tenant_update_does_not() -> None:
    policy = InMemoryCachePolicy(
        version="synthetic-v1", grants=(demo_grant(), demo_grant(tenant="B"))
    )
    context, reader = demo_context(), demo_principal()
    original = policy.authorize(context, reader, "read")
    policy.set_grant(demo_grant(tenant="B"), demo_admin(tenant="B"))
    policy.check(original, context, reader)
    policy.set_grant(
        CacheGrant.model_validate(demo_grant().model_dump() | {"roles": ()}), demo_admin()
    )
    policy.set_grant(demo_grant(), demo_admin())
    with pytest.raises(ForbiddenError):
        policy.check(original, context, reader)
    fresh = policy.authorize(context, reader, "read")
    assert fresh.revision > original.revision and fresh.policy_version == original.policy_version


def test_policy_configuration_is_bounded_and_does_not_silently_overwrite_grants() -> None:
    with pytest.raises(InvalidInputError):
        InMemoryCachePolicy(version="synthetic-v1", grants=(demo_grant(), demo_grant()))
    grants = tuple(
        CacheGrant.model_validate(demo_grant().model_dump() | {"snapshot_id": f"s{i}"})
        for i in range(256)
    )
    policy = InMemoryCachePolicy(version="synthetic-v1", grants=grants)
    with pytest.raises(BudgetExceededError):
        policy.set_grant(demo_grant(), demo_admin())
    policy.set_grant(grants[0], demo_admin())


def test_read_scope_does_not_grant_population_or_invalidation() -> None:
    policy = InMemoryCachePolicy(version="synthetic-v1", grants=(demo_grant(),))
    reader = Principal.model_validate(demo_principal().model_dump() | {"scopes": ("cache:read",)})
    policy.authorize(demo_context(), reader, "read")
    for op in ("write", "invalidate"):
        with pytest.raises(ForbiddenError):
            policy.authorize(demo_context(), reader, op)
