"""Synthetic task policy and independent P6-01 completion verifier, no execution."""

from pydantic import JsonValue

from aegis.core.contracts import Principal, Role, validate_contract
from aegis.core.errors import ForbiddenError, VerificationFailedError
from aegis.core.json import canonical_json
from aegis.core.task_lifecycle import (
    LifecycleOperation,
    LifecycleVerification,
    TaskKey,
    TaskManifest,
    lifecycle_digest,
    lifecycle_principal_hash,
)
from aegis.core.verification import SummaryReferenceSource, SummaryVerificationReference
from aegis.evaluation.verification import DeterministicSummaryVerifier


class SyntheticTaskLifecyclePolicy:
    def __init__(self, key: TaskKey, *, policy_version: str) -> None:
        self._key = validate_contract(TaskKey, key)
        self._version = policy_version
        self._revoked = False

    def revoke(self) -> None:
        """Internal fake fault-control, not a public policy-management endpoint."""
        self._revoked = True

    def authorize(self, operation: LifecycleOperation, key: TaskKey, principal: Principal) -> None:
        principal = validate_contract(Principal, principal)
        key = validate_contract(TaskKey, key)
        if (
            self._revoked
            or key != self._key
            or (principal.tenant_id, principal.user_id) != (key.tenant_id, key.user_id)
            or principal.policy_version != self._version
            or Role.ANALYST not in principal.roles
            or f"task:{operation}" not in principal.scopes
            or operation != "submit"
            and "task:read" not in principal.scopes
        ):
            raise ForbiddenError()


class SummaryTaskCompletionVerifier:
    VERSION = "summary-task-lifecycle-v1"

    def __init__(
        self,
        manifest: TaskManifest,
        reference: SummaryVerificationReference,
        source: SummaryReferenceSource,
    ) -> None:
        self._manifest = validate_contract(TaskManifest, manifest).model_copy(deep=True)
        self._reference = validate_contract(SummaryVerificationReference, reference)
        self._source = source
        self._verifier = DeterministicSummaryVerifier(source)
        if (
            manifest.verifier_version != self.VERSION
            or manifest.task.task_id != reference.scope.task_id
            or manifest.task.tenant_id != reference.scope.provenance.tenant_id
            or manifest.task.snapshot_id != reference.scope.query.snapshot_id
            or manifest.snapshot_checksum != reference.scope.provenance.data_checksum
        ):
            raise VerificationFailedError()

    async def verify(
        self,
        manifest: TaskManifest,
        candidate: dict[str, JsonValue],
        principal: Principal,
    ) -> LifecycleVerification:
        manifest = validate_contract(TaskManifest, manifest)
        if manifest != self._manifest:
            raise VerificationFailedError()
        report = await self._verifier.verify(
            self._reference.scope, canonical_json(candidate), principal
        )
        proof = LifecycleVerification(
            manifest_hash=lifecycle_digest(manifest),
            principal_hash=lifecycle_principal_hash(principal),
            candidate_hash=lifecycle_digest(candidate),
            verifier_version=self.VERSION,
            reference_hash=report.reference_hash,
            revision=report.revision,
            verdict=report.status,
        )
        self.check(proof, manifest, principal)
        return proof

    def check(
        self, proof: LifecycleVerification, manifest: TaskManifest, principal: Principal
    ) -> None:
        proof = validate_contract(LifecycleVerification, proof)
        if (
            manifest != self._manifest
            or proof.manifest_hash != lifecycle_digest(manifest)
            or proof.verifier_version != self.VERSION
            or proof.reference_hash != lifecycle_digest(self._reference)
            or proof.revision != self._reference.revision
            or proof.principal_hash != lifecycle_principal_hash(principal)
        ):
            raise VerificationFailedError()
        self._source.check(self._reference, principal)
