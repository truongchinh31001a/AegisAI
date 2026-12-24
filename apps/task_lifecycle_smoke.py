"""Scoped in-memory metadata lifecycle with actual deterministic summary checks."""

import asyncio
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256

from pydantic import JsonValue

from aegis.core.contracts import Budget, Principal, TaskRequest
from aegis.core.json import canonical_json
from aegis.core.prompts import PromptDefinition
from aegis.core.task_lifecycle import (
    LifecycleCommand,
    LifecycleLimits,
    LifecycleModelPin,
    TaskKey,
    TaskManifest,
    lifecycle_digest,
    lifecycle_principal_hash,
)
from aegis.core.verification import SummaryCandidate, SummaryVerificationReference
from aegis.harness.task_lifecycle import TaskLifecycle
from aegis.harness.task_store import InMemoryTaskRepository
from aegis.prompts import PromptRegistry
from apps.adapters.task_lifecycle import SummaryTaskCompletionVerifier, SyntheticTaskLifecyclePolicy
from apps.adapters.verification import InMemorySummaryReferenceSource
from apps.verification_smoke import demo_principal, demo_reference


@dataclass(frozen=True)
class LifecycleDemo:
    lifecycle: TaskLifecycle
    repository: InMemoryTaskRepository
    policy: SyntheticTaskLifecyclePolicy
    verifier: SummaryTaskCompletionVerifier
    source: InMemorySummaryReferenceSource
    reference: SummaryVerificationReference
    manifest: TaskManifest
    principal: Principal


def build_demo(*, limits: LifecycleLimits | None = None) -> LifecycleDemo:
    original = demo_principal()
    principal = Principal.model_validate(
        original.model_dump()
        | {
            "scopes": (
                *original.scopes,
                "task:submit",
                "task:read",
                "task:advance",
                "task:cancel",
                "task:complete",
            )
        }
    )
    reference = demo_reference().model_copy(
        update={"principal_hash": lifecycle_principal_hash(principal)}
    )
    source = InMemorySummaryReferenceSource(reference, principal)
    registry = PromptRegistry()
    prompt = registry.register(
        PromptDefinition(
            prompt_id="synthetic-summary-lifecycle",
            version="v1",
            instructions=("Return only a structured synthetic summary. Never claim verification.",),
            user_template="${question}",
            input_schema={
                "type": "object",
                "properties": {"question": {"type": "string"}},
                "required": ["question"],
                "additionalProperties": False,
            },
            output_schema=SummaryCandidate.model_json_schema(),
        )
    )
    manifest = TaskManifest(
        task=TaskRequest(
            task_id=reference.scope.task_id,
            tenant_id=principal.tenant_id,
            user_id=principal.user_id,
            task_type="synthetic-summary",
            snapshot_id="S1",
            input={"question": "Summarize the pinned synthetic currency totals."},
            budget=Budget(max_llm_calls=0, max_tool_calls=0, max_tokens=0, max_cost_usd=Decimal(0)),
        ),
        prompt=prompt,
        model=LifecycleModelPin(provider="fake", model="metadata-only", revision="v1"),
        config_hash=sha256(
            canonical_json(
                {
                    "limits": (limits or LifecycleLimits()).model_dump(mode="json"),
                    "reference_hash": lifecycle_digest(reference),
                    "verifier": SummaryTaskCompletionVerifier.VERSION,
                }
            ).encode()
        ).hexdigest(),
        snapshot_checksum=reference.scope.provenance.data_checksum,
        verifier_version=SummaryTaskCompletionVerifier.VERSION,
    )
    key = TaskKey(
        tenant_id=principal.tenant_id, user_id=principal.user_id, task_id=manifest.task.task_id
    )
    repository = InMemoryTaskRepository(limits)
    policy = SyntheticTaskLifecyclePolicy(key, policy_version=principal.policy_version)
    verifier = SummaryTaskCompletionVerifier(manifest, reference, source)
    return LifecycleDemo(
        TaskLifecycle(repository, policy, verifier),
        repository,
        policy,
        verifier,
        source,
        reference,
        manifest,
        principal,
    )


async def run_smoke() -> dict[str, JsonValue]:
    demo = build_demo()
    record = await demo.lifecycle.submit(demo.manifest, demo.principal)
    for kind in ("STARTED", "VERIFYING"):
        record = await demo.lifecycle.advance(
            record.key.task_id,
            LifecycleCommand.model_validate({"kind": kind, "expected_revision": record.revision}),
            demo.principal,
        )
    record = await demo.lifecycle.complete(
        record.key.task_id,
        record.revision,
        demo.reference.expected.model_dump(mode="json"),
        demo.principal,
    )
    saved = await demo.lifecycle.read(record.key.task_id, demo.principal)
    return {
        "mode": "offline-task-lifecycle",
        "state": record.state,
        "revision": record.revision,
        "states": [event.state for event in record.events],
        "verified_result_retained": saved == record,
        "repository": "bounded-in-memory-cas",
        "provider_calls": 0,
        "tool_calls": 0,
        "runtime_executions": 0,
        "worker_lease_checkpoint_recovery": "PENDING",
        "retry_approval": "PENDING",
        "production_auth": "PENDING",
        "full_G5": "PENDING",
    }


def main() -> None:
    print(canonical_json(asyncio.run(run_smoke())))


if __name__ == "__main__":
    main()
