"""GAT-05 metadata contracts; selection is never dispatch or budget reservation."""

from decimal import Context, Decimal, localcontext

import pytest
from pydantic import ValidationError

from aegis.core.contracts import Principal
from aegis.core.routing import (
    RoutingAuthorization,
    RoutingCandidate,
    RoutingCatalog,
    RoutingDecision,
    RoutingGrant,
    RoutingRequest,
    RoutingTarget,
    estimated_route_cost,
    routing_hash,
    routing_principal_hash,
)
from apps.routing_smoke import demo_catalog, demo_grant, demo_principal, demo_request


@pytest.mark.parametrize(
    "update",
    [
        {"data_class": "auto"},
        {"input_digest": "raw-input"},
        {"output_mode": "execute"},
        {"input_token_bound": 0},
        {"max_output_tokens": True},
        {"remaining_llm_calls": True},
        {"remaining_tokens": -1},
        {"remaining_cost_usd": "NaN"},
        {"min_quality_score": "1.01"},
        {"max_estimated_latency_ms": 0},
        {"reservation": "already-spent"},
    ],
)
def test_request_rejects_missing_classification_estimates_and_forged_budget_metadata(
    update: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        RoutingRequest.model_validate(demo_request().model_dump() | update)


@pytest.mark.parametrize(
    "update",
    [
        {"quality_score": "NaN"},
        {"estimated_latency_ms": True},
        {"input_usd_per_million": "-1"},
        {"output_usd_per_million": "Infinity"},
        {"input_usd_per_million": "0.0000000000001"},
    ],
)
def test_estimates_are_finite_nonnegative_bounded_configuration(update: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        RoutingCandidate.model_validate(demo_catalog().candidates[0].model_dump() | update)


def test_unknown_estimates_stay_unknown_and_decimal_cost_does_not_use_ambient_precision() -> None:
    model = next(c for c in demo_catalog().candidates if c.target.target_id == "local-standard")
    unknown = RoutingCandidate(target=model.target)
    assert unknown.quality_score is None and unknown.estimated_latency_ms is None
    assert estimated_route_cost(unknown, demo_request()) is None
    with localcontext(Context(prec=1)):
        assert estimated_route_cost(model, demo_request()) == Decimal("0.0012")


def test_catalog_and_grant_reject_duplicate_ids_and_over_capacity() -> None:
    c = demo_catalog().candidates[0]
    with pytest.raises(ValidationError):
        RoutingCatalog(candidates=(c, c))
    with pytest.raises(ValidationError):
        RoutingGrant.model_validate(
            demo_grant().model_dump() | {"allowed_targets": (c.target, c.target)}
        )
    many = tuple(
        c.model_copy(update={"target": c.target.model_copy(update={"target_id": f"t{i}"})})
        for i in range(65)
    )
    with pytest.raises(ValidationError):
        RoutingCatalog(candidates=many)
    with pytest.raises(ValidationError):
        RoutingTarget.model_validate(c.target.model_dump() | {"max_output_tokens": 8192})


def test_cloud_permission_is_explicit_and_target_pin_has_no_endpoint_or_secret_fields() -> None:
    with pytest.raises(ValidationError):
        RoutingGrant.model_validate(demo_grant().model_dump() | {"allow_cloud": 1})
    target = demo_catalog().candidates[0].target
    for update in [
        {"residency": "unknown"},
        {"api_key": "not-a-real-secret"},
        {"output_modes": ()},
    ]:
        with pytest.raises(ValidationError):
            RoutingTarget.model_validate(target.model_dump() | update)


def test_catalog_and_permission_ordering_hashes_are_canonical() -> None:
    catalog = demo_catalog()
    reverse = RoutingCatalog(candidates=tuple(reversed(catalog.candidates)))
    assert routing_hash(catalog) == routing_hash(reverse)
    p = demo_principal()
    reordered = Principal.model_validate(
        p.model_dump() | {"roles": (*p.roles, *p.roles), "scopes": (*p.scopes, *p.scopes)}
    )
    assert routing_principal_hash(p) == routing_principal_hash(reordered)


def selection() -> RoutingDecision:
    req, catalog, p = demo_request(), demo_catalog(), demo_principal()
    candidate = next(c for c in catalog.candidates if c.target.target_id == "local-standard")
    auth = RoutingAuthorization(
        tenant_id=p.tenant_id,
        principal_hash=routing_principal_hash(p),
        request_hash=routing_hash(req),
        catalog_hash=routing_hash(catalog),
        policy_version=p.policy_version,
        revision=0,
        allowed_target_ids=(candidate.target.target_id,),
    )
    return RoutingDecision(
        status="SELECTED",
        reason="LOWEST_ESTIMATED_COST",
        request=req,
        authorization=auth,
        selected=candidate,
        estimated_cost_usd=Decimal("0.0012"),
    )


@pytest.mark.parametrize(
    "update",
    [
        {"dispatch": "enabled"},
        {"estimated_cost_usd": "0"},
        {"status": "NO_ROUTE"},
        {"selected": None},
        {"reason": "BUDGET_UNAVAILABLE"},
    ],
)
def test_decision_cannot_enable_dispatch_or_misstate_selection(update: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        RoutingDecision.model_validate(selection().model_dump() | update)


def test_decision_revalidates_data_policy_and_budget_even_with_valid_looking_auth() -> None:
    original = selection()
    cloud = next(c for c in demo_catalog().candidates if c.target.residency == "cloud")
    auth = original.authorization.model_copy(
        update={"allowed_target_ids": (cloud.target.target_id,)}
    )
    with pytest.raises(ValidationError):
        RoutingDecision.model_validate(
            original.model_dump()
            | {"selected": cloud, "authorization": auth, "estimated_cost_usd": "0"}
        )
    for request in [
        original.request.model_copy(update={"remaining_cost_usd": Decimal(0)}),
        original.request.model_copy(update={"remaining_llm_calls": 0}),
    ]:
        auth = original.authorization.model_copy(update={"request_hash": routing_hash(request)})
        with pytest.raises(ValidationError):
            RoutingDecision.model_validate(
                original.model_dump() | {"request": request, "authorization": auth}
            )


def test_no_route_has_no_selection_estimate_or_implicit_dispatch() -> None:
    original = selection()
    result = RoutingDecision.model_validate(
        original.model_dump()
        | {
            "status": "NO_ROUTE",
            "reason": "NO_ALLOWED_TARGET",
            "selected": None,
            "estimated_cost_usd": None,
        }
    )
    assert result.dispatch == "disabled" and result.estimated_cost_usd is None
