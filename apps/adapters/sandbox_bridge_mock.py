"""Offline identity/observer fixtures; no TLS/JWT verification or runtime effects."""

from collections.abc import Callable, Sequence
from hmac import compare_digest

from pydantic import Field, SecretStr

from aegis.core.contracts import Contract, validate_contract
from aegis.core.errors import ForbiddenError, InvalidInputError
from aegis.core.sandbox_bridge import (
    BridgeIdentity,
    JournalSession,
    OwnershipObservation,
    OwnershipRecord,
)


class MockBridgeCredential(Contract):
    secret: SecretStr = Field(repr=False)
    identity: BridgeIdentity


class MockBridgeAuthenticator:
    """Exact opaque-token registry supplied by the application, not token claims."""

    def __init__(self, grants: Sequence[MockBridgeCredential]) -> None:
        self.replace(grants)

    def replace(self, grants: Sequence[MockBridgeCredential]) -> None:
        if len(grants) > 32:
            raise InvalidInputError()
        validated = tuple(validate_contract(MockBridgeCredential, g) for g in grants)
        secrets = [g.secret.get_secret_value() for g in validated]
        if any(not value.isascii() or not 32 <= len(value) <= 256 for value in secrets) or len(
            set(secrets)
        ) != len(secrets):
            raise InvalidInputError()
        self._grants = validated

    def authenticate(self, credential: SecretStr) -> BridgeIdentity:
        if not isinstance(credential, SecretStr):
            raise ForbiddenError()
        value = credential.get_secret_value()
        if not value.isascii() or not 32 <= len(value) <= 256:
            raise ForbiddenError()
        for grant in self._grants:
            if compare_digest(grant.secret.get_secret_value(), value):
                return grant.identity
        raise ForbiddenError()


class MockOwnershipObserver:
    """Default UNKNOWN. Tests explicitly arrange synthetic state, never measure OS."""

    def __init__(self) -> None:
        self.state = "UNKNOWN"
        self.resource_id: str | None = None
        self.creation_settled = False
        self.no_descendants = False
        self.before_observe: Callable[[], None] | None = None
        self.calls = 0

    def observe(self, session: JournalSession, record: OwnershipRecord) -> OwnershipObservation:
        self.calls += 1
        if self.before_observe:
            self.before_observe()
        return validate_contract(
            OwnershipObservation,
            {
                "session": session,
                "lease_id": record.lease_id,
                "runtime_instance_id": record.runtime_instance_id,
                "plan_checksum": record.plan_checksum,
                "revision": record.revision,
                "state": self.state,
                "resource_id": self.resource_id,
                "creation_settled": self.creation_settled,
                "no_descendants": self.no_descendants,
            },
        )
