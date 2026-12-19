"""GAT-01/03/04 exact read-cache provenance and disabled action/semantic contracts."""

from datetime import timedelta, timezone
from hashlib import sha256

import pytest
from pydantic import ValidationError

from aegis.core.cache import (
    CacheAuthorization,
    CacheDependency,
    CacheGrant,
    CacheLimits,
    CacheValue,
    ExactCacheContext,
    ExactCacheEntry,
    ExactCacheKey,
    cache_context_hash,
    cache_key_hash,
    cache_principal_hash,
)
from aegis.core.contracts import Principal
from aegis.core.errors import BudgetExceededError, InvalidInputError
from aegis.core.json import canonical_json
from aegis.gateway.exact_cache import cache_input_digest
from apps.cache_smoke import demo_context, demo_grant, demo_principal


@pytest.mark.parametrize(
    "update",
    [
        {"operation": "create_artifact"},
        {"operation": "RUN_CODE"},
        {"semantic": True},
        {"as_of": demo_context().as_of.replace(tzinfo=None)},
        {"input_digest": "plain input"},
        {"snapshot_id": ""},
        {"model_revision": ""},
        {"configuration_hash": "unknown"},
        {"dependencies": ()},
        {"namespace": "contains whitespace"},
    ],
)
def test_context_refuses_writes_fuzzy_modes_and_missing_provenance(
    update: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        ExactCacheContext.model_validate(demo_context().model_dump() | update)


def test_duplicate_or_ambiguous_dependency_identity_is_rejected() -> None:
    c = demo_context()
    alternate = c.dependencies[0].model_copy(update={"version": "v2"})
    with pytest.raises(ValidationError):
        ExactCacheContext.model_validate(
            c.model_dump() | {"dependencies": (*c.dependencies, alternate)}
        )
    with pytest.raises(ValidationError):
        CacheGrant.model_validate(
            demo_grant().model_dump() | {"dependencies": (*c.dependencies, alternate)}
        )


def test_source_order_timezone_and_permission_set_order_are_canonical() -> None:
    c = demo_context()
    extra = CacheDependency(resource_id="another", version="v1", checksum="b" * 64)
    a = ExactCacheContext.model_validate(
        c.model_dump() | {"dependencies": (extra, *c.dependencies)}
    )
    b = ExactCacheContext.model_validate(
        a.model_dump()
        | {
            "dependencies": tuple(reversed(a.dependencies)),
            "as_of": a.as_of.astimezone(timezone(timedelta(hours=7))),
        }
    )
    assert a == b and cache_context_hash(a) == cache_context_hash(b)
    principal = demo_principal()
    reordered = Principal.model_validate(
        principal.model_dump()
        | {
            "roles": (*principal.roles, *principal.roles),
            "scopes": tuple(reversed(principal.scopes)) + principal.scopes,
        }
    )
    assert cache_principal_hash(principal) == cache_principal_hash(reordered)


@pytest.mark.parametrize(
    "field,value",
    [
        ("namespace", "other"),
        ("task_type", "other"),
        ("input_digest", "a" * 64),
        ("snapshot_id", "snapshot-v2"),
        ("as_of", demo_context().as_of + timedelta(days=1)),
        ("prompt_hash", "b" * 64),
        ("model_provider", "ollama"),
        ("model_name", "other-model"),
        ("model_revision", "v2"),
        ("retrieval_version", "v2"),
        ("configuration_hash", "c" * 64),
        ("output_schema_hash", "d" * 64),
        (
            "dependencies",
            (CacheDependency(resource_id="different", version="v2", checksum="e" * 64),),
        ),
    ],
)
def test_every_result_affecting_context_pin_separates_exact_keys(field: str, value: object) -> None:
    context = demo_context()
    key = ExactCacheKey(
        tenant_id="A",
        principal_hash=cache_principal_hash(demo_principal()),
        policy_version="synthetic-v1",
        policy_revision=0,
        context=context,
    )
    other = ExactCacheKey.model_validate(
        key.model_dump() | {"context": context.model_dump() | {field: value}}
    )
    assert cache_key_hash(key) != cache_key_hash(other)


@pytest.mark.parametrize(
    "field,value",
    [
        ("tenant_id", "B"),
        ("principal_hash", "b" * 64),
        ("policy_version", "v2"),
        ("policy_revision", 1),
    ],
)
def test_authorization_identity_and_revision_are_part_of_exact_key(
    field: str, value: object
) -> None:
    key = ExactCacheKey(
        tenant_id="A",
        principal_hash=cache_principal_hash(demo_principal()),
        policy_version="synthetic-v1",
        policy_revision=0,
        context=demo_context(),
    )
    other = ExactCacheKey.model_validate(key.model_dump() | {field: value})
    assert cache_key_hash(key) != cache_key_hash(other)


@pytest.mark.parametrize(
    "update",
    [
        {"kind": "artifact_receipt"},
        {"kind": "approval"},
        {"kind": "tool_call"},
        {"data": {"number": float("nan")}},
    ],
)
def test_value_does_not_offer_side_effect_or_nonfinite_payload_contract(
    update: dict[str, object],
) -> None:
    with pytest.raises((ValidationError, ValueError)):
        value = CacheValue.model_validate({"data": {"text": "private-output"}} | update)
        canonical_json(value.model_dump(mode="json"))


@pytest.mark.parametrize(
    "update",
    [
        {"max_entries": True},
        {"max_total_bytes": -1},
        {"max_entry_bytes": 0},
        {"max_entries": 4097},
        {"max_ttl_seconds": float("inf")},
        {"default_ttl_seconds": 3601.0},
        {"max_ttl_seconds": 0.0},
    ],
)
def test_capacity_and_ttl_configuration_is_bounded(update: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        CacheLimits.model_validate(CacheLimits().model_dump() | update)


def test_entry_integrity_ttl_and_repr_do_not_expose_payload() -> None:
    value = CacheValue(data={"text": "private-output"})
    raw = canonical_json(value.model_dump(mode="json")).encode()
    key = ExactCacheKey(
        tenant_id="A",
        principal_hash=cache_principal_hash(demo_principal()),
        policy_version="synthetic-v1",
        policy_revision=0,
        context=demo_context(),
    )
    entry = ExactCacheEntry(
        key=key,
        value=value,
        checksum=sha256(raw).hexdigest(),
        value_bytes=len(raw),
        created_at=1.0,
        expires_at=2.0,
    )
    assert "private-output" not in repr(entry) and "private-output" not in repr(value)
    for update in [{"checksum": "0" * 64}, {"value_bytes": len(raw) + 1}, {"expires_at": 1.0}]:
        with pytest.raises(ValidationError):
            ExactCacheEntry.model_validate(entry.model_dump() | update)


def test_json_digest_preserves_hard_negatives_and_utf8_byte_budget() -> None:
    assert cache_input_digest({"a": 1, "b": 2}) == cache_input_digest({"b": 2, "a": 1})
    inputs = [
        {"date": "2026-06-01", "currency": "VND"},
        {"date": "2026-06-02", "currency": "VND"},
        {"date": "2026-06-01", "currency": "USD"},
        {"date": "2026-06-01", "currency": "vnd"},
        {"question": "same words"},
        {"question": "same  words"},
    ]
    assert len({cache_input_digest(x) for x in inputs}) == len(inputs)
    with pytest.raises(BudgetExceededError):
        cache_input_digest({"query": "\u20ac" * 50000})
    with pytest.raises(InvalidInputError):
        cache_input_digest({"number": float("inf")})


def test_auth_token_cannot_omit_operation_or_use_boolean_revision() -> None:
    payload = {
        "tenant_id": "A",
        "principal_hash": "a" * 64,
        "context_hash": "b" * 64,
        "policy_version": "v1",
        "revision": True,
        "operation": "read",
    }
    with pytest.raises(ValidationError):
        CacheAuthorization.model_validate(payload)
    with pytest.raises(ValidationError):
        CacheAuthorization.model_validate(payload | {"revision": 0, "operation": "dispatch"})
