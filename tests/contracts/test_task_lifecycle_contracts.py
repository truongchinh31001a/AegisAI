"""HAR-01: lifecycle vocabulary, fixed pins, contiguous history and verifier gating."""

import pytest
import pytest_asyncio
from pydantic import ValidationError

from aegis.core.contracts import TaskState
from aegis.core.task_lifecycle import (
    LifecycleCommand,
    LifecycleEvent,
    LifecycleLimits,
    TaskManifest,
    TaskRecord,
    lifecycle_target,
)
from apps.task_lifecycle_smoke import build_demo


@pytest.mark.parametrize(
    "previous,kind,target",
    [
        (None, "SUBMITTED", "QUEUED"),
        ("QUEUED", "STARTED", "RUNNING"),
        ("RUNNING", "VERIFYING", "VERIFYING"),
        ("VERIFYING", "VERIFIED", "SUCCEEDED"),
        ("VERIFYING", "INCOMPLETE", "PARTIAL"),
        ("VERIFYING", "VERIFICATION_FAILED", "FAILED"),
        ("RUNNING", "STOPPED", "PARTIAL"),
        ("VERIFYING", "STOPPED", "PARTIAL"),
        *(
            (state, kind, target)
            for state in ("QUEUED", "RUNNING", "VERIFYING")
            for kind, target in (
                ("CANCELLED", "CANCELLED"),
                ("FAILED", "FAILED"),
                ("BUDGET_EXCEEDED", "BUDGET_EXCEEDED"),
            )
        ),
    ],
)
def test_supported_metadata_lifecycle(previous: str | None, kind: str, target: str) -> None:
    assert lifecycle_target(TaskState(previous) if previous else None, kind) == target


@pytest.mark.parametrize(
    "previous,kind",
    [
        ("QUEUED", "VERIFIED"),
        ("RUNNING", "VERIFIED"),
        ("QUEUED", "VERIFYING"),
        ("RUNNING", "STARTED"),
        ("SUCCEEDED", "CANCELLED"),
        ("CANCELLED", "STARTED"),
        ("FAILED", "STARTED"),
        ("PARTIAL", "STARTED"),
        ("BUDGET_EXCEEDED", "STARTED"),
        ("WAITING_APPROVAL", "STARTED"),
        ("RETRY_PENDING", "STARTED"),
    ],
)
def test_terminal_and_unimplemented_resume_paths_are_rejected(previous: str, kind: str) -> None:
    with pytest.raises(ValueError):
        lifecycle_target(TaskState(previous), kind)


@pytest.mark.parametrize(
    "field,value",
    [
        ("max_records", 0),
        ("max_records", True),
        ("max_records", 1025),
        ("max_events", 1),
        ("max_events", 65),
        ("max_manifest_chars", 0),
        ("max_candidate_chars", 131073),
        ("operation_timeout_seconds", 0),
        ("operation_timeout_seconds", float("nan")),
        ("operation_timeout_seconds", 181),
    ],
)
def test_limits_reject_invalid_bounds(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        LifecycleLimits.model_validate({field: value})


@pytest.mark.parametrize(
    "payload",
    [
        {"kind": "VERIFIED", "expected_revision": 2},
        {"kind": "SUCCEEDED", "expected_revision": 2},
        {"kind": "WAITING_APPROVAL", "expected_revision": 1},
        {"kind": "RETRY_PENDING", "expected_revision": 1},
        {"kind": "STARTED", "expected_revision": True},
        {"kind": "STARTED", "expected_revision": -1},
        {"kind": "FAILED", "expected_revision": 0},
        {"kind": "STARTED", "expected_revision": 0, "error_code": "INTERNAL_ERROR"},
        {"kind": "FAILED", "expected_revision": 0, "error_code": "BUDGET_EXCEEDED"},
    ],
)
def test_public_commands_cannot_self_verify_or_skip_failure_metadata(payload: dict) -> None:
    with pytest.raises(ValidationError):
        LifecycleCommand.model_validate(payload)


def test_manifest_requires_snapshot_and_valid_model_prompt_pins() -> None:
    payload = build_demo().manifest.model_dump()
    payload["task"]["snapshot_id"] = None
    with pytest.raises(ValidationError):
        TaskManifest.model_validate(payload)


@pytest_asyncio.fixture
async def completed() -> TaskRecord:
    c = build_demo()
    record = await c.lifecycle.submit(c.manifest, c.principal)
    for kind in ("STARTED", "VERIFYING"):
        record = await c.lifecycle.advance(
            record.key.task_id,
            LifecycleCommand.model_validate({"kind": kind, "expected_revision": record.revision}),
            c.principal,
        )
    return await c.lifecycle.complete(
        record.key.task_id,
        record.revision,
        c.reference.expected.model_dump(mode="json"),
        c.principal,
    )


@pytest.mark.parametrize(
    "mutation",
    [
        "revision",
        "sequence",
        "previous",
        "state",
        "error",
        "manifest",
        "actor",
        "proof",
        "result",
        "version",
    ],
)
def test_record_reader_rejects_forged_or_incoherent_success(
    completed: TaskRecord, mutation: str
) -> None:
    payload = completed.model_dump()
    if mutation == "revision":
        payload["revision"] = 2
    elif mutation == "sequence":
        payload["events"][1]["sequence"] = 3
    elif mutation == "previous":
        payload["events"][1]["previous"] = "VERIFYING"
    elif mutation == "state":
        payload["state"] = "CANCELLED"
    elif mutation == "error":
        payload["events"][-1]["error_code"] = "INTERNAL_ERROR"
    elif mutation == "manifest":
        payload["manifest"]["model"]["revision"] = "changed"
    elif mutation == "actor":
        payload["events"][-1]["actor_hash"] = "0" * 64
    elif mutation == "proof":
        payload["verification"] = None
    elif mutation == "result":
        payload["result"] = {"claimed": "not verified"}
    else:
        payload["verification"]["verifier_version"] = "other-verifier"
    with pytest.raises(ValidationError):
        TaskRecord.model_validate(payload)


def test_roundtrip_and_event_payload_excludes_untrusted_content(completed: TaskRecord) -> None:
    assert TaskRecord.model_validate_json(completed.model_dump_json()) == completed
    assert set(LifecycleEvent.model_fields) == {
        "sequence",
        "previous",
        "state",
        "kind",
        "actor_hash",
        "error_code",
    }
