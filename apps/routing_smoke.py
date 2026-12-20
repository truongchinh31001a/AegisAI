"""Synthetic routing metadata only: no provider creation or network/dispatch calls."""

import asyncio
from decimal import Decimal
from hashlib import sha256
from typing import Literal

from aegis.core.contracts import Principal, Role
from aegis.core.errors import ForbiddenError
from aegis.core.json import canonical_json
from aegis.core.routing import (
    RoutingCandidate,
    RoutingCatalog,
    RoutingGrant,
    RoutingRequest,
    RoutingTarget,
)
from aegis.gateway.router import PolicyFirstModelRouter
from aegis.gateway.routing_policy import InMemoryRoutingPolicy


def demo_principal() -> Principal:
    return Principal(
        user_id="analyst",
        tenant_id="A",
        roles=(Role.ANALYST,),
        scopes=("routing:select",),
        policy_version="synthetic-v1",
    )


def demo_admin() -> Principal:
    return Principal(
        user_id="admin",
        tenant_id="A",
        roles=(Role.ADMIN,),
        scopes=("routing:manage_grants",),
        policy_version="synthetic-v1",
    )


def demo_catalog() -> RoutingCatalog:
    # Every score/rate/latency is an explicit synthetic test configuration.
    settings: tuple[tuple[str, Literal["local", "cloud"], str, int, str, str], ...] = (
        ("local-standard", "local", "0.80", 300, "1", "2"),
        ("local-fast", "local", "0.90", 100, "2", "3"),
        ("cloud-cheap", "cloud", "0.99", 50, "0", "0"),
    )
    return RoutingCatalog(
        candidates=tuple(
            RoutingCandidate(
                target=RoutingTarget(
                    target_id=target_id,
                    provider="fake",
                    model=target_id,
                    revision="v1",
                    residency=residency,
                    output_modes=("text", "action"),
                    context_window_tokens=4096,
                    max_output_tokens=1024,
                ),
                quality_score=Decimal(score),
                estimated_latency_ms=latency,
                input_usd_per_million=Decimal(input_rate),
                output_usd_per_million=Decimal(output_rate),
            )
            for target_id, residency, score, latency, input_rate, output_rate in settings
        )
    )


def demo_request() -> RoutingRequest:
    return RoutingRequest(
        task_type="synthetic-summary",
        input_digest=sha256(b"Synthetic input").hexdigest(),
        data_class="restricted",
        input_token_bound=1000,
        max_output_tokens=100,
        min_quality_score=Decimal("0.75"),
        max_estimated_latency_ms=500,
        remaining_llm_calls=2,
        remaining_tokens=1100,
        remaining_cost_usd=Decimal("0.01"),
    )


def demo_grant(catalog: RoutingCatalog | None = None) -> RoutingGrant:
    catalog = demo_catalog() if catalog is None else catalog
    return RoutingGrant(
        tenant_id="A",
        task_type="synthetic-summary",
        roles=(Role.ANALYST,),
        user_ids=("analyst",),
        data_classes=("public", "internal", "restricted"),
        allowed_targets=tuple(c.target for c in catalog.candidates),
        allow_cloud=True,
    )


async def run_smoke() -> dict[str, object]:
    catalog, request, principal = demo_catalog(), demo_request(), demo_principal()
    policy = InMemoryRoutingPolicy(version="synthetic-v1", grants=(demo_grant(catalog),))
    router = PolicyFirstModelRouter(catalog, policy=policy)
    selected = await router.select(request, principal)
    router.check(selected, request, principal)
    public = await router.select(
        RoutingRequest.model_validate(request.model_dump() | {"data_class": "public"}), principal
    )
    poor_budget = await router.select(
        RoutingRequest.model_validate(request.model_dump() | {"remaining_cost_usd": Decimal(0)}),
        principal,
    )
    policy.set_grant(
        RoutingGrant.model_validate(demo_grant(catalog).model_dump() | {"allowed_targets": ()}),
        demo_admin(),
    )
    revoked = await router.select(request, principal)
    policy.set_grant(demo_grant(catalog), demo_admin())
    stale_denied = False
    try:
        router.check(selected, request, principal)
    except ForbiddenError:
        stale_denied = True
    return {
        "mode": "offline-policy-first-routing",
        "dispatch": selected.dispatch,
        "restricted_selected": selected.selected.target.target_id if selected.selected else None,
        "public_selected": public.selected.target.target_id if public.selected else None,
        "estimated_cost_usd": str(selected.estimated_cost_usd),
        "insufficient_budget": poor_budget.reason,
        "revoked": revoked.reason,
        "regrant_stale_selection_denied": stale_denied,
        "provider_calls": 0,
        "estimates": "SYNTHETIC_CONFIG",
        "reservation": "NOT_IMPLEMENTED",
        "fallback_dispatch": "NOT_IMPLEMENTED",
        "live_provider": "PENDING",
        "production_auth_data_policy": "PENDING",
        "G4_benchmark": "PENDING",
        "real_runtime_isolation": "PENDING",
    }


def main() -> None:
    print(canonical_json(asyncio.run(run_smoke())))


if __name__ == "__main__":
    main()
