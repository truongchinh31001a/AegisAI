"""Bounded repair with a scripted fake model and independent synthetic oracle."""

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from aegis.core.contracts import Principal, Usage
from aegis.core.dispatch import DispatchBudget, DispatchScope, SyntheticProviderBinding
from aegis.core.errors import AegisError
from aegis.core.json import canonical_json
from aegis.core.repair import SummaryRepairConfig
from aegis.core.routing import RoutingCatalog, RoutingGrant, routing_principal_hash
from aegis.core.verification import SummaryVerificationReference, verification_principal_hash
from aegis.evaluation.repair import BoundedSummaryRepair
from aegis.evaluation.verification import DeterministicSummaryVerifier
from aegis.gateway.dispatch_budget import LocalDispatchBudgetLedger
from aegis.llm.fake import FakeCompletion
from apps.adapters.fake_dispatch_provider import FakeDispatchProvider
from apps.adapters.summary_repair import FakeSummaryRepairAdapter
from apps.adapters.verification import InMemorySummaryReferenceSource
from apps.routing_smoke import demo_catalog
from apps.verification_smoke import demo_principal, demo_reference


@dataclass(frozen=True)
class RepairDemo:
    loop: BoundedSummaryRepair
    verifier: DeterministicSummaryVerifier
    adapter: FakeSummaryRepairAdapter
    source: InMemorySummaryReferenceSource
    reference: SummaryVerificationReference
    principal: Principal
    provider: FakeDispatchProvider
    ledger: LocalDispatchBudgetLedger


def build_demo(
    script: Sequence[FakeCompletion | AegisError],
    *,
    config: SummaryRepairConfig | None = None,
    budget: DispatchBudget | None = None,
) -> RepairDemo:
    original = demo_principal()
    principal = Principal.model_validate(
        original.model_dump()
        | {
            "scopes": (
                *original.scopes,
                "verification:repair",
                "routing:select",
                "routing:dispatch",
            )
        }
    )
    reference = demo_reference().model_copy(
        update={
            "principal_hash": verification_principal_hash(principal),
        }
    )
    source = InMemorySummaryReferenceSource(reference, principal)
    verifier = DeterministicSummaryVerifier(source)
    catalog = RoutingCatalog(
        candidates=tuple(
            c.model_copy(
                update={
                    "input_usd_per_million": Decimal("0.1"),
                    "output_usd_per_million": Decimal("0.2"),
                }
            )
            for c in demo_catalog().candidates
            if c.target.target_id == "local-standard"
        )
    )
    grant = RoutingGrant(
        tenant_id=principal.tenant_id,
        task_type="synthetic-summary-repair",
        roles=principal.roles,
        user_ids=(principal.user_id,),
        data_classes=("restricted",),
        allowed_targets=(catalog.candidates[0].target,),
        allow_cloud=False,
        allow_fake_dispatch=True,
    )
    provider = FakeDispatchProvider(
        SyntheticProviderBinding(
            target=catalog.candidates[0].target, token_bound=4096, cost_bound_usd=Decimal("0.003")
        ),
        script,
    )
    ledger = LocalDispatchBudgetLedger(
        DispatchScope(
            task_id=reference.scope.task_id,
            tenant_id=principal.tenant_id,
            principal_hash=routing_principal_hash(principal),
            policy_version=principal.policy_version,
            task_type="synthetic-summary-repair",
            data_class="restricted",
        ),
        budget
        if budget is not None
        else DispatchBudget(max_calls=4, max_tokens=16384, max_cost_usd=Decimal("0.012")),
    )
    adapter = FakeSummaryRepairAdapter(
        reference=reference,
        source=source,
        verifier=verifier,
        principal=principal,
        provider=provider,
        catalog=catalog,
        grant=grant,
        ledger=ledger,
    )
    return RepairDemo(
        BoundedSummaryRepair(verifier, adapter, config),
        verifier,
        adapter,
        source,
        reference,
        principal,
        provider,
        ledger,
    )


def measured_completion(text: str) -> FakeCompletion:
    return FakeCompletion(
        text=text,
        usage=Usage(
            llm_calls=1,
            tool_calls=0,
            input_tokens=200,
            output_tokens=400,
            total_tokens=600,
            cost_usd=Decimal("0.0002"),
        ),
    )


async def run_smoke() -> dict[str, object]:
    # The script is explicit fixture output, not an algorithm inferred from gold.
    # No oracle is exposed through repair request messages or a real model.
    expected = demo_reference().expected.model_dump_json()
    demo = build_demo([measured_completion(expected)])
    wrong = demo.reference.expected.model_dump(mode="json")
    wrong["summary"]["groups"][0]["amount_minor"] = 60001
    result = await demo.loop.run(demo.reference.scope, canonical_json(wrong), demo.principal)
    return {
        "mode": "offline-bounded-summary-repair",
        "state": result.state,
        "reason": result.reason,
        "checks": [r.status for r in result.reports],
        "repair_calls": len(demo.provider.requests),
        "charged": demo.ledger.snapshot.charged.model_dump(mode="json"),
        "pending_reservations": demo.ledger.snapshot.pending,
        "real_repair_provider": "PENDING",
        "production_auth_oracle": "PENDING",
        "task_publication": "NOT_IMPLEMENTED",
        "full_G5": "PENDING",
    }


def main() -> None:
    print(canonical_json(asyncio.run(run_smoke())))


if __name__ == "__main__":
    main()
