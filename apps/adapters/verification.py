"""Synthetic reference authority for offline checks, never a production auth service."""

from aegis.core.contracts import Principal, Role, validate_contract
from aegis.core.errors import ForbiddenError, VerificationFailedError
from aegis.core.verification import (
    SummaryVerificationReference,
    SummaryVerificationScope,
    verification_principal_hash,
)


class InMemorySummaryReferenceSource:
    def __init__(self, reference: SummaryVerificationReference, principal: Principal) -> None:
        self._reference = validate_contract(SummaryVerificationReference, reference)
        self._principal = validate_contract(Principal, principal)
        self._revoked = False
        self._revision = reference.revision
        if reference.principal_hash != verification_principal_hash(self._principal):
            raise VerificationFailedError()

    def revoke(self) -> None:
        """Fake test control; not an externally callable grant-management endpoint."""
        self._revoked = True
        self._revision += 1

    def _authorize(self, scope: SummaryVerificationScope, principal: Principal) -> None:
        principal = validate_contract(Principal, principal)
        scope = validate_contract(SummaryVerificationScope, scope)
        if (
            self._revoked
            or principal.tenant_id != scope.provenance.tenant_id
            or verification_principal_hash(principal)
            != verification_principal_hash(self._principal)
            or not {Role.ANALYST, Role.ADMIN}.intersection(principal.roles)
            or "verification:read" not in principal.scopes
            or scope != self._reference.scope
        ):
            raise ForbiddenError()

    async def resolve(
        self, scope: SummaryVerificationScope, principal: Principal
    ) -> SummaryVerificationReference:
        self._authorize(scope, principal)
        return validate_contract(SummaryVerificationReference, self._reference)

    def check(self, reference: SummaryVerificationReference, principal: Principal) -> None:
        reference = validate_contract(SummaryVerificationReference, reference)
        self._authorize(reference.scope, principal)
        if reference.revision != self._revision or reference != self._reference:
            raise ForbiddenError()
