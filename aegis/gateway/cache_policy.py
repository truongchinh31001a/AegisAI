"""Bounded synthetic exact-cache policy; no production authenticator or source adapter."""

from threading import RLock

from aegis.core.cache import (
    CacheAuthorization,
    CacheGrant,
    CacheOperation,
    ExactCacheContext,
    cache_context_hash,
    cache_principal_hash,
)
from aegis.core.contracts import Principal, Role, validate_contract
from aegis.core.errors import BudgetExceededError, ForbiddenError, InvalidInputError


class InMemoryCachePolicy:
    """Both role and user grants are required; Admin has no read bypass.

    Application supplies authenticated principals. Tenant revisions fence old keys,
    including revoke/regrant with the same version string. Source pins/intervals
    are synthetic configured authority, not a verifier against real RAG/BNPL.
    """

    def __init__(self, *, version: str, grants: tuple[CacheGrant, ...] = ()) -> None:
        if (
            not isinstance(version, str)
            or not version
            or len(version) > 128
            or any(c.isspace() for c in version)
        ):
            raise InvalidInputError()
        self._version = version
        self._lock = RLock()
        validated = tuple(validate_contract(CacheGrant, g) for g in grants)
        self._grants = {self._key(g): g for g in validated}
        if len(self._grants) != len(grants) or len(grants) > 256:
            raise InvalidInputError()
        self._revisions: dict[str, int] = {}

    @staticmethod
    def _key(grant: CacheGrant) -> tuple[str, str, str, str]:
        return grant.tenant_id, grant.namespace, grant.task_type, grant.snapshot_id

    def set_grant(self, grant: CacheGrant, principal: Principal) -> None:
        grant = validate_contract(CacheGrant, grant)
        principal = validate_contract(Principal, principal)
        with self._lock:
            if (
                principal.tenant_id != grant.tenant_id
                or principal.policy_version != self._version
                or Role.ADMIN not in principal.roles
                or "cache:manage_grants" not in principal.scopes
            ):
                raise ForbiddenError()
            key = self._key(grant)
            if key not in self._grants and len(self._grants) >= 256:
                raise BudgetExceededError()
            self._grants[key] = grant
            self._revisions[grant.tenant_id] = self._revisions.get(grant.tenant_id, 0) + 1

    def authorize(
        self, context: ExactCacheContext, principal: Principal, operation: CacheOperation
    ) -> CacheAuthorization:
        context = validate_contract(ExactCacheContext, context)
        principal = validate_contract(Principal, principal)
        if operation not in {"read", "write", "invalidate"}:
            raise InvalidInputError()
        with self._lock:
            grant = self._grants.get(
                (principal.tenant_id, context.namespace, context.task_type, context.snapshot_id)
            )
            if (
                principal.policy_version != self._version
                or "cache:read" not in principal.scopes
                or f"cache:{operation}" not in principal.scopes
                or grant is None
                or principal.user_id not in grant.user_ids
                or not (set(principal.roles) & set(grant.roles))
                or context.as_of < grant.effective_from
                or (grant.effective_until is not None and context.as_of >= grant.effective_until)
                or not all(d in grant.dependencies for d in context.dependencies)
                or (operation == "invalidate" and Role.ADMIN not in principal.roles)
            ):
                raise ForbiddenError()
            return CacheAuthorization(
                tenant_id=principal.tenant_id,
                principal_hash=cache_principal_hash(principal),
                context_hash=cache_context_hash(context),
                policy_version=self._version,
                revision=self._revisions.get(principal.tenant_id, 0),
                operation=operation,
            )

    def check(
        self, authorization: CacheAuthorization, context: ExactCacheContext, principal: Principal
    ) -> None:
        authorization = validate_contract(CacheAuthorization, authorization)
        if self.authorize(context, principal, authorization.operation) != authorization:
            raise ForbiddenError()
