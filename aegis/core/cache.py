"""Internal exact read-cache contracts; keys and cached values confer no authority."""

from datetime import UTC
from hashlib import sha256
from typing import Annotated, Literal, Protocol, Self

from pydantic import AwareDatetime, Field, JsonValue, StringConstraints, model_validator

from aegis.core.contracts import SHA256, Contract, Principal, Role
from aegis.core.json import canonical_json

type CacheID = Annotated[
    str, StringConstraints(strict=True, min_length=1, max_length=128, pattern=r"^\S+$")
]
type CacheOperation = Literal["read", "write", "invalidate"]


class CacheDependency(Contract):
    resource_id: CacheID
    version: CacheID
    checksum: SHA256


class ExactCacheContext(Contract):
    """Resolved by trusted composition; the input digest includes all actual inputs."""

    schema_version: Literal["exact-read-context-v1"] = "exact-read-context-v1"
    operation: Literal["read_only"] = "read_only"
    namespace: CacheID
    task_type: CacheID
    input_digest: SHA256
    snapshot_id: CacheID
    as_of: Annotated[AwareDatetime, Field(strict=True)]
    prompt_hash: SHA256
    model_provider: CacheID
    model_name: CacheID
    model_revision: CacheID
    retrieval_version: CacheID
    configuration_hash: SHA256
    output_schema_hash: SHA256
    dependencies: Annotated[tuple[CacheDependency, ...], Field(min_length=1, max_length=64)]

    @model_validator(mode="after")
    def canonical_context(self) -> Self:
        if len({d.resource_id for d in self.dependencies}) != len(self.dependencies):
            raise ValueError("Source identity must be unique within a pinned snapshot")
        try:
            object.__setattr__(self, "as_of", self.as_of.astimezone(UTC))
        except OverflowError:
            raise ValueError("Read point cannot be represented in UTC") from None
        object.__setattr__(
            self, "dependencies", tuple(sorted(self.dependencies, key=lambda d: d.resource_id))
        )
        return self


def cache_context_hash(context: ExactCacheContext) -> str:
    return sha256(canonical_json(context.model_dump(mode="json")).encode()).hexdigest()


def cache_principal_hash(principal: Principal) -> str:
    data = principal.model_dump(mode="json")
    data["roles"] = sorted(set(principal.roles))
    data["scopes"] = sorted(set(principal.scopes))
    return sha256(canonical_json(data).encode()).hexdigest()


class CacheAuthorization(Contract):
    tenant_id: CacheID
    principal_hash: SHA256
    context_hash: SHA256
    policy_version: CacheID
    revision: Annotated[int, Field(strict=True, ge=0)]
    operation: CacheOperation


class ExactCacheKey(Contract):
    schema_version: Literal["exact-read-key-v1"] = "exact-read-key-v1"
    tenant_id: CacheID
    principal_hash: SHA256
    policy_version: CacheID
    policy_revision: Annotated[int, Field(strict=True, ge=0)]
    context: ExactCacheContext = Field(repr=False)


def cache_key_hash(key: ExactCacheKey) -> str:
    return sha256(canonical_json(key.model_dump(mode="json")).encode()).hexdigest()


class CacheValue(Contract):
    """Detached result data only; never a dispatch/approval/idempotency receipt."""

    kind: Literal["read_only_result"] = "read_only_result"
    data: dict[str, JsonValue] = Field(repr=False)


class ExactCacheEntry(Contract):
    schema_version: Literal["exact-read-entry-v1"] = "exact-read-entry-v1"
    key: ExactCacheKey = Field(repr=False)
    value: CacheValue = Field(repr=False)
    checksum: SHA256
    value_bytes: Annotated[int, Field(strict=True, ge=1, le=1_048_576)]
    created_at: Annotated[float, Field(strict=True, ge=0)]
    expires_at: Annotated[float, Field(strict=True, gt=0)]

    @model_validator(mode="after")
    def exact_value(self) -> Self:
        raw = canonical_json(self.value.model_dump(mode="json")).encode()
        if self.expires_at <= self.created_at:
            raise ValueError("Expiry must be later than creation on this cache clock")
        if self.value_bytes != len(raw) or self.checksum != sha256(raw).hexdigest():
            raise ValueError("Stored result differs from its declared size/checksum")
        return self


class CacheLimits(Contract):
    max_entries: Annotated[int, Field(strict=True, ge=0, le=4096)] = 256
    max_entry_bytes: Annotated[int, Field(strict=True, ge=1, le=2_097_152)] = 131072
    max_total_bytes: Annotated[int, Field(strict=True, ge=0, le=67_108_864)] = 8_388_608
    default_ttl_seconds: Annotated[float, Field(strict=True, gt=0, le=86400)] = 300.0
    max_ttl_seconds: Annotated[float, Field(strict=True, gt=0, le=86400)] = 3600.0

    @model_validator(mode="after")
    def ttl_bounds(self) -> Self:
        if self.default_ttl_seconds > self.max_ttl_seconds:
            raise ValueError("Default TTL exceeds maximum TTL")
        return self


class CacheGrant(Contract):
    """Synthetic local policy fixture; source authorization must come from live ports."""

    tenant_id: CacheID
    namespace: CacheID
    task_type: CacheID
    snapshot_id: CacheID
    roles: Annotated[tuple[Role, ...], Field(max_length=3)] = ()
    user_ids: Annotated[tuple[CacheID, ...], Field(max_length=64)] = Field(default=(), repr=False)
    dependencies: Annotated[tuple[CacheDependency, ...], Field(min_length=1, max_length=64)]
    effective_from: Annotated[AwareDatetime, Field(strict=True)]
    effective_until: Annotated[AwareDatetime, Field(strict=True)] | None = None

    @model_validator(mode="after")
    def canonical_grant(self) -> Self:
        if self.effective_until is not None and self.effective_until <= self.effective_from:
            raise ValueError("Source interval must have positive duration")
        if len({d.resource_id for d in self.dependencies}) != len(self.dependencies):
            raise ValueError("Duplicate source identities are not accepted")
        try:
            object.__setattr__(self, "effective_from", self.effective_from.astimezone(UTC))
            if self.effective_until is not None:
                object.__setattr__(self, "effective_until", self.effective_until.astimezone(UTC))
        except OverflowError:
            raise ValueError("Effective interval cannot be represented in UTC") from None
        object.__setattr__(self, "roles", tuple(sorted(set(self.roles))))
        object.__setattr__(self, "user_ids", tuple(sorted(set(self.user_ids))))
        object.__setattr__(
            self, "dependencies", tuple(sorted(self.dependencies, key=lambda d: d.resource_id))
        )
        return self


class CachePolicy(Protocol):
    """Current source ACL/pins/time and service identity; not a cached permission."""

    def authorize(
        self, context: ExactCacheContext, principal: Principal, operation: CacheOperation
    ) -> CacheAuthorization: ...

    def check(
        self, authorization: CacheAuthorization, context: ExactCacheContext, principal: Principal
    ) -> None: ...


class ExactCache(Protocol):
    async def get(
        self, context: ExactCacheContext, principal: Principal
    ) -> ExactCacheEntry | None: ...

    async def put(
        self,
        context: ExactCacheContext,
        value: CacheValue,
        principal: Principal,
        *,
        ttl_seconds: float | None = None,
    ) -> None: ...

    async def invalidate(self, context: ExactCacheContext, principal: Principal) -> None: ...
