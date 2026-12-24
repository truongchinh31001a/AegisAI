"""Offline durable metadata handoff in a temporary local SQLite store."""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import JsonValue

from aegis.core.task_lifecycle import LifecycleCommand
from aegis.harness.task_lifecycle import TaskLifecycle
from apps.adapters.task_store_sqlite import SQLiteTaskRepository
from apps.task_lifecycle_smoke import build_demo


async def run_smoke() -> dict[str, JsonValue]:
    demo = build_demo()
    with TemporaryDirectory(prefix="aegis-task-store-") as directory:
        path = Path(directory) / "tasks.sqlite"
        repository = SQLiteTaskRepository(path, create=True)
        store_id = repository.store_id
        lifecycle = TaskLifecycle(repository, demo.policy, demo.verifier)
        record = await lifecycle.submit(demo.manifest, demo.principal)
        for kind in ("STARTED", "VERIFYING"):
            record = await lifecycle.advance(
                record.key.task_id,
                LifecycleCommand.model_validate(
                    {"kind": kind, "expected_revision": record.revision}
                ),
                demo.principal,
            )
        record = await lifecycle.complete(
            record.key.task_id,
            record.revision,
            demo.reference.expected.model_dump(mode="json"),
            demo.principal,
        )
        repository.close()
        reopened = SQLiteTaskRepository(path, expected_store_id=store_id)
        try:
            current = TaskLifecycle(reopened, demo.policy, demo.verifier)
            saved = await current.read(record.key.task_id, demo.principal)
        finally:
            reopened.close()
    return {
        "mode": "offline-durable-task-metadata",
        "state": saved.state,
        "revision": saved.revision,
        "reopened_verified_result": saved == record,
        "provider_calls": 0,
        "tool_calls": 0,
        "runtime_executions": 0,
        "worker_lease_checkpoint_resume": "PENDING",
        "production_postgresql_auth": "PENDING",
        "full_G5": "PENDING",
    }


if __name__ == "__main__":
    print(json.dumps(asyncio.run(run_smoke()), indent=2))
