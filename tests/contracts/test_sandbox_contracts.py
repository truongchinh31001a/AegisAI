"""P4-01 contract invariants only; these are not isolation tests."""

from hashlib import sha256

import pytest
from pydantic import ValidationError

from aegis.core.errors import ErrorCode
from aegis.core.sandbox import ExecutionArtifact, ExecutionResult, ExecutionSpec, SandboxLimits
from aegis.sandbox.fake import FakeArtifact, FakeExecution, FakeSandboxConfig
from apps.sandbox_smoke import demo_spec


@pytest.mark.parametrize(
    "changes",
    [
        {"timeout_seconds": 0},
        {"timeout_seconds": 30.01},
        {"timeout_seconds": float("nan")},
        {"timeout_seconds": float("inf")},
        {"timeout_seconds": True},
        {"cpu_seconds": 0},
        {"cpu_seconds": 31},
        {"memory_bytes": 0},
        {"memory_bytes": 536_870_913},
        {"max_processes": 0},
        {"max_processes": 17},
        {"max_code_bytes": 0},
        {"max_code_bytes": 65_537},
        {"max_input_bytes": 1},
        {"max_input_bytes": 4_194_305},
        {"max_stdout_bytes": -1},
        {"max_stdout_bytes": 65_537},
        {"max_stderr_bytes": 65_537},
        {"max_artifacts": 17},
        {"max_artifact_bytes": -1},
        {"max_total_artifact_bytes": 4_194_305},
        {"max_processes": "4"},
        {"extra": 1},
    ],
)
def test_limits_reject_invalid_or_unbounded_configuration(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        SandboxLimits.model_validate(changes)


@pytest.mark.parametrize(
    "changes",
    [
        {"code": ""},
        {"code": "x" * 65_537},
        {"code": 12},
        {"network_enabled": True},
        {"network_enabled": 0},
        {"language": "shell"},
        {"tenant_id": ""},
        {"policy_version": "two words"},
        {"host_path": "/etc"},
    ],
)
def test_execution_spec_rejects_unsafe_shapes(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ExecutionSpec.model_validate(demo_spec().model_dump() | changes)


@pytest.mark.parametrize(
    "path",
    [
        "../secret",
        "a/../b",
        "a/./b",
        "/tmp/x",
        "C:/tmp/x",
        "C:relative",
        "a\\b",
        "//server/share",
        "a//b",
        "a/",
        ".hidden",
        "a.",
        "a ",
        "a\x00b",
        "a:b",
        "CON",
        "aux.txt",
        "reports/LPT1.csv",
        "a/COM9.log",
        "x" * 241,
    ],
)
def test_artifact_names_reject_nonportable_or_traversal_paths(path: str) -> None:
    with pytest.raises(ValidationError):
        FakeArtifact(path=path, content="fixture")


def successful_result() -> dict[str, object]:
    return {
        "execution_id": "e",
        "task_id": "t",
        "tenant_id": "A",
        "snapshot_id": "S1",
        "policy_version": "v1",
        "request_checksum": "a" * 64,
        "status": "SUCCEEDED",
        "reason": "COMPLETED",
        "exit_code": 0,
    }


@pytest.mark.parametrize(
    "changes",
    [
        {"exit_code": None},
        {"exit_code": 1},
        {"reason": "DEADLINE"},
        {"error_code": ErrorCode.INTERNAL_ERROR},
        {"output_truncated": True},
        {"output_truncated": 0},
        {"backend": "docker"},
        {"status": "TIMED_OUT", "reason": "DEADLINE", "error_code": ErrorCode.TIMEOUT},
        {"status": "FAILED", "reason": "NONZERO_EXIT", "error_code": ErrorCode.INTERNAL_ERROR},
        {"status": "FAILED", "reason": "EXECUTOR_ERROR", "error_code": ErrorCode.INTERNAL_ERROR},
        {
            "status": "LIMIT_EXCEEDED",
            "reason": "COMPLETED",
            "error_code": ErrorCode.BUDGET_EXCEEDED,
        },
        {"stdout": "😀" * 16_385},
    ],
)
def test_result_rejects_contradictory_outcomes(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ExecutionResult.model_validate(successful_result() | changes)


def artifact() -> ExecutionArtifact:
    return ExecutionArtifact(
        id="artifact",
        tenant_id="A",
        task_id="t",
        path_ref="reports/a.txt",
        mime_type="text/plain",
        content="hello",
        size_bytes=5,
        checksum=sha256(b"hello").hexdigest(),
    )


@pytest.mark.parametrize(
    "changes",
    [{"checksum": "b" * 64}, {"size_bytes": 4}, {"path_ref": "../x"}, {"content": "changed"}],
)
def test_artifact_metadata_must_match_content(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ExecutionArtifact.model_validate(artifact().model_dump() | changes)


@pytest.mark.parametrize("kind", ["duplicate", "tenant", "task", "failed"])
def test_result_does_not_accept_wrong_scope_or_failed_artifacts(kind: str) -> None:
    data = successful_result()
    item = artifact()
    if kind in {"tenant", "task"}:
        item = item.model_copy(update={f"{kind}_id": "other"})
    data["artifacts"] = (item, item) if kind == "duplicate" else (item,)
    if kind == "failed":
        data.update(
            status="FAILED", reason="NONZERO_EXIT", exit_code=1, error_code=ErrorCode.INTERNAL_ERROR
        )
    with pytest.raises(ValidationError):
        ExecutionResult.model_validate(data)


@pytest.mark.parametrize(
    "changes",
    [
        {"max_concurrent_runs": 0},
        {"max_concurrent_runs": 9},
        {"max_events": 0},
        {"max_events": 129},
        {"max_script_entries": 129},
        {"max_script_bytes": 8_388_609},
    ],
)
def test_fake_configuration_is_bounded(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        FakeSandboxConfig.model_validate(changes)


@pytest.mark.parametrize(
    "changes",
    [
        {"delay_seconds": -1},
        {"delay_seconds": 61},
        {"simulated_cpu_seconds": float("inf")},
        {"simulated_memory_bytes": -1},
        {"simulated_processes": True},
    ],
)
def test_scripted_observations_validate(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        FakeExecution.model_validate(changes)


def test_valid_limits_and_metadata_round_trip_without_publishing_files() -> None:
    assert SandboxLimits().timeout_seconds == 30
    result = ExecutionResult.model_validate(successful_result() | {"artifacts": (artifact(),)})
    assert ExecutionResult.model_validate_json(result.model_dump_json()) == result
    assert "hello" not in repr(result) and "print" not in repr(demo_spec())
