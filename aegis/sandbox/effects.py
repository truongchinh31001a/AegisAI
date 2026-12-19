"""Bounded synthetic consumer with durable single-admission/no-replay accounting."""

import asyncio

from pydantic import SecretStr

from aegis.core.contracts import validate_contract
from aegis.core.errors import (
    AegisError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.sandbox_bridge import BridgeIntent, OwnershipRecord, bridge_receipt
from aegis.core.sandbox_effects import (
    EffectAdmission,
    EffectJournal,
    EffectKind,
    FakeEffectBackend,
    FakeEffectConsumerConfig,
    FakeEffectReceipt,
    ownership_origin_matches,
    validate_effect_transition,
)
from aegis.core.sandbox_runtime import RuntimeLease
from aegis.sandbox.bridge import AuthenticatedBridgeDesign


class FakeEffectConsumer:
    """Never executes code; ports model synthetic effects only, with no live fallback."""

    def __init__(
        self,
        *,
        bridge: AuthenticatedBridgeDesign,
        journal: EffectJournal,
        backend: FakeEffectBackend,
        config: FakeEffectConsumerConfig,
    ) -> None:
        self._config = validate_contract(FakeEffectConsumerConfig, config)
        if backend.mode != "synthetic-only":
            raise InvalidInputError()
        self._bridge = bridge
        self._journal = journal
        self._backend = backend

    def _review(self, credential: SecretStr, intent: BridgeIntent) -> None:
        reviewed = self._bridge.review_intent(credential, intent)
        if reviewed.receipt != bridge_receipt(intent.record):
            raise VerificationFailedError()

    async def consume(self, credential: SecretStr, intent: BridgeIntent) -> EffectAdmission:
        intent = validate_contract(BridgeIntent, intent)
        admission: EffectAdmission | None = None
        loop = asyncio.get_running_loop()
        task = asyncio.current_task()
        deadline = loop.time() + self._config.operation_timeout_seconds

        def check_cancellation() -> None:
            if task is not None and task.cancelling():
                raise asyncio.CancelledError() from None

        def authorize() -> None:
            check_cancellation()
            if self._backend.mode != "synthetic-only":
                raise InvalidInputError()
            if loop.time() >= deadline:
                raise OperationTimeoutError()
            self._bridge.check_effect_authority(credential, intent)

        try:
            async with asyncio.timeout_at(deadline):
                self._review(credential, intent)
                admission = validate_contract(
                    EffectAdmission,
                    self._journal.admit_effect(
                        self._bridge.session, intent, self._config.consumer_id, authorize
                    ),
                )
                if (
                    admission.session != intent.session
                    or admission.ownership != intent.record
                    or admission.effect != intent.effect
                    or admission.consumer_id != self._config.consumer_id
                    or admission.state != "ADMITTED"
                    or admission.revision != 1
                ):
                    raise VerificationFailedError()
                self._review(credential, intent)
                begun = validate_contract(
                    EffectAdmission,
                    self._journal.begin_effect(self._bridge.session, admission, authorize),
                )
                self._transition(admission, begun, "DISPATCHING")
                admission = begun
                receipt = validate_contract(
                    FakeEffectReceipt, await self._backend.apply(admission, authorize)
                )
                completed = validate_contract(
                    EffectAdmission,
                    self._journal.complete_effect(self._bridge.session, admission, receipt),
                )
                self._transition(admission, completed, "APPLIED")
                if completed.outcome != receipt:
                    raise VerificationFailedError()
                self._readback(completed, intent.record)
                admission = completed
                # Accounting is retained even if authority/deadline is lost after apply.
                authorize()
                self._review(credential, intent)
                authorize()
                return completed
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            check_cancellation()
            raise OperationTimeoutError() from None
        except AegisError:
            check_cancellation()
            raise
        except Exception:
            check_cancellation()
            raise ProviderUnavailableError() from None
        finally:
            if admission is not None and admission.state in {"ADMITTED", "DISPATCHING"}:
                try:
                    self._journal.abandon_effect(self._bridge.session, admission)
                except Exception:
                    # Storage loss/takeover may prevent accounting; persisted pending state
                    # still blocks replay. Never replace cancellation or pretend rollback.
                    pass

    @staticmethod
    def _transition(before: EffectAdmission, after: EffectAdmission, state: str) -> None:
        try:
            validate_effect_transition(before, after)
        except ValueError:
            raise VerificationFailedError() from None
        if after.state != state:
            raise VerificationFailedError()

    def _readback(self, expected: EffectAdmission, owner: OwnershipRecord) -> None:
        loaded = validate_contract(
            EffectAdmission,
            self._journal.load_effect(self._bridge.session, owner, expected.effect),
        )
        if loaded != expected:
            raise VerificationFailedError()

    def recover(
        self, credential: SecretStr, lease: RuntimeLease, effect: EffectKind
    ) -> EffectAdmission:
        if not isinstance(effect, str) or effect not in {"CREATE", "START"}:
            raise InvalidInputError()
        try:
            return self._recover(credential, lease, effect)
        except AegisError:
            raise
        except Exception:
            raise ProviderUnavailableError() from None

    def _recover(
        self, credential: SecretStr, lease: RuntimeLease, effect: EffectKind
    ) -> EffectAdmission:
        owner = self._bridge.review_effect_cleanup(credential, lease)
        result = validate_contract(
            EffectAdmission,
            self._journal.recover_effect(
                self._bridge.session,
                owner,
                effect,
                lambda: self._bridge.check_effect_cleanup(credential, owner),
            ),
        )
        if (
            result.effect != effect
            or not ownership_origin_matches(result.ownership, owner)
            or result.session.fence > self._bridge.session.fence
            or result.state not in {"APPLIED", "ABORTED"}
        ):
            raise VerificationFailedError()
        self._readback(result, owner)
        self._bridge.review_effect_cleanup(credential, lease)
        return result
