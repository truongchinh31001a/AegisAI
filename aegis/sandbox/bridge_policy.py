"""Explicit approval pins for the offline bridge reference, not production policy."""

from typing import Annotated

from pydantic import Field

from aegis.core.contracts import SHA256, Contract, validate_contract
from aegis.core.errors import ForbiddenError
from aegis.core.sandbox_bridge import BridgeIdentity, BridgeName, OwnershipRecord


class BridgeRunGrant(Contract):
    service_id: BridgeName
    tenant_id: BridgeName
    plan_checksum: SHA256


class BridgePolicyConfig(Contract):
    policy_version: BridgeName
    grants: Annotated[tuple[BridgeRunGrant, ...], Field(max_length=128)] = ()


class InMemoryBridgePolicy:
    """Application-owned configuration, no public grant-management/role bypass."""

    def __init__(self, config: BridgePolicyConfig) -> None:
        self._config = validate_contract(BridgePolicyConfig, config)

    def replace(self, config: BridgePolicyConfig) -> None:
        self._config = validate_contract(BridgePolicyConfig, config)

    def authorize_run(self, identity: BridgeIdentity, plan_checksum: str) -> None:
        grant = validate_contract(
            BridgeRunGrant,
            {
                "service_id": identity.service_id,
                "tenant_id": identity.tenant_id,
                "plan_checksum": plan_checksum,
            },
        )
        if (
            identity.policy_version != self._config.policy_version
            or "launcher:run" not in identity.scopes
            or grant not in self._config.grants
        ):
            raise ForbiddenError()

    def authorize_cleanup(self, identity: BridgeIdentity, record: OwnershipRecord) -> None:
        if (
            identity.policy_version != self._config.policy_version
            or "launcher:cleanup" not in identity.scopes
            or identity.service_id != record.service_id
            or identity.tenant_id != record.tenant_id
        ):
            raise ForbiddenError()
