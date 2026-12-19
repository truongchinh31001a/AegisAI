"""Authenticated design reference: commit inert intents, never dispatch effects."""

from collections.abc import Callable
from datetime import datetime
from hashlib import sha256
from hmac import compare_digest
from typing import Literal

from pydantic import SecretStr

from aegis.core.contracts import validate_contract
from aegis.core.errors import (
    AegisError,
    ForbiddenError,
    InvalidInputError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.sandbox_bridge import (
    BridgeAuthenticator,
    BridgeIdentity,
    BridgeIntent,
    BridgeIntentReview,
    BridgeLookup,
    BridgePolicy,
    BridgeReceipt,
    BridgeScope,
    JournalSession,
    OwnershipJournal,
    OwnershipObservation,
    OwnershipObserver,
    OwnershipRecord,
    OwnershipState,
    bridge_receipt,
    identity_is_current,
)
from aegis.core.sandbox_launcher import SandboxLaunchPlan
from aegis.core.sandbox_runtime import RuntimeLease


class AuthenticatedBridgeDesign:
    """Sync metadata-only reference; no HTTP listener, backend or execution switch.

    A claim is application bootstrap authority, not a caller request. New sessions
    fence previous writers and quarantine unresolved records. Ports are mandatory;
    authentication is never inferred from a plan, lease, user header or role.
    """

    def __init__(
        self,
        *,
        journal: OwnershipJournal,
        authenticator: BridgeAuthenticator,
        policy: BridgePolicy,
        observer: OwnershipObserver,
        clock: Callable[[], datetime],
    ) -> None:
        self._journal = journal
        self._authenticator = authenticator
        self._policy = policy
        self._observer = observer
        self._clock = clock
        self.session = validate_contract(JournalSession, journal.claim())

    def _identity(self, credential: SecretStr, scope: BridgeScope) -> BridgeIdentity:
        if not isinstance(credential, SecretStr):
            raise ForbiddenError()
        try:
            identity = validate_contract(
                BridgeIdentity, self._authenticator.authenticate(credential)
            )
        except InvalidInputError:
            raise ForbiddenError() from None
        except AegisError:
            raise
        except Exception:
            raise ProviderUnavailableError() from None
        now = self._clock()
        if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
            raise InvalidInputError()
        if scope not in identity.scopes or not identity_is_current(identity, now):
            raise ForbiddenError()
        return identity

    def _fresh(self, credential: SecretStr, identity: BridgeIdentity, scope: BridgeScope) -> None:
        if self._identity(credential, scope) != identity:
            raise ForbiddenError()

    def _owned(
        self, credential: SecretStr, lease: RuntimeLease, scope: BridgeScope
    ) -> tuple[BridgeIdentity, OwnershipRecord]:
        identity = self._identity(credential, scope)
        lease = validate_contract(RuntimeLease, lease)
        record = validate_contract(
            OwnershipRecord,
            self._journal.load(
                self.session, identity.tenant_id, identity.service_id, lease.lease_id
            ),
        )
        digest = sha256(lease.ownership_token.encode("ascii")).hexdigest()
        if (
            record.tenant_id != identity.tenant_id
            or record.service_id != identity.service_id
            or record.lease_id != lease.lease_id
            or record.runtime_instance_id != lease.runtime_instance_id
            or record.plan_checksum != lease.plan_checksum
            or not compare_digest(record.token_digest, digest)
        ):
            raise ForbiddenError()
        if scope == "launcher:run":
            self._policy.authorize_run(identity, record.plan_checksum)
        else:
            self._policy.authorize_cleanup(identity, record)
        return identity, record

    def _write(
        self,
        credential: SecretStr,
        identity: BridgeIdentity,
        before: OwnershipRecord,
        state: OwnershipState,
        scope: BridgeScope,
        resource_id: str | None = None,
    ) -> OwnershipRecord:
        self._fresh(credential, identity, scope)
        if scope == "launcher:run":
            self._policy.authorize_run(identity, before.plan_checksum)
        else:
            self._policy.authorize_cleanup(identity, before)
        after = validate_contract(
            OwnershipRecord,
            before.model_dump()
            | {
                "state": state,
                "revision": before.revision + 1,
                "writer_fence": self.session.fence,
                "resource_id": before.resource_id if resource_id is None else resource_id,
                "commands_sealed": state in {"SEALED", "QUARANTINED", "CLEANED"},
                "cleanup_verified": state == "CLEANED",
            },
        )
        committed = self._journal.replace(self.session, before.revision, after, identity.service_id)
        return self._published(credential, identity, scope, after, committed)

    def _published(
        self,
        credential: SecretStr,
        identity: BridgeIdentity,
        scope: BridgeScope,
        expected: OwnershipRecord,
        committed: object,
    ) -> OwnershipRecord:
        actual = validate_contract(OwnershipRecord, committed)
        if actual != expected or expected.store_id != self.session.store_id:
            raise VerificationFailedError()
        self._fresh(credential, identity, scope)
        if scope == "launcher:run":
            self._policy.authorize_run(identity, expected.plan_checksum)
        else:
            self._policy.authorize_cleanup(identity, expected)
        loaded = validate_contract(
            OwnershipRecord,
            self._journal.load(
                self.session, identity.tenant_id, identity.service_id, expected.lease_id
            ),
        )
        if loaded != expected:
            raise VerificationFailedError()
        self._fresh(credential, identity, scope)
        if scope == "launcher:run":
            self._policy.authorize_run(identity, expected.plan_checksum)
        else:
            self._policy.authorize_cleanup(identity, expected)
        return actual

    def prepare_create(
        self, credential: SecretStr, plan: SandboxLaunchPlan, lease: RuntimeLease
    ) -> BridgeIntent:
        identity = self._identity(credential, "launcher:run")
        plan = validate_contract(SandboxLaunchPlan, plan)
        lease = validate_contract(RuntimeLease, lease)
        if identity.tenant_id != plan.scope.tenant_id or lease.plan_checksum != plan.checksum:
            raise ForbiddenError()
        self._policy.authorize_run(identity, plan.checksum)
        self._fresh(credential, identity, "launcher:run")
        self._policy.authorize_run(identity, plan.checksum)
        record = validate_contract(
            OwnershipRecord,
            {
                "store_id": self.session.store_id,
                "lease_id": lease.lease_id,
                "runtime_instance_id": lease.runtime_instance_id,
                "token_digest": sha256(lease.ownership_token.encode("ascii")).hexdigest(),
                "service_id": identity.service_id,
                **plan.scope.model_dump(exclude={"policy_version"}),
                "plan_checksum": plan.checksum,
                "profile_checksum": plan.profile_checksum,
                "request_checksum": plan.request_checksum,
                "state": "CREATE_PENDING",
                "revision": 1,
                "writer_fence": self.session.fence,
            },
        )
        committed = self._journal.reserve(self.session, record, identity.service_id)
        record = self._published(credential, identity, "launcher:run", record, committed)
        return BridgeIntent(effect="CREATE", session=self.session, record=record, lease=lease)

    def prepare_start(
        self, credential: SecretStr, lease: RuntimeLease, *, revision: int
    ) -> BridgeIntent:
        identity, record = self._owned(credential, lease, "launcher:run")
        if type(revision) is not int or record.revision != revision or record.state != "CREATED":
            raise VerificationFailedError()
        after = self._write(credential, identity, record, "START_PENDING", "launcher:run")
        return BridgeIntent(effect="START", session=self.session, record=after, lease=lease)

    def _observation(self, record: OwnershipRecord) -> OwnershipObservation | None:
        try:
            observed = validate_contract(
                OwnershipObservation, self._observer.observe(self.session, record)
            )
            if (
                observed.session != self.session
                or observed.lease_id != record.lease_id
                or observed.runtime_instance_id != record.runtime_instance_id
                or observed.plan_checksum != record.plan_checksum
                or observed.revision != record.revision
                or (
                    record.resource_id is not None
                    and observed.resource_id is not None
                    and record.resource_id != observed.resource_id
                )
            ):
                return None
            return observed
        except Exception:
            return None  # no valid proof; do not expose observer internals

    def confirm(
        self, credential: SecretStr, lease: RuntimeLease, *, revision: int
    ) -> OwnershipRecord:
        identity, record = self._owned(credential, lease, "launcher:run")
        if (
            type(revision) is not int
            or record.revision != revision
            or record.state not in {"CREATE_PENDING", "START_PENDING"}
        ):
            raise VerificationFailedError()
        expected: Literal["CREATED", "RUNNING"] = (
            "CREATED" if record.state == "CREATE_PENDING" else "RUNNING"
        )
        observed = self._observation(record)
        if (
            observed is None
            or observed.state != expected
            or observed.resource_id is None
            or not observed.creation_settled
        ):
            return self._write(credential, identity, record, "QUARANTINED", "launcher:run")
        return self._write(
            credential, identity, record, expected, "launcher:run", observed.resource_id
        )

    def reconcile(self, credential: SecretStr, lease: RuntimeLease) -> OwnershipRecord:
        identity, record = self._owned(credential, lease, "launcher:cleanup")
        if record.state == "CLEANED":
            return self._published(credential, identity, "launcher:cleanup", record, record)
        sealed = self._write(credential, identity, record, "SEALED", "launcher:cleanup")
        observed = self._observation(sealed)
        clean = (
            observed is not None
            and observed.state == "ABSENT"
            and observed.creation_settled
            and observed.no_descendants
        )
        return self._write(
            credential, identity, sealed, "CLEANED" if clean else "QUARANTINED", "launcher:cleanup"
        )

    def review_intent(self, credential: SecretStr, intent: BridgeIntent) -> BridgeIntentReview:
        intent = validate_contract(BridgeIntent, intent)
        identity, current = self._owned(credential, intent.lease, "launcher:run")
        if intent.session != self.session or current != intent.record:
            raise VerificationFailedError()
        current = self._published(credential, identity, "launcher:run", current, current)
        return BridgeIntentReview(effect=intent.effect, receipt=bridge_receipt(current))

    def recovery_status(self, credential: SecretStr, lease_id: str) -> BridgeReceipt:
        """Owner-scoped read without a lost ownership token; cannot rotate/adopt it."""
        identity = self._identity(credential, "launcher:cleanup")
        lease_id = validate_contract(BridgeLookup, {"lease_id": lease_id}).lease_id
        record = validate_contract(
            OwnershipRecord,
            self._journal.load(self.session, identity.tenant_id, identity.service_id, lease_id),
        )
        if record.lease_id != lease_id:
            raise VerificationFailedError()
        self._policy.authorize_cleanup(identity, record)
        record = self._published(credential, identity, "launcher:cleanup", record, record)
        return bridge_receipt(record)

    def check_effect_authority(self, credential: SecretStr, intent: BridgeIntent) -> None:
        """Auth/policy half of a synthetic backend gate; journal must check live ownership."""
        intent = validate_contract(BridgeIntent, intent)
        identity = self._identity(credential, "launcher:run")
        if (identity.service_id, identity.tenant_id) != (
            intent.record.service_id,
            intent.record.tenant_id,
        ):
            raise ForbiddenError()
        self._policy.authorize_run(identity, intent.record.plan_checksum)
        self._fresh(credential, identity, "launcher:run")
        self._policy.authorize_run(identity, intent.record.plan_checksum)

    def review_effect_cleanup(self, credential: SecretStr, lease: RuntimeLease) -> OwnershipRecord:
        identity, record = self._owned(credential, lease, "launcher:cleanup")
        return self._published(credential, identity, "launcher:cleanup", record, record)

    def check_effect_cleanup(self, credential: SecretStr, record: OwnershipRecord) -> None:
        """Auth/policy half only; no raw token recovery or remote cleanup permission."""
        record = validate_contract(OwnershipRecord, record)
        identity = self._identity(credential, "launcher:cleanup")
        self._policy.authorize_cleanup(identity, record)
        self._fresh(credential, identity, "launcher:cleanup")
        self._policy.authorize_cleanup(identity, record)
