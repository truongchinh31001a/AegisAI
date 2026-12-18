"""Explicit tenant, role, scope and snapshot grants for the local read-only gateway."""

from hashlib import sha256
from threading import RLock

from aegis.core.contracts import Principal, Role
from aegis.core.errors import ForbiddenError, InvalidInputError
from aegis.core.json import canonical_json
from aegis.core.mcp import (
    MCPAuthorization,
    MCPGrant,
    MCPOperation,
    MCPToolBinding,
)


def principal_hash(principal: Principal) -> str:
    return sha256(canonical_json(principal.model_dump(mode="json")).encode("utf-8")).hexdigest()


class InMemoryReadOnlyPolicy:
    """No implicit admin bypass. Callers must supply a fresh authenticated principal.

    Revisions invalidate in-flight authorization even after revoke/regrant. Locks
    protect only synchronous policy operations, never network awaits.
    """

    def __init__(self, *, version: str, grants: tuple[MCPGrant, ...] = ()) -> None:
        if not version or any(character.isspace() for character in version):
            raise InvalidInputError()
        self._version = version
        self._lock = RLock()
        validated_grants = tuple(MCPGrant.model_validate(g) for g in grants)
        self._grants = {(g.tenant_id, g.tool_alias): g for g in validated_grants}
        if len(self._grants) != len(grants):
            raise InvalidInputError()
        self._revisions: dict[str, int] = {}

    def set_grant(self, grant: MCPGrant, principal: Principal) -> None:
        """Replace/revoke a same-tenant grant through an authenticated admin."""
        grant = MCPGrant.model_validate(grant)
        with self._lock:
            if (
                principal.policy_version != self._version
                or principal.tenant_id != grant.tenant_id
                or Role.ADMIN not in principal.roles
                or "mcp:manage_grants" not in principal.scopes
            ):
                raise ForbiddenError()
            self._grants[(grant.tenant_id, grant.tool_alias)] = grant
            self._revisions[grant.tenant_id] = self._revisions.get(grant.tenant_id, 0) + 1

    def authorize(
        self,
        binding: MCPToolBinding,
        principal: Principal,
        *,
        operation: MCPOperation,
        snapshot_id: str | None,
    ) -> MCPAuthorization:
        with self._lock:
            grant = self._grants.get((principal.tenant_id, binding.alias))
            allowed_roles = {Role.ADMIN, Role.ANALYST}
            if binding.category != "bnpl":
                allowed_roles.add(Role.VIEWER)
            if (
                principal.policy_version != self._version
                or f"mcp:{operation}" not in principal.scopes
                or (operation == "resolve" and "mcp:invoke" not in principal.scopes)
                or f"mcp:{binding.category}:read" not in principal.scopes
                or grant is None
                or not (set(principal.roles) & set(grant.roles) & allowed_roles)
                or not grant.snapshot_ids
                or (operation in {"invoke", "resolve"} and snapshot_id not in grant.snapshot_ids)
            ):
                raise ForbiddenError()
            return MCPAuthorization(
                principal_hash=principal_hash(principal),
                tool_alias=binding.alias,
                snapshot_id=snapshot_id,
                operation=operation,
                revision=self._revisions.get(principal.tenant_id, 0),
            )

    def check(
        self, authorization: MCPAuthorization, binding: MCPToolBinding, principal: Principal
    ) -> None:
        if (
            self.authorize(
                binding,
                principal,
                operation=authorization.operation,
                snapshot_id=authorization.snapshot_id,
            )
            != authorization
        ):
            raise ForbiddenError()
