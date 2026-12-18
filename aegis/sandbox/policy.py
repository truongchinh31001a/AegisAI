"""Explicit, application-owned grants for offline sandbox orchestration only."""

from collections.abc import Sequence
from typing import Annotated

from pydantic import Field

from aegis.core.contracts import Contract, Identifier, Principal, Role, validate_contract
from aegis.core.errors import ForbiddenError
from aegis.core.sandbox import ExecutionSpec, SandboxAuthorization


class FakeSandboxGrant(Contract):
    tenant_id: Identifier
    user_id: Identifier
    task_id: Identifier
    snapshot_id: Identifier


class FakeSandboxPolicyConfig(Contract):
    policy_version: Identifier
    grants: Annotated[tuple[FakeSandboxGrant, ...], Field(max_length=256)] = ()


class FakeSandboxPolicy:
    """Deny by default; Admin never bypasses tenant/task/snapshot grants.

    replace_grants is a trusted local configuration hook, not a management API.
    Identity refresh/authentication and the production policy engine remain external.
    A revision fence rejects even revoke-then-regrant during an in-flight run.
    """

    def __init__(self, *, policy_version: str, grants: Sequence[FakeSandboxGrant] = ()) -> None:
        self._revision = 0
        self._config = validate_contract(
            FakeSandboxPolicyConfig,
            {"policy_version": policy_version, "grants": tuple(grants)},
        )

    def replace_grants(
        self, *, policy_version: str, grants: Sequence[FakeSandboxGrant] = ()
    ) -> None:
        config = validate_contract(
            FakeSandboxPolicyConfig,
            {"policy_version": policy_version, "grants": tuple(grants)},
        )
        self._config = config
        self._revision += 1

    def authorize(self, spec: ExecutionSpec, principal: Principal) -> SandboxAuthorization:
        spec = validate_contract(ExecutionSpec, spec)
        principal = validate_contract(Principal, principal)
        grant = FakeSandboxGrant(
            tenant_id=spec.tenant_id,
            user_id=spec.user_id,
            task_id=spec.task_id,
            snapshot_id=spec.snapshot_id,
        )
        if (
            spec.tenant_id != principal.tenant_id
            or spec.user_id != principal.user_id
            or spec.policy_version != principal.policy_version
            or principal.policy_version != self._config.policy_version
            or "sandbox:run" not in principal.scopes
            or not {Role.ANALYST, Role.ADMIN}.intersection(principal.roles)
            or grant not in self._config.grants
        ):
            raise ForbiddenError()
        return SandboxAuthorization(revision=self._revision)
