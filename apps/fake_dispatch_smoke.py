"""Explicit synthetic routed dispatch/fallback; never opens a real provider client."""

import asyncio
from decimal import Decimal

from aegis.core.contracts import Principal, Usage
from aegis.core.dispatch import (
    DispatchBudget,
    DispatchRequest,
    DispatchScope,
    SyntheticProviderBinding,
    dispatch_input_digest,
)
from aegis.core.errors import ProviderUnavailableError
from aegis.core.json import canonical_json
from aegis.core.llm import ModelMessage
from aegis.core.routing import RoutingGrant, RoutingRequest, routing_principal_hash
from aegis.gateway.dispatch_budget import LocalDispatchBudgetLedger
from aegis.gateway.fake_dispatch import BoundedFakeDispatcher
from aegis.gateway.routing_policy import InMemoryRoutingPolicy
from aegis.llm.fake import FakeCompletion
from apps.adapters.fake_dispatch_provider import FakeDispatchProvider
from apps.routing_smoke import demo_catalog, demo_grant
from apps.routing_smoke import demo_principal as routing_principal
from apps.routing_smoke import demo_request as routing_request


def demo_principal() -> Principal:
    original = routing_principal()
    return Principal.model_validate(
        original.model_dump() | {"scopes": (*original.scopes, "routing:dispatch")}
    )


def demo_intent() -> DispatchRequest:
    messages = (ModelMessage(role="user", content="Synthetic restricted summary input"),)
    routing = RoutingRequest.model_validate(
        routing_request().model_dump()
        | {
            "input_digest": dispatch_input_digest(messages, "text", 100),
            "remaining_tokens": 2200,
            "remaining_cost_usd": Decimal("0.006"),
        }
    )
    return DispatchRequest(task_id="fake-task", routing=routing, messages=messages)


def demo_scope(principal: Principal | None = None) -> DispatchScope:
    p = demo_principal() if principal is None else principal
    req = demo_intent()
    return DispatchScope(
        task_id=req.task_id,
        tenant_id=p.tenant_id,
        principal_hash=routing_principal_hash(p),
        policy_version=p.policy_version,
        task_type=req.routing.task_type,
        data_class=req.routing.data_class,
    )


def demo_budget() -> DispatchBudget:
    return DispatchBudget(max_calls=2, max_tokens=2200, max_cost_usd=Decimal("0.006"))


def demo_dispatch_grant() -> RoutingGrant:
    return RoutingGrant.model_validate(demo_grant().model_dump() | {"allow_fake_dispatch": True})


async def run_smoke() -> dict[str, object]:
    catalog, principal, intent = demo_catalog(), demo_principal(), demo_intent()
    policy = InMemoryRoutingPolicy(version="synthetic-v1", grants=(demo_dispatch_grant(),))
    first = Usage(
        llm_calls=1,
        tool_calls=0,
        input_tokens=50,
        output_tokens=10,
        total_tokens=60,
        cost_usd=Decimal("0.0001"),
    )
    second = Usage(
        llm_calls=1,
        tool_calls=0,
        input_tokens=100,
        output_tokens=20,
        total_tokens=120,
        cost_usd=Decimal("0.0002"),
    )
    providers = {
        candidate.target.target_id: FakeDispatchProvider(
            SyntheticProviderBinding(
                target=candidate.target, token_bound=1100, cost_bound_usd=Decimal("0.003")
            ),
            [ProviderUnavailableError(retryable=True, usage=first)]
            if candidate.target.target_id == "local-standard"
            else [FakeCompletion(text="Synthetic result", usage=second)],
        )
        for candidate in catalog.candidates
    }
    ledger = LocalDispatchBudgetLedger(demo_scope(), demo_budget())
    dispatcher = BoundedFakeDispatcher(catalog, policy=policy, providers=providers)
    result = await dispatcher.generate(intent, principal, ledger)
    return {
        "mode": "offline-bounded-fake-dispatch",
        "execution": result.execution,
        "targets": [a.target.target_id for a in result.attempts],
        "provider_calls": {name: len(provider.requests) for name, provider in providers.items()},
        "usage": result.response.usage.model_dump(mode="json"),
        "charged": ledger.snapshot.charged.model_dump(mode="json"),
        "pending_reservations": ledger.snapshot.pending,
        "reservation_backend": "local-in-memory",
        "real_provider": "PENDING",
        "production_auth_data_policy": "PENDING",
        "durable_distributed_budget": "PENDING",
        "G4_benchmark": "PENDING",
        "real_runtime_isolation": "PENDING",
    }


def main() -> None:
    print(canonical_json(asyncio.run(run_smoke())))


if __name__ == "__main__":
    main()
