"""Metadata-only model routing contracts; decisions never authorize dispatch."""

from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from hashlib import sha256
from typing import Annotated, Literal, Protocol, Self

from pydantic import Field, StrictBool, StringConstraints, model_validator

from aegis.core.contracts import SHA256, Contract, Principal, Role
from aegis.core.json import canonical_json

type RoutingID = Annotated[
    str, StringConstraints(strict=True, min_length=1, max_length=128, pattern=r"^\S+$")
]
type DataClass = Literal["public", "internal", "restricted"]
type OutputMode = Literal["text", "action"]
type QualityScore = Annotated[Decimal, Field(ge=0, le=1, max_digits=7, decimal_places=6)]
type TokenPrice = Annotated[Decimal, Field(ge=0, le=1_000_000, max_digits=19, decimal_places=12)]
type RoutingCost = Annotated[Decimal, Field(ge=0, le=2_000_000, max_digits=25, decimal_places=18)]
type NoRouteReason = Literal[
    "NO_ALLOWED_TARGET",
    "BUDGET_UNAVAILABLE",
    "CAPABILITY_UNAVAILABLE",
    "ESTIMATE_UNAVAILABLE",
    "QUALITY_THRESHOLD",
    "LATENCY_THRESHOLD",
]


class RoutingTarget(Contract):
    target_id: RoutingID
    provider: RoutingID
    model: RoutingID
    revision: RoutingID
    residency: Literal["local", "cloud"]
    output_modes: Annotated[tuple[OutputMode, ...], Field(min_length=1, max_length=2)]
    context_window_tokens: Annotated[int, Field(strict=True, ge=16, le=2_000_000)]
    max_output_tokens: Annotated[int, Field(strict=True, ge=16, le=1_000_000)]

    @model_validator(mode="after")
    def supported_capacity(self) -> Self:
        if self.max_output_tokens > self.context_window_tokens:
            raise ValueError("Output capacity exceeds context window")
        object.__setattr__(self, "output_modes", tuple(sorted(set(self.output_modes))))
        return self


class RoutingCandidate(Contract):
    target: RoutingTarget
    # Configured estimates, not measured results or proven upper bounds.
    quality_score: QualityScore | None = None
    estimated_latency_ms: Annotated[int, Field(strict=True, ge=1, le=600_000)] | None = None
    input_usd_per_million: TokenPrice | None = None
    output_usd_per_million: TokenPrice | None = None


class RoutingCatalog(Contract):
    schema_version: Literal["routing-catalog-v1"] = "routing-catalog-v1"
    candidates: Annotated[tuple[RoutingCandidate, ...], Field(max_length=64)] = ()

    @model_validator(mode="after")
    def canonical_catalog(self) -> Self:
        ids = [c.target.target_id for c in self.candidates]
        if len(ids) != len(set(ids)):
            raise ValueError("Target IDs must be unique")
        object.__setattr__(
            self, "candidates", tuple(sorted(self.candidates, key=lambda c: c.target.target_id))
        )
        return self


class RoutingRequest(Contract):
    schema_version: Literal["routing-request-v1"] = "routing-request-v1"
    task_type: RoutingID
    input_digest: SHA256
    data_class: DataClass
    output_mode: OutputMode = "text"
    input_token_bound: Annotated[int, Field(strict=True, ge=1, le=1_000_000)]
    max_output_tokens: Annotated[int, Field(strict=True, ge=16, le=1_000_000)]
    min_quality_score: QualityScore
    max_estimated_latency_ms: Annotated[int, Field(strict=True, ge=1, le=600_000)]
    remaining_llm_calls: Annotated[int, Field(strict=True, ge=0, le=10_000)]
    remaining_tokens: Annotated[int, Field(strict=True, ge=0, le=1_000_000_000)]
    remaining_cost_usd: RoutingCost


def routing_hash(value: Contract) -> str:
    return sha256(canonical_json(value.model_dump(mode="json")).encode()).hexdigest()


def routing_principal_hash(principal: Principal) -> str:
    payload = principal.model_dump(mode="json")
    payload["roles"], payload["scopes"] = (
        sorted(set(principal.roles)),
        sorted(set(principal.scopes)),
    )
    return sha256(canonical_json(payload).encode()).hexdigest()


def estimated_route_cost(candidate: RoutingCandidate, request: RoutingRequest) -> Decimal | None:
    if candidate.input_usd_per_million is None or candidate.output_usd_per_million is None:
        return None
    # Bounded rates/tokens make the arithmetic exact, independent of ambient precision.
    with localcontext(Context(prec=50, rounding=ROUND_HALF_EVEN)):
        return (
            candidate.input_usd_per_million * request.input_token_bound
            + candidate.output_usd_per_million * request.max_output_tokens
        ) / Decimal(1_000_000)


