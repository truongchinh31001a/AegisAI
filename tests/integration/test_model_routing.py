"""GAT-05 policy-first selection and failure/revocation; no live provider calls."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Context, Decimal, localcontext

import pytest

from aegis.core.contracts import Principal, Role
from aegis.core.errors import (
    BudgetExceededError,
    ForbiddenError,
    InvalidInputError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.routing import (
    RoutingAuthorization,
    RoutingCandidate,
    RoutingCatalog,
    RoutingDecision,
    RoutingGrant,
    RoutingRequest,
)
from aegis.gateway.router import PolicyFirstModelRouter
from aegis.gateway.routing_policy import InMemoryRoutingPolicy
from apps.routing_smoke import (
    demo_admin,
    demo_catalog,
    demo_grant,
    demo_principal,
    demo_request,
    run_smoke,
)


class HookPolicy:
    def __init__(self, policy: InMemoryRoutingPolicy) -> None:
        self.policy = policy
        self.callback: Callable[[], None] | None = None
        self.checks, self.at = 0, 1

    def authorize(
        self, request: RoutingRequest, catalog: RoutingCatalog, principal: Principal
    ) -> RoutingAuthorization:
        return self.policy.authorize(request, catalog, principal)

    def check(
        self,
        authorization: RoutingAuthorization,
        request: RoutingRequest,
        catalog: RoutingCatalog,
        principal: Principal,
    ) -> None:
        self.checks += 1
        if self.callback is not None and self.checks == self.at:
            callback, self.callback = self.callback, None
            callback()
        self.policy.check(authorization, request, catalog, principal)

    def arm(self, callback: Callable[[], None], at: int) -> None:
        self.callback, self.at, self.checks = callback, at, 0


class RecordingRouter(PolicyFirstModelRouter):
    def __init__(self, catalog: RoutingCatalog, policy: HookPolicy) -> None:
        super().__init__(catalog, policy=policy)
        self.estimated: list[str] = []
        self.callback: Callable[[], None] | None = None

    def _estimate(self, candidate: RoutingCandidate, request: RoutingRequest) -> Decimal | None:
        self.estimated.append(candidate.target.target_id)
        if self.callback is not None:
            callback, self.callback = self.callback, None
            callback()
        return super()._estimate(candidate, request)


@dataclass
class Case:
    router: RecordingRouter
    policy: InMemoryRoutingPolicy
    hook: HookPolicy
    catalog: RoutingCatalog


def build(catalog: RoutingCatalog | None = None, grant: RoutingGrant | None = None) -> Case:
    catalog = demo_catalog() if catalog is None else catalog
    policy = InMemoryRoutingPolicy(
        version="synthetic-v1", grants=(demo_grant(catalog) if grant is None else grant,)
    )
    hook = HookPolicy(policy)
    return Case(RecordingRouter(catalog, hook), policy, hook, catalog)


@pytest.fixture
def case() -> Case:
    return build()


def request(**changes: object) -> RoutingRequest:
    return RoutingRequest.model_validate(demo_request().model_dump() | changes)


def selected_id(result: RoutingDecision) -> str:
    assert result.status == "SELECTED" and result.selected is not None
    return result.selected.target.target_id


@pytest.mark.asyncio
async def test_smoke_reports_selection_without_dispatch_or_real_acceptance() -> None:
    report = await run_smoke()
    assert report["restricted_selected"] == "local-standard"
    assert report["public_selected"] == "cloud-cheap"
    assert report["estimated_cost_usd"] == "0.0012" and report["provider_calls"] == 0
    assert report["dispatch"] == "disabled" and report["regrant_stale_selection_denied"] is True
    assert report["reservation"] == report["fallback_dispatch"] == "NOT_IMPLEMENTED"
    assert (
        report["live_provider"]
        == report["production_auth_data_policy"]
        == report["G4_benchmark"]
        == "PENDING"
    )


@pytest.mark.asyncio
async def test_restricted_cloud_and_forbidden_cheapest_are_filtered_before_estimation(
    case: Case,
) -> None:
    assert (
        selected_id(await case.router.select(demo_request(), demo_principal())) == "local-standard"
    )
    assert "cloud-cheap" not in case.router.estimated
    grant = demo_grant()
    local_only = RoutingGrant.model_validate(
        grant.model_dump()
        | {
            "allowed_targets": tuple(
                t for t in grant.allowed_targets if t.target_id == "local-fast"
            )
        }
    )
    other = build(grant=local_only)
    assert (
        selected_id(await other.router.select(request(data_class="public"), demo_principal()))
        == "local-fast"
    )
    assert other.router.estimated == ["local-fast"]


@pytest.mark.parametrize("allow_cloud", [False, True])
@pytest.mark.asyncio
async def test_public_cloud_requires_explicit_permission_and_restricted_never_uses_cloud(
    allow_cloud: bool,
) -> None:
    grant = RoutingGrant.model_validate(demo_grant().model_dump() | {"allow_cloud": allow_cloud})
    c = build(grant=grant)
    result = await c.router.select(request(data_class="public"), demo_principal())
    assert selected_id(result) == ("cloud-cheap" if allow_cloud else "local-standard")
    assert selected_id(await c.router.select(demo_request(), demo_principal())) == "local-standard"


@pytest.mark.parametrize(
    "changes",
    [
        {"tenant_id": "B"},
        {"user_id": "other"},
        {"roles": (Role.VIEWER,)},
        {"roles": (Role.ADMIN,)},
        {"scopes": ()},
        {"policy_version": "old"},
    ],
)
@pytest.mark.asyncio
async def test_unauthorized_principal_is_denied_before_scoring(
    case: Case, changes: dict[str, object]
) -> None:
    principal = Principal.model_validate(demo_principal().model_dump() | changes)
    with pytest.raises(ForbiddenError):
        await case.router.select(demo_request(), principal)
    assert case.router.estimated == []


@pytest.mark.asyncio
async def test_unknown_task_and_data_class_grant_are_not_inferred_from_roles(case: Case) -> None:
    with pytest.raises(ForbiddenError):
        await case.router.select(request(task_type="other-task"), demo_principal())
    grant = RoutingGrant.model_validate(demo_grant().model_dump() | {"data_classes": ("public",)})
    case.policy.set_grant(grant, demo_admin())
    with pytest.raises(ForbiddenError):
        await case.router.select(demo_request(), demo_principal())
    assert case.router.estimated == []


@pytest.mark.parametrize(
    "changes",
    [
        {"min_quality_score": "0.85"},
        {"max_estimated_latency_ms": 200},
    ],
)
@pytest.mark.asyncio
async def test_quality_and_latency_thresholds_can_require_more_expensive_allowed_model(
    case: Case, changes: dict[str, object]
) -> None:
    assert (
        selected_id(await case.router.select(request(**changes), demo_principal())) == "local-fast"
    )


@pytest.mark.parametrize(
    "changes,reason",
    [
        ({"remaining_llm_calls": 0}, "BUDGET_UNAVAILABLE"),
        ({"remaining_tokens": 1099}, "BUDGET_UNAVAILABLE"),
        ({"remaining_cost_usd": "0.001199999999999999"}, "BUDGET_UNAVAILABLE"),
        ({"min_quality_score": "0.95"}, "QUALITY_THRESHOLD"),
        ({"max_estimated_latency_ms": 99}, "LATENCY_THRESHOLD"),
        ({"input_token_bound": 5000, "remaining_tokens": 6000}, "CAPABILITY_UNAVAILABLE"),
        ({"max_output_tokens": 1025, "remaining_tokens": 3000}, "CAPABILITY_UNAVAILABLE"),
    ],
)
@pytest.mark.asyncio
async def test_no_route_reports_bounded_reason_without_selection(
    case: Case, changes: dict[str, object], reason: str
) -> None:
    req = request(**changes)
    result = await case.router.select(req, demo_principal())
    assert (result.status, result.reason, result.selected, result.estimated_cost_usd) == (
        "NO_ROUTE",
        reason,
        None,
        None,
    )
    with pytest.raises(ForbiddenError):
        case.router.check(result, req, demo_principal())


@pytest.mark.parametrize(
    "missing",
    ["quality_score", "estimated_latency_ms", "input_usd_per_million", "output_usd_per_million"],
)
@pytest.mark.asyncio
async def test_unknown_estimate_is_not_zero_or_free(missing: str) -> None:
    local = next(c for c in demo_catalog().candidates if c.target.target_id == "local-standard")
    catalog = RoutingCatalog(
        candidates=(RoutingCandidate.model_validate(local.model_dump() | {missing: None}),)
    )
    c = build(catalog)
    result = await c.router.select(demo_request(), demo_principal())
    assert result.status == "NO_ROUTE" and result.reason == "ESTIMATE_UNAVAILABLE"


@pytest.mark.asyncio
async def test_capability_and_current_model_pin_are_required_before_scoring() -> None:
    original = demo_catalog()
    text_only = RoutingCatalog(
        candidates=tuple(
            c.model_copy(update={"target": c.target.model_copy(update={"output_modes": ("text",)})})
            for c in original.candidates
        )
    )
    c = build(text_only)
    result = await c.router.select(request(output_mode="action"), demo_principal())
    assert result.reason == "CAPABILITY_UNAVAILABLE" and c.router.estimated == []
    renamed = RoutingCatalog(
        candidates=tuple(
            c.model_copy(update={"target": c.target.model_copy(update={"model": "different"})})
            for c in original.candidates
        )
    )
    c = build(renamed, grant=demo_grant(original))
    result = await c.router.select(demo_request(), demo_principal())
    assert result.reason == "NO_ALLOWED_TARGET" and c.router.estimated == []


@pytest.mark.asyncio
async def test_budget_equality_and_token_bound_are_metadata_filters_not_reservations(
    case: Case,
) -> None:
    req = request(remaining_cost_usd="0.0012", remaining_llm_calls=1)
    result = await case.router.select(req, demo_principal())
    assert selected_id(result) == "local-standard" and result.estimated_cost_usd == Decimal(
        "0.0012"
    )
    assert await case.router.select(req, demo_principal()) == result
    assert req.remaining_llm_calls == 1 and req.remaining_tokens == 1100


@pytest.mark.asyncio
async def test_ties_and_decimal_precision_do_not_depend_on_catalog_order() -> None:
    base = next(c for c in demo_catalog().candidates if c.target.target_id == "local-standard")
    candidates = tuple(
        RoutingCandidate.model_validate(
            base.model_dump()
            | {
                "target": base.target.model_dump() | {"target_id": name},
                "quality_score": score,
                "estimated_latency_ms": 100,
            }
        )
        for name, score in [("a", "0.80"), ("b", "0.81"), ("c", "0.81")]
    )
    c = build(RoutingCatalog(candidates=candidates))
    with localcontext(Context(prec=1)):
        result = await c.router.select(demo_request(), demo_principal())
        assert selected_id(result) == "b"
        c.router.check(result, demo_request(), demo_principal())
    reverse = build(RoutingCatalog(candidates=tuple(reversed(candidates))))
    assert await reverse.router.select(demo_request(), demo_principal()) == result


@pytest.mark.parametrize("at", [1, 2])
@pytest.mark.asyncio
async def test_revoke_at_policy_boundaries_prevents_decision(case: Case, at: int) -> None:
    case.hook.arm(
        lambda: case.policy.set_grant(
            RoutingGrant.model_validate(demo_grant().model_dump() | {"roles": ()}), demo_admin()
        ),
        at,
    )
    with pytest.raises(ForbiddenError):
        await case.router.select(demo_request(), demo_principal())
    if at == 1:
        assert case.router.estimated == []


@pytest.mark.asyncio
async def test_revoke_regrant_during_ranking_and_stale_selection_are_rejected(case: Case) -> None:
    selected = await case.router.select(demo_request(), demo_principal())

    def regrant() -> None:
        case.policy.set_grant(
            RoutingGrant.model_validate(demo_grant().model_dump() | {"allowed_targets": ()}),
            demo_admin(),
        )
        case.policy.set_grant(demo_grant(), demo_admin())

    case.router.callback = regrant
    with pytest.raises(ForbiddenError):
        await case.router.select(demo_request(), demo_principal())
    with pytest.raises(ForbiddenError):
        case.router.check(selected, demo_request(), demo_principal())
    fresh = await case.router.select(demo_request(), demo_principal())
    case.router.check(fresh, demo_request(), demo_principal())


@pytest.mark.parametrize("at", [1, 2])
@pytest.mark.asyncio
async def test_pending_task_cancellation_cannot_publish_decision(case: Case, at: int) -> None:
    published: list[object] = []

    def cancel() -> None:
        task = asyncio.current_task()
        assert task is not None
        task.cancel()

    case.hook.arm(cancel, at)

    async def work() -> None:
        published.append(await case.router.select(demo_request(), demo_principal()))

    with pytest.raises(asyncio.CancelledError):
        await asyncio.create_task(work())
    assert published == []


@pytest.mark.parametrize("at", [1, 2])
@pytest.mark.asyncio
async def test_policy_failure_is_safe_and_does_not_return_older_decision(
    case: Case, at: int
) -> None:
    await case.router.select(demo_request(), demo_principal())

    def broken() -> None:
        raise RuntimeError("private provider credential")

    case.hook.arm(broken, at)
    with pytest.raises(ProviderUnavailableError) as error:
        await case.router.select(demo_request(), demo_principal())
    assert "private" not in str(error.value)


@pytest.mark.parametrize(
    "field,value",
    [
        ("tenant_id", "B"),
        ("principal_hash", "b" * 64),
        ("request_hash", "c" * 64),
        ("catalog_hash", "d" * 64),
        ("policy_version", "old"),
        ("allowed_target_ids", ("unknown",)),
    ],
)
@pytest.mark.asyncio
async def test_misrouted_authorization_never_reaches_scoring(
    case: Case, monkeypatch: pytest.MonkeyPatch, field: str, value: object
) -> None:
    def wrong(
        req: RoutingRequest, catalog: RoutingCatalog, principal: Principal
    ) -> RoutingAuthorization:
        auth = case.policy.authorize(req, catalog, principal)
        return RoutingAuthorization.model_validate(auth.model_dump() | {field: value})

    monkeypatch.setattr(case.hook, "authorize", wrong)
    with pytest.raises(VerificationFailedError):
        await case.router.select(demo_request(), demo_principal())
    assert case.router.estimated == []


@pytest.mark.asyncio
async def test_changed_request_catalog_or_legal_but_nonoptimal_selection_needs_reselect(
    case: Case,
) -> None:
    result = await case.router.select(demo_request(), demo_principal())
    with pytest.raises(VerificationFailedError):
        case.router.check(result, request(remaining_cost_usd="0.0001"), demo_principal())
    fast = next(c for c in case.catalog.candidates if c.target.target_id == "local-fast")
    forged = RoutingDecision.model_validate(
        result.model_dump() | {"selected": fast, "estimated_cost_usd": "0.0023"}
    )
    with pytest.raises(VerificationFailedError):
        case.router.check(forged, demo_request(), demo_principal())
    modified = RoutingCatalog(
        candidates=tuple(
            c.model_copy(update={"quality_score": Decimal("0.81")}) for c in case.catalog.candidates
        )
    )
    with pytest.raises(VerificationFailedError):
        build(modified).router.check(result, demo_request(), demo_principal())


@pytest.mark.parametrize(
    "changes",
    [
        {"tenant_id": "B"},
        {"roles": (Role.ANALYST,)},
        {"scopes": ()},
        {"policy_version": "old"},
    ],
)
def test_grant_manager_has_no_foreign_tenant_or_stale_policy_bypass(
    case: Case, changes: dict[str, object]
) -> None:
    manager = Principal.model_validate(demo_admin().model_dump() | changes)
    with pytest.raises(ForbiddenError):
        case.policy.set_grant(demo_grant(), manager)


def test_policy_grants_are_bounded_and_no_duplicate_is_silently_overwritten() -> None:
    with pytest.raises(InvalidInputError):
        InMemoryRoutingPolicy(version="synthetic-v1", grants=(demo_grant(), demo_grant()))
    grants = tuple(
        RoutingGrant.model_validate(demo_grant().model_dump() | {"task_type": f"t{i}"})
        for i in range(256)
    )
    policy = InMemoryRoutingPolicy(version="synthetic-v1", grants=grants)
    with pytest.raises(BudgetExceededError):
        policy.set_grant(demo_grant(), demo_admin())
    policy.set_grant(grants[0], demo_admin())
