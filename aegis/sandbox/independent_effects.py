"""Fake consumer across two independent stores, without atomic-commit or real execution claims."""

import asyncio
from hashlib import sha256
from hmac import compare_digest

from pydantic import SecretStr

from aegis.core.contracts import validate_contract
from aegis.core.errors import (
    AegisError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.sandbox_backend import (
    BackendFence,
    BackendObservation,
    BackendRecord,
    IndependentEffectJournal,
    IndependentEffectResult,
    IndependentFakeBackend,
    effect_binding,
)
from aegis.core.sandbox_bridge import BridgeIntent, BridgeScope, OwnershipRecord, bridge_receipt
from aegis.core.sandbox_effects import (
    EffectAdmission,
    EffectKind,
    FakeEffectConsumerConfig,
    ownership_origin_matches,
)
from aegis.core.sandbox_runtime import RuntimeLease
from aegis.sandbox.bridge import AuthenticatedBridgeDesign


class IndependentFakeEffectConsumer:
    def __init__(
        self,
        *,
        bridge: AuthenticatedBridgeDesign,
        journal: IndependentEffectJournal,
        backend: IndependentFakeBackend,
        fence: BackendFence,
        config: FakeEffectConsumerConfig,
    ) -> None:
        fence = validate_contract(BackendFence, fence)
        self._config = validate_contract(FakeEffectConsumerConfig, config)
        if (
            backend.mode != "synthetic-only"
            or fence.phase != "ACTIVE"
            or (fence.journal_store_id, fence.journal_fence)
            != (bridge.session.store_id, bridge.session.fence)
        ):
            raise InvalidInputError()
        self._bridge, self._journal, self._backend, self.fence = bridge, journal, backend, fence

    def _review(self, credential: SecretStr, intent: BridgeIntent) -> None:
        if self._bridge.review_intent(credential, intent).receipt != bridge_receipt(intent.record):
            raise VerificationFailedError()

    def lookup(
        self, credential: SecretStr, lease: RuntimeLease, effect: EffectKind
    ) -> BackendObservation:
        """No ownership journal access: authenticated backend facts or UNKNOWN only."""
        try:
            return self._lookup(credential, lease, effect, "launcher:cleanup")
        except AegisError:
            raise
        except Exception:
            raise ProviderUnavailableError() from None

    def _lookup(
        self, credential: SecretStr, lease: RuntimeLease, effect: EffectKind, scope: BridgeScope
    ) -> BackendObservation:
        lease = validate_contract(RuntimeLease, lease)
        result = validate_contract(
            BackendObservation, self._backend.lookup(credential, self.fence, lease, effect, scope)
        )
        if (
            result.fence != self.fence
            or result.lease_id != lease.lease_id
            or result.effect != effect
        ):
            raise VerificationFailedError()
        if result.record is not None:
            owner = result.record.binding.ownership
            if (
                owner.runtime_instance_id != lease.runtime_instance_id
                or owner.plan_checksum != lease.plan_checksum
                or not compare_digest(
                    owner.token_digest, sha256(lease.ownership_token.encode("ascii")).hexdigest()
                )
            ):
                raise VerificationFailedError()
        return result

    def _conclusive(self, observation: BackendObservation, admission: EffectAdmission) -> None:
        if (
            observation.fence != self.fence
            or observation.state not in {"APPLIED", "ABORTED"}
            or observation.record is None
            or observation.record.binding != effect_binding(admission)
        ):
            raise VerificationFailedError()

    def _ack(
        self, owner: OwnershipRecord, admission: EffectAdmission, observation: BackendObservation
    ) -> EffectAdmission:
        if not ownership_origin_matches(admission.ownership, owner):
            raise VerificationFailedError()
        self._conclusive(observation, admission)
        acknowledged = validate_contract(
            EffectAdmission,
            self._journal.acknowledge_backend(self._bridge.session, owner, admission, observation),
        )
        validate_contract(
            IndependentEffectResult, {"journal": acknowledged, "backend": observation}
        )
        current = validate_contract(
            EffectAdmission,
            self._journal.load_effect(self._bridge.session, owner, admission.effect),
        )
        if current != acknowledged:
            raise VerificationFailedError()
        return acknowledged

    async def consume(self, credential: SecretStr, intent: BridgeIntent) -> IndependentEffectResult:
        intent = validate_contract(BridgeIntent, intent)
        admission: EffectAdmission | None = None
        task = asyncio.current_task()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._config.operation_timeout_seconds

        def check_cancel() -> None:
            if task is not None and task.cancelling():
                raise asyncio.CancelledError() from None

        def check() -> None:
            check_cancel()
            if loop.time() >= deadline:
                raise OperationTimeoutError()
            if self._backend.mode != "synthetic-only":
                raise InvalidInputError()

        def authorize_journal() -> None:
            check()
            self._bridge.check_effect_authority(credential, intent)

        try:
            async with asyncio.timeout_at(deadline):
                self._review(credential, intent)
                admission = validate_contract(
                    EffectAdmission,
                    self._journal.admit_effect(
                        self._bridge.session, intent, self._config.consumer_id, authorize_journal
                    ),
                )
                if (
                    admission.ownership != intent.record
                    or admission.session != intent.session
                    or admission.effect != intent.effect
                    or admission.consumer_id != self._config.consumer_id
                    or admission.state != "ADMITTED"
                ):
                    raise VerificationFailedError()
                begun = validate_contract(
                    EffectAdmission,
                    self._journal.begin_effect(self._bridge.session, admission, authorize_journal),
                )
                if (
                    effect_binding(begun) != effect_binding(admission)
                    or begun.state != "DISPATCHING"
                ):
                    raise VerificationFailedError()
                admission = begun
                self._review(credential, intent)
                ticket = validate_contract(
                    BackendRecord,
                    self._backend.register(credential, self.fence, intent.lease, admission, check),
                )
                if (
                    ticket.binding != effect_binding(admission)
                    or ticket.backend_id != self.fence.backend_id
                    or ticket.issued_epoch != self.fence.epoch
                    or ticket.state != "REGISTERED"
                ):
                    raise VerificationFailedError()
                self._review(credential, intent)
                applied = validate_contract(
                    BackendObservation,
                    await self._backend.apply(credential, self.fence, intent.lease, ticket, check),
                )
                self._conclusive(applied, admission)
                if applied.state != "APPLIED":
                    raise VerificationFailedError()
                proof = self._lookup(credential, intent.lease, intent.effect, "launcher:run")
                if proof != applied:
                    raise VerificationFailedError()
                acknowledged = self._ack(intent.record, admission, proof)
                admission = acknowledged
                if self._lookup(credential, intent.lease, intent.effect, "launcher:run") != proof:
                    raise VerificationFailedError()
                self._review(credential, intent)
                authorize_journal()
                check()
                return IndependentEffectResult(journal=acknowledged, backend=proof)
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            check_cancel()
            raise OperationTimeoutError() from None
        except AegisError:
            check_cancel()
            raise
        except Exception:
            check_cancel()
            raise ProviderUnavailableError() from None
        finally:
            if admission is not None and admission.state in {"ADMITTED", "DISPATCHING"}:
                try:
                    self._backend.close_effect(credential, self.fence, intent.lease, admission)
                except Exception:
                    pass  # no fresh cleanup authority/storage: preserve ambiguity
                try:
                    self._journal.abandon_effect(self._bridge.session, admission)
                except Exception:
                    pass

    def recover(
        self, credential: SecretStr, lease: RuntimeLease, effect: EffectKind
    ) -> IndependentEffectResult:
        try:
            owner = self._bridge.review_effect_cleanup(credential, lease)
            admission = validate_contract(
                EffectAdmission, self._journal.load_effect(self._bridge.session, owner, effect)
            )
            if admission.effect != effect or not ownership_origin_matches(
                admission.ownership, owner
            ):
                raise VerificationFailedError()
            observed = self._lookup(credential, lease, effect, "launcher:cleanup")
            if admission.state in {"APPLIED", "ABORTED"}:
                # Known terminal facts cannot recreate missing backend history.
                self._conclusive(observed, admission)
                if (
                    observed.state != admission.state
                    or observed.record is None
                    or observed.record.receipt != admission.outcome
                ):
                    raise VerificationFailedError()
                proof = observed
            else:
                if observed.record is not None and observed.record.binding != effect_binding(
                    admission
                ):
                    raise VerificationFailedError()
                if admission.state == "ADMITTED" and observed.state == "APPLIED":
                    raise VerificationFailedError()
                proof = validate_contract(
                    BackendObservation,
                    self._backend.close_effect(credential, self.fence, lease, admission),
                )
            self._conclusive(proof, admission)
            if self._lookup(credential, lease, effect, "launcher:cleanup") != proof:
                raise VerificationFailedError()
            acknowledged = self._ack(owner, admission, proof)
            if self._lookup(credential, lease, effect, "launcher:cleanup") != proof:
                raise VerificationFailedError()
            self._bridge.review_effect_cleanup(credential, lease)
            return IndependentEffectResult(journal=acknowledged, backend=proof)
        except AegisError:
            raise
        except Exception:
            raise ProviderUnavailableError() from None