class RoutingAuthorization(Contract):
    tenant_id: RoutingID
    principal_hash: SHA256
    request_hash: SHA256
    catalog_hash: SHA256
    policy_version: RoutingID
    revision: Annotated[int, Field(strict=True, ge=0)]
    allowed_target_ids: Annotated[tuple[RoutingID, ...], Field(max_length=64)]

    @model_validator(mode="after")
    def canonical_allowed(self) -> Self:
        if len(set(self.allowed_target_ids)) != len(self.allowed_target_ids):
            raise ValueError("Duplicate target permissions are not accepted")
        object.__setattr__(self, "allowed_target_ids", tuple(sorted(self.allowed_target_ids)))
        return self


class RoutingDecision(Contract):
    schema_version: Literal["routing-decision-v1"] = "routing-decision-v1"
    dispatch: Literal["disabled"] = "disabled"
    status: Literal["SELECTED", "NO_ROUTE"]
    reason: Literal["LOWEST_ESTIMATED_COST"] | NoRouteReason
    request: RoutingRequest = Field(repr=False)
    authorization: RoutingAuthorization = Field(repr=False)
    selected: RoutingCandidate | None = None
    estimated_cost_usd: RoutingCost | None = None

    @model_validator(mode="after")
    def consistent_selection(self) -> Self:
        req, candidate = self.request, self.selected
        if self.authorization.request_hash != routing_hash(req):
            raise ValueError("Decision belongs to another request")
        if self.status == "NO_ROUTE":
            if (
                candidate is not None
                or self.estimated_cost_usd is not None
                or self.reason == "LOWEST_ESTIMATED_COST"
            ):
                raise ValueError("No-route must not carry a dispatchable selection")
            return self
        if candidate is None or self.reason != "LOWEST_ESTIMATED_COST":
            raise ValueError("Selected outcome requires a selection and its reason")
        target = candidate.target
        cost = estimated_route_cost(candidate, req)
        if (
            target.target_id not in self.authorization.allowed_target_ids
            or (req.data_class == "restricted" and target.residency != "local")
            or req.output_mode not in target.output_modes
            or req.max_output_tokens > target.max_output_tokens
            or req.input_token_bound + req.max_output_tokens > target.context_window_tokens
            or candidate.quality_score is None
            or candidate.quality_score < req.min_quality_score
            or candidate.estimated_latency_ms is None
            or candidate.estimated_latency_ms > req.max_estimated_latency_ms
            or cost is None
            or self.estimated_cost_usd != cost
            or cost > req.remaining_cost_usd
            or req.remaining_llm_calls < 1
            or req.input_token_bound + req.max_output_tokens > req.remaining_tokens
        ):
            raise ValueError("Selection is not eligible under the declared request")
        return self


class RoutingGrant(Contract):
    tenant_id: RoutingID
    task_type: RoutingID
    roles: Annotated[tuple[Role, ...], Field(max_length=3)] = ()
    user_ids: Annotated[tuple[RoutingID, ...], Field(max_length=64)] = Field(default=(), repr=False)
    data_classes: Annotated[tuple[DataClass, ...], Field(max_length=3)] = ()
    allowed_targets: Annotated[tuple[RoutingTarget, ...], Field(max_length=64)] = ()
    allow_cloud: StrictBool = False
    allow_fake_dispatch: StrictBool = False

    @model_validator(mode="after")
    def canonical_grant(self) -> Self:
        ids = [t.target_id for t in self.allowed_targets]
        if len(ids) != len(set(ids)):
            raise ValueError("Target permissions must have unique IDs")
        object.__setattr__(self, "roles", tuple(sorted(set(self.roles))))
        object.__setattr__(self, "user_ids", tuple(sorted(set(self.user_ids))))
        object.__setattr__(self, "data_classes", tuple(sorted(set(self.data_classes))))
        object.__setattr__(
            self, "allowed_targets", tuple(sorted(self.allowed_targets, key=lambda t: t.target_id))
        )
        return self


class RoutingPolicy(Protocol):
    def authorize(
        self, request: RoutingRequest, catalog: RoutingCatalog, principal: Principal
    ) -> RoutingAuthorization: ...

    def check(
        self,
        authorization: RoutingAuthorization,
        request: RoutingRequest,
        catalog: RoutingCatalog,
        principal: Principal,
    ) -> None: ...


class ModelRouter(Protocol):
    async def select(self, request: RoutingRequest, principal: Principal) -> RoutingDecision: ...

    def check(
        self, decision: RoutingDecision, request: RoutingRequest, principal: Principal
    ) -> None: ...
