"""Synthetic target allowlists/data residency; no production identity verification."""

from threading import RLock

from aegis.core.contracts import Principal, Role, validate_contract
from aegis.core.errors import BudgetExceededError, ForbiddenError, InvalidInputError
from aegis.core.routing import (
    RoutingAuthorization,
    RoutingCatalog,
    RoutingGrant,
    RoutingRequest,
    routing_hash,
    routing_principal_hash,
)


class InMemoryRoutingPolicy:
    def __init__(self, *, version: str, grants: tuple[RoutingGrant, ...] = ()) -> None:
        if (
            not isinstance(version, str)
            or not version
            or len(version) > 128
            or any(c.isspace() for c in version)
        ):
            raise InvalidInputError()
        self._version = version
        self._lock = RLock()
        validated = tuple(validate_contract(RoutingGrant, g) for g in grants)
        self._grants = {(g.tenant_id, g.task_type): g for g in validated}
        if len(self._grants) != len(grants) or len(grants) > 256:
            raise InvalidInputError()
        self._revisions: dict[str, int] = {}

    def set_grant(self, grant: RoutingGrant, principal: Principal) -> None:
        grant = validate_contract(RoutingGrant, grant)
        principal = validate_contract(Principal, principal)
        with self._lock:
            if (
                principal.tenant_id != grant.tenant_id
                or principal.policy_version != self._version
                or Role.ADMIN not in principal.roles
                or "routing:manage_grants" not in principal.scopes
            ):
                raise ForbiddenError()
            key = grant.tenant_id, grant.task_type
            if key not in self._grants and len(self._grants) >= 256:
                raise BudgetExceededError()
            self._grants[key] = grant
            self._revisions[grant.tenant_id] = self._revisions.get(grant.tenant_id, 0) + 1

    def authorize(
        self, request: RoutingRequest, catalog: RoutingCatalog, principal: Principal
    ) -> RoutingAuthorization:
        request = validate_contract(RoutingRequest, request)
        catalog = validate_contract(RoutingCatalog, catalog)
        principal = validate_contract(Principal, principal)
        with self._lock:
            grant = self._grants.get((principal.tenant_id, request.task_type))
            if (
                grant is None
                or principal.policy_version != self._version
                or "routing:select" not in principal.scopes
                or principal.user_id not in grant.user_ids
                or not (set(principal.roles) & set(grant.roles))
                or request.data_class not in grant.data_classes
            ):
                raise ForbiddenError()
            allowed = tuple(
                c.target.target_id
                for c in catalog.candidates
                if c.target in grant.allowed_targets
                and (
                    c.target.residency == "local"
                    or (grant.allow_cloud and request.data_class != "restricted")
                )
            )
            return RoutingAuthorization(
                tenant_id=principal.tenant_id,
                principal_hash=routing_principal_hash(principal),
                request_hash=routing_hash(request),
                catalog_hash=routing_hash(catalog),
                policy_version=self._version,
                revision=self._revisions.get(principal.tenant_id, 0),
                allowed_target_ids=allowed,
            )

    def check(
        self,
        authorization: RoutingAuthorization,
        request: RoutingRequest,
        catalog: RoutingCatalog,
        principal: Principal,
    ) -> None:
        authorization = validate_contract(RoutingAuthorization, authorization)
        if self.authorize(request, catalog, principal) != authorization:
            raise ForbiddenError()

    def check_dispatch(
        self,
        authorization: RoutingAuthorization,
        request: RoutingRequest,
        catalog: RoutingCatalog,
        principal: Principal,
    ) -> None:
        principal = validate_contract(Principal, principal)
        request = validate_contract(RoutingRequest, request)
        with self._lock:
            grant = self._grants.get((principal.tenant_id, request.task_type))
            if (
                "routing:dispatch" not in principal.scopes
                or grant is None
                or not grant.allow_fake_dispatch
            ):
                raise ForbiddenError()
            self.check(authorization, request, catalog, principal)
