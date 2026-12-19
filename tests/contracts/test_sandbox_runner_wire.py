"""P4-04 framed serialization only; no Python code is interpreted or executed."""

import ast
from hashlib import sha256
from pathlib import Path

import pytest
from pydantic import ValidationError

from aegis.core.errors import BudgetExceededError, VerificationFailedError
from aegis.core.json import canonical_json
from aegis.core.mcp import MCPDataRef, MCPResolvedData, MCPToolPin
from aegis.core.sandbox import ExecutionArtifact, ExecutionSpec
from aegis.core.sandbox_launcher import SandboxLaunchPlan
from aegis.core.sandbox_runner import RunnerFrame
from aegis.core.sandbox_runtime import RuntimeInput, RuntimeSample
from aegis.sandbox.planning import SandboxPlanner
from aegis.sandbox.runner_wire import (
    HEADER_BYTES,
    MAGIC,
    MAX_ARMOR_CHARS,
    MAX_BODY_BYTES,
    MAX_FRAME_BYTES,
    armor_frame,
    decode_frame,
    encode_frame,
    unarmor_frame,
)
from apps.sandbox_runtime_smoke import mock_design
from apps.sandbox_smoke import demo_policy, demo_principal, demo_spec


def plan(code: str | None = None, refs: tuple[MCPDataRef, ...] = ()) -> SandboxLaunchPlan:
    spec = (
        demo_spec()
        if code is None
        else ExecutionSpec.model_validate(demo_spec().model_dump() | {"code": code})
    )
    return SandboxPlanner(mock_design().profile, policy=demo_policy()).plan(
        spec, refs, demo_principal()
    )


def pack(body: bytes) -> bytes:
    return MAGIC + len(body).to_bytes(4, "big") + sha256(body).digest() + body


def input_frame(p: SandboxLaunchPlan, code: str | None = None) -> RunnerFrame:
    return RunnerFrame(
        kind="INPUT",
        sequence=0,
        plan_checksum=p.checksum,
        input=RuntimeInput(code=demo_spec().code if code is None else code),
    )


@pytest.mark.parametrize(
    "code",
    [
        "while True: pass",
        "invalid Python !@#",
        "print('Việt Nam 😀')\n\x00AEGISRUN",
        "import os; os.fork()",
    ],
)
def test_input_is_opaque_utf8_with_exact_length_digest_and_no_control_plane_fields(
    code: str,
) -> None:
    p = plan(code)
    envelope = input_frame(p, code)
    raw = encode_frame(envelope)
    assert raw.startswith(MAGIC) and len(raw) == HEADER_BYTES + int.from_bytes(
        raw[len(MAGIC) : len(MAGIC) + 4], "big"
    )
    decoded = decode_frame(raw, plan=p, kind="INPUT", sequence=0)
    assert decoded == envelope and decoded.execution == "disabled"
    assert decoded.input is not None and decoded.input.code == code
    assert code not in repr(envelope)
    assert unarmor_frame(armor_frame(raw)) == raw
    body = raw[HEADER_BYTES:].decode("utf-8")
    assert "ownership_token" not in body and "runtime_instance_id" not in body


@pytest.mark.parametrize(
    "kind",
    [
        "short",
        "magic",
        "version",
        "length",
        "oversized-length",
        "checksum",
        "trailing",
        "two-frames",
        "utf8",
        "json",
        "duplicate-key",
        "noncanonical",
        "unknown-protocol",
        "enabled",
        "extra-token",
        "wrong-kind",
        "wrong-sequence",
        "wrong-plan",
        "wrong-code",
        "deep-json",
        "nonfinite",
        "missing-body",
        "missing-input",
    ],
)
def test_malformed_or_cross_context_frames_fail_without_echoing_payload(kind: str) -> None:
    p = plan()
    good = encode_frame(input_frame(p))
    raw = good
    data = input_frame(p).model_dump(mode="json", exclude_none=True)
    if kind == "short":
        raw = good[: HEADER_BYTES - 1]
    elif kind == "magic":
        raw = b"WRONGMAG\x01" + good[len(MAGIC) :]
    elif kind == "version":
        raw = MAGIC[:-1] + b"\x02" + good[len(MAGIC) :]
    elif kind in {"length", "oversized-length"}:
        length = MAX_BODY_BYTES + 1 if kind == "oversized-length" else len(good)
        raw = MAGIC + length.to_bytes(4, "big") + good[len(MAGIC) + 4 :]
    elif kind == "checksum":
        raw = good[: HEADER_BYTES - 1] + bytes([good[HEADER_BYTES - 1] ^ 1]) + good[HEADER_BYTES:]
    elif kind in {"trailing", "two-frames"}:
        raw = good + (good if kind == "two-frames" else b"secret-canary")
    elif kind == "utf8":
        raw = pack(b"\xff")
    elif kind == "json":
        raw = pack(b"{private-secret-canary")
    elif kind == "duplicate-key":
        raw = pack(b'{"kind":"INPUT","kind":"INPUT"}')
    elif kind == "noncanonical":
        raw = pack(b" " + good[HEADER_BYTES:])
    elif kind == "deep-json":
        raw = pack(b"[" * 2000 + b"0" + b"]" * 2000)
    elif kind == "nonfinite":
        raw = pack(b'{"x":NaN}')
    elif kind == "missing-body":
        raw = pack(b"")
    else:
        if kind == "unknown-protocol":
            data["protocol"] = "aegis-runner-frame-v2"
        elif kind == "enabled":
            data["execution"] = "enabled"
        elif kind == "extra-token":
            data["ownership_token"] = "secret-canary"
        elif kind == "wrong-kind":
            data["kind"] = "SAMPLE"
        elif kind == "wrong-sequence":
            data["sequence"] = 1
        elif kind == "wrong-plan":
            data["plan_checksum"] = "f" * 64
        elif kind == "wrong-code":
            data["input"]["code"] = "secret-canary"
        elif kind == "missing-input":
            data.pop("input")
        raw = pack(canonical_json(data).encode("utf-8"))
    with pytest.raises(VerificationFailedError) as exc:
        decode_frame(raw, plan=p, kind="INPUT", sequence=0)
    assert "secret-canary" not in str(exc.value)


