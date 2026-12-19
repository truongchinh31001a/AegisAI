"""Bounded inert frame codec; never executes code, opens files or creates processes."""

import base64
from hashlib import sha256
from typing import Literal

from pydantic import ValidationError

from aegis.core.contracts import validate_contract
from aegis.core.errors import BudgetExceededError, VerificationFailedError
from aegis.core.json import canonical_json, parse_json
from aegis.core.sandbox import ExecutionSpec
from aegis.core.sandbox_launcher import SandboxLaunchPlan
from aegis.core.sandbox_runner import RunnerFrame
from aegis.core.sandbox_runtime import RuntimeInput

MAGIC = b"AEGISRUN\x01"
HEADER_BYTES = len(MAGIC) + 4 + 32
MAX_BODY_BYTES = 5_242_880
MAX_FRAME_BYTES = HEADER_BYTES + MAX_BODY_BYTES
MAX_ARMOR_CHARS = 4 * ((MAX_FRAME_BYTES + 2) // 3)


def encode_frame(frame: RunnerFrame) -> bytes:
    frame = validate_contract(RunnerFrame, frame)
    body = canonical_json(frame.model_dump(mode="json", exclude_none=True)).encode("utf-8")
    if len(body) > MAX_BODY_BYTES:
        raise BudgetExceededError()
    return MAGIC + len(body).to_bytes(4, "big") + sha256(body).digest() + body


def decode_frame(
    raw: bytes,
    *,
    plan: SandboxLaunchPlan,
    kind: Literal["INPUT", "SAMPLE", "ARTIFACTS"],
    sequence: int,
) -> RunnerFrame:
    plan = validate_contract(SandboxLaunchPlan, plan)
    if (
        not isinstance(raw, bytes)
        or not HEADER_BYTES < len(raw) <= MAX_FRAME_BYTES
        or raw[: len(MAGIC)] != MAGIC
    ):
        raise VerificationFailedError()
    length = int.from_bytes(raw[len(MAGIC) : len(MAGIC) + 4], "big")
    if length > MAX_BODY_BYTES or len(raw) != HEADER_BYTES + length:
        raise VerificationFailedError()
    body = raw[HEADER_BYTES:]
    if sha256(body).digest() != raw[len(MAGIC) + 4 : HEADER_BYTES]:
        raise VerificationFailedError()
    try:
        value = parse_json(body.decode("utf-8"))
        frame = RunnerFrame.model_validate(value)
        if canonical_json(frame.model_dump(mode="json", exclude_none=True)).encode("utf-8") != body:
            raise VerificationFailedError()
    except (ValueError, UnicodeError, ValidationError, RecursionError):
        raise VerificationFailedError() from None
    if frame.plan_checksum != plan.checksum or frame.kind != kind or frame.sequence != sequence:
        raise VerificationFailedError()
    if frame.input is not None:
        _check_input(plan, frame.input)
    if frame.artifacts is not None:
        artifacts = frame.artifacts
        if (
            len({a.id for a in artifacts}) != len(artifacts)
            or len({a.path_ref.casefold() for a in artifacts}) != len(artifacts)
            or any(
                a.tenant_id != plan.scope.tenant_id or a.task_id != plan.scope.task_id
                for a in artifacts
            )
        ):
            raise VerificationFailedError()
    return frame


def _check_input(plan: SandboxLaunchPlan, incoming: RuntimeInput) -> None:
    code = incoming.code.encode("utf-8")
    refs = plan.input_refs
    if (
        len(code) != plan.code_size_bytes
        or sha256(code).hexdigest() != plan.code_checksum
        or len(code) > plan.limits.max_code_bytes
        or len(incoming.inputs) != len(refs)
    ):
        raise VerificationFailedError()
    for expected, data in zip(refs, incoming.inputs, strict=True):
        raw = canonical_json(data.data).encode("utf-8")
        if (
            data.reference != expected
            or len(raw) != expected.size_bytes
            or sha256(raw).hexdigest() != expected.checksum
        ):
            raise VerificationFailedError()
    spec = ExecutionSpec(**plan.scope.model_dump(), code=incoming.code, limits=plan.limits)
    request = {
        "spec": spec.model_dump(mode="json"),
        "input_refs": [r.model_dump(mode="json") for r in refs],
    }
    if sha256(canonical_json(request).encode("utf-8")).hexdigest() != plan.request_checksum:
        raise VerificationFailedError()


def armor_frame(raw: bytes) -> str:
    if not isinstance(raw, bytes) or len(raw) > MAX_FRAME_BYTES:
        raise VerificationFailedError()
    return base64.b64encode(raw).decode("ascii")


def unarmor_frame(value: object) -> bytes:
    if not isinstance(value, str) or len(value) > MAX_ARMOR_CHARS:
        raise VerificationFailedError()
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, UnicodeError):
        raise VerificationFailedError() from None
    if len(raw) > MAX_FRAME_BYTES or base64.b64encode(raw).decode("ascii") != value:
        raise VerificationFailedError()
    return raw
