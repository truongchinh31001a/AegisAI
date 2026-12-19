"""Mandatory synthetic workload authority usable without an ownership journal."""

from collections.abc import Callable
from datetime import datetime
from hashlib import sha256
from hmac import compare_digest

from pydantic import SecretStr

from aegis.core.contracts import validate_contract
from aegis.core.errors import (
    AegisError,
    ForbiddenError,
    InvalidInputError,
    ProviderUnavailableError,
)
from aegis.core.sandbox_bridge import (
    BridgeAuthenticator,
    BridgeIdentity,
    BridgePolicy,
    BridgeScope,
    OwnershipRecord,
    identity_is_current,
)
from aegis.core.sandbox_runtime import RuntimeLease


class FakeBackendAuthority:
    def __init__(
        self,
        *,
        authenticator: BridgeAuthenticator,
        policy: BridgePolicy,
        clock: Callable[[], datetime],
    ) -> None:
        self._authenticator, self._policy, self._clock = authenticator, policy, clock

    def identity(self, credential: SecretStr, scope: BridgeScope) -> BridgeIdentity:
        if (
            not isinstance(credential, SecretStr)
            or not isinstance(scope, str)
            or scope
            not in {
                "launcher:run",
                "launcher:cleanup",
            }
        ):
            raise ForbiddenError()
        try:
            identity = validate_contract(
                BridgeIdentity, self._authenticator.authenticate(credential)
            )
            now = self._clock()
            if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
                raise InvalidInputError()
            if scope not in identity.scopes or not identity_is_current(identity, now):
                raise ForbiddenError()
            return identity
        except InvalidInputError:
            raise ForbiddenError() from None
        except AegisError:
            raise
        except Exception:
            raise ProviderUnavailableError() from None

    def authorize(
        self, credential: SecretStr, scope: BridgeScope, owner: OwnershipRecord, lease: RuntimeLease
    ) -> None:
        owner = validate_contract(OwnershipRecord, owner)
        lease = validate_contract(RuntimeLease, lease)
        identity = self.identity(credential, scope)
        if (
            identity.service_id != owner.service_id
            or identity.tenant_id != owner.tenant_id
            or lease.lease_id != owner.lease_id
            or lease.runtime_instance_id != owner.runtime_instance_id
            or lease.plan_checksum != owner.plan_checksum
            or not compare_digest(
                sha256(lease.ownership_token.encode("ascii")).hexdigest(), owner.token_digest
            )
        ):
            raise ForbiddenError()
        try:
            if scope == "launcher:run":
                self._policy.authorize_run(identity, owner.plan_checksum)
            else:
                self._policy.authorize_cleanup(identity, owner)
            if self.identity(credential, scope) != identity:
                raise ForbiddenError()
            if scope == "launcher:run":
                self._policy.authorize_run(identity, owner.plan_checksum)
            else:
                self._policy.authorize_cleanup(identity, owner)
        except AegisError:
            raise
        except Exception:
            raise ProviderUnavailableError() from None