@pytest.mark.parametrize(
    "value", ["", "not!base64", "é", "YQ", "YQ===", "Y Q==", "YQ==\n", 123, []]
)
def test_armor_rejects_invalid_or_noncanonical_data(value: object) -> None:
    if value == "":
        # Empty armor has a canonical byte representation, but not a valid frame.
        with pytest.raises(VerificationFailedError):
            decode_frame(unarmor_frame(value), plan=plan(), kind="INPUT", sequence=0)
    else:
        with pytest.raises(VerificationFailedError):
            unarmor_frame(value)


def resolved() -> MCPResolvedData:
    data = {"rows": [1, 2]}
    raw = canonical_json(data).encode()
    ref = MCPDataRef(
        tenant_id="A",
        snapshot_id="S1",
        tool_alias="bnpl.synthetic",
        call_id="call",
        request_hash="a" * 64,
        policy_version="sandbox-demo-v1",
        ref_id="a" * 32,
        checksum=sha256(raw).hexdigest(),
        size_bytes=len(raw),
        pin=MCPToolPin(
            server_id="synthetic",
            server_version="v1",
            tool_name="read",
            tool_version="v1",
            descriptor_hash="b" * 64,
        ),
    )
    return MCPResolvedData(reference=ref, data=data)


@pytest.mark.parametrize("kind", ["valid", "missing", "body", "metadata"])
def test_inputs_bind_actual_scoped_data_bytes_and_original_reference(kind: str) -> None:
    item = resolved()
    p = plan(refs=(item.reference,))
    inputs = (item,)
    if kind == "missing":
        inputs = ()
    elif kind == "body":
        inputs = (item.model_copy(update={"data": {"rows": [1, 3]}}),)
    elif kind == "metadata":
        inputs = (
            item.model_copy(
                update={"reference": item.reference.model_copy(update={"call_id": "forged"})}
            ),
        )
    frame = RunnerFrame(
        kind="INPUT",
        sequence=0,
        plan_checksum=p.checksum,
        input=RuntimeInput(code=demo_spec().code, inputs=inputs),
    )
    if kind == "valid":
        assert decode_frame(encode_frame(frame), plan=p, kind="INPUT", sequence=0) == frame
    else:
        with pytest.raises(VerificationFailedError):
            decode_frame(encode_frame(frame), plan=p, kind="INPUT", sequence=0)


@pytest.mark.parametrize("kind", ["sample", "artifacts"])
def test_mock_output_frames_round_trip_without_filesystem_or_process_access(kind: str) -> None:
    p = plan()
    frame = (
        RunnerFrame(
            kind="SAMPLE",
            sequence=1,
            plan_checksum=p.checksum,
            sample=RuntimeSample(state="EXITED", exit_code=0, stdout="😀\n"),
        )
        if kind == "sample"
        else RunnerFrame(
            kind="ARTIFACTS",
            sequence=2,
            plan_checksum=p.checksum,
            artifacts=(
                ExecutionArtifact(
                    id="a",
                    tenant_id="A",
                    task_id="synthetic-task",
                    path_ref="a.txt",
                    mime_type="text/plain",
                    content="fixture",
                    size_bytes=7,
                    checksum=sha256(b"fixture").hexdigest(),
                ),
            ),
        )
    )
    assert (
        decode_frame(encode_frame(frame), plan=p, kind=frame.kind, sequence=frame.sequence) == frame
    )
    with pytest.raises(VerificationFailedError):
        decode_frame(encode_frame(frame), plan=p, kind=frame.kind, sequence=frame.sequence + 1)
    with pytest.raises(ValidationError):
        RunnerFrame.model_validate(
            frame.model_dump() | {"sequence": 1025 if kind == "sample" else 1}
        )
    boundary = RunnerFrame.model_validate(
        frame.model_dump() | {"sequence": 1024 if kind == "sample" else 1025}
    )
    assert (
        decode_frame(encode_frame(boundary), plan=p, kind=boundary.kind, sequence=boundary.sequence)
        == boundary
    )


def test_hard_size_caps_cover_encoder_decoder_and_armor() -> None:
    p = plan()
    item = resolved().model_copy(update={"data": {"big": "x" * MAX_BODY_BYTES}})
    frame = RunnerFrame(
        kind="INPUT",
        sequence=0,
        plan_checksum=p.checksum,
        input=RuntimeInput(code=demo_spec().code, inputs=(item,)),
    )
    with pytest.raises(BudgetExceededError):
        encode_frame(frame)
    with pytest.raises(VerificationFailedError):
        decode_frame(b"x" * (MAX_FRAME_BYTES + 1), plan=p, kind="INPUT", sequence=0)
    with pytest.raises(VerificationFailedError):
        unarmor_frame("A" * (MAX_ARMOR_CHARS + 1))
    with pytest.raises(VerificationFailedError):
        armor_frame(b"x" * (MAX_FRAME_BYTES + 1))


def test_codec_has_no_execution_or_infrastructure_entry_points() -> None:
    source = Path(__file__).resolve().parents[2] / "aegis/sandbox/runner_wire.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert not {a.name.split(".")[0] for a in node.names}.intersection(
                {"os", "socket", "subprocess", "docker", "httpx", "pathlib"}
            )
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id not in {"eval", "exec", "compile", "open", "__import__"}
