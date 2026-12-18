"""Explicit offline fake sandbox composition; never executes submitted Python."""

import asyncio

from pydantic import JsonValue

from aegis.core.contracts import Principal, Role
from aegis.core.json import canonical_json
from aegis.core.sandbox import ExecutionSpec
from aegis.sandbox.fake import FakeArtifact, FakeExecution, FakeSandboxExecutor
from aegis.sandbox.policy import FakeSandboxGrant, FakeSandboxPolicy


def demo_principal() -> Principal:
    return Principal(
        user_id="synthetic-analyst",
        tenant_id="A",
        roles=(Role.ANALYST,),
        scopes=("sandbox:run",),
        policy_version="sandbox-demo-v1",
    )


def demo_spec() -> ExecutionSpec:
    return ExecutionSpec(
        execution_id="synthetic-execution",
        task_id="synthetic-task",
        user_id="synthetic-analyst",
        tenant_id="A",
        snapshot_id="S1",
        policy_version="sandbox-demo-v1",
        code="print(sum([1, 2, 3]))",
    )


def demo_policy() -> FakeSandboxPolicy:
    return FakeSandboxPolicy(
        policy_version="sandbox-demo-v1",
        grants=(
            FakeSandboxGrant(
                tenant_id="A",
                user_id="synthetic-analyst",
                task_id="synthetic-task",
                snapshot_id="S1",
            ),
        ),
    )


async def run_smoke() -> dict[str, JsonValue]:
    executor = FakeSandboxExecutor(
        (
            FakeExecution(
                stdout="6\n",
                artifacts=(FakeArtifact(path="reports/summary.txt", content="synthetic total=6"),),
            ),
        ),
        policy=demo_policy(),
    )
    result = await executor.run(demo_spec(), (), demo_principal())
    return {
        "mode": "synthetic-offline",
        "backend": result.backend,
        "code_executed": False,
        "isolation_verified": False,
        "status": result.status,
        "reason": result.reason,
        "artifact_count": len(result.artifacts),
        "active_runs": executor.active_runs,
        "request_checksum": result.request_checksum,
    }


def main() -> None:
    print(canonical_json(asyncio.run(run_smoke())))


if __name__ == "__main__":
    main()
