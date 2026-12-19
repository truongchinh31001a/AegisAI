"""Restricted mock RPC contracts, malformed replies and response lifecycle."""

import asyncio
from collections.abc import AsyncIterator

import httpx
import pytest
from pydantic import ValidationError

from aegis.core.errors import (
    ForbiddenError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.json import parse_json
from aegis.core.sandbox_runtime import (
    RUNTIME_CONTROLS,
    RuntimeHandle,
    RuntimeLease,
    RuntimeOwnership,
    RuntimePoll,
    RuntimeReadiness,
    RuntimeSupervisionResult,
    RuntimeSupervisorConfig,
    RuntimeTaskBudget,
)
from apps.adapters.sandbox_docker import MockSandboxImage
from apps.adapters.sandbox_mock import MockLifecycleScript, MockSandboxLauncher
from apps.adapters.sandbox_runtime import (
    PROTOCOL,
    MockLauncherRuntimeClient,
    MockRuntimeClientConfig,
)
from apps.sandbox_runtime_smoke import SYNTHETIC_IMAGE, mock_design


def lease() -> RuntimeLease:
    return RuntimeLease(
        runtime_instance_id="e" * 32,
        lease_id="a" * 32,
        ownership_token="b" * 32,
        plan_checksum="c" * 64,
    )


def handle() -> RuntimeHandle:
    return RuntimeHandle(resource_id="d" * 32, lease=lease())


def client(transport: httpx.MockTransport, **kwargs: object) -> MockLauncherRuntimeClient:
    return MockLauncherRuntimeClient(
        design=mock_design(),
        image=MockSandboxImage(image_ref=SYNTHETIC_IMAGE),
        transport=transport,
        **kwargs,
    )


class TrackedStream(httpx.AsyncByteStream):
    def __init__(self, payload: bytes) -> None:
        self.payload = payload
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield self.payload

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind",
    [
        "valid",
        "json",
        "duplicate",
        "version",
        "extra",
        "metadata",
        "foreign-owner",
        "oversize",
        "redirect",
        "content-type",
    ],
)
async def test_reply_is_strict_scoped_bounded_and_always_closed(kind: str) -> None:
    wire = {
        "protocol": PROTOCOL,
        "result": RuntimeOwnership(
            lease=lease(),
            state="ABSENT",
            creation_settled=True,
            no_descendants=True,
        ).model_dump(mode="json"),
    }
    if kind == "version":
        wire["protocol"] = "another-version"
    elif kind == "extra":
        wire["private"] = "secret-canary"
    elif kind == "metadata":
        wire["result"]["creation_settled"] = "true"
    elif kind == "foreign-owner":
        wire["result"]["lease"]["ownership_token"] = "f" * 32
    payload = httpx.Response(200, json=wire).content
    if kind == "json":
        payload = b"{not-json-secret-canary"
    elif kind == "duplicate":
        payload = (
            b'{"protocol":"aegis-runtime-mock-v1","protocol":"aegis-runtime-mock-v1","result":{}}'
        )
    elif kind == "oversize":
        payload = b"x" * 2049
    stream = TrackedStream(payload)
    requests: list[httpx.Request] = []

    def reply(req: httpx.Request) -> httpx.Response:
        requests.append(req)
        incoming = parse_json(req.content.decode("utf-8"))
        wire.update(request_id=incoming["request_id"], operation="reconcile")
        if kind not in {"json", "duplicate", "oversize"}:
            stream.payload = httpx.Response(200, json=wire).content
        return httpx.Response(
            302 if kind == "redirect" else 200,
            stream=stream,
            headers={
                "Content-Type": "text/plain" if kind == "content-type" else "application/json",
                "Location": "http://outside.invalid/",
            },
        )

    async with client(
        httpx.MockTransport(reply), config=MockRuntimeClientConfig(max_response_bytes=2048)
    ) as c:
        if kind == "valid":
            assert (await c.reconcile(lease())).creation_settled is True
        else:
            with pytest.raises(VerificationFailedError) as exc:
                await c.reconcile(lease())
            assert "secret-canary" not in str(exc.value)
    assert stream.closed and len(requests) == 1
    assert str(requests[0].url) == "http://sandbox.invalid/v1/runtime/reconcile"
    assert requests[0].method == "POST" and "Authorization" not in requests[0].headers


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,expected",
    [
        (403, ForbiddenError),
        (408, OperationTimeoutError),
        (504, OperationTimeoutError),
        (500, ProviderUnavailableError),
        (404, VerificationFailedError),
    ],
)
async def test_http_failures_are_safe_single_attempt(
    status: int, expected: type[Exception]
) -> None:
    calls = 0
    stream = TrackedStream(b"private-secret")

    def reply(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status, stream=stream)

    async with client(httpx.MockTransport(reply)) as c:
        with pytest.raises(expected) as exc:
            await c.reconcile(lease())
        assert "private-secret" not in str(exc.value)
    assert calls == 1 and stream.closed


@pytest.mark.asyncio
async def test_transport_operation_timeout_is_bounded_without_retry() -> None:
    calls = 0

    async def block(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    async with client(
        httpx.MockTransport(block), config=MockRuntimeClientConfig(operation_timeout_seconds=0.01)
    ) as c:
        with pytest.raises(OperationTimeoutError):
            await c.reconcile(lease())
    assert calls == 1


@pytest.mark.asyncio
async def test_only_explicit_mock_transport_is_allowed_and_env_never_selects_an_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = httpx.AsyncHTTPTransport()
    try:
        with pytest.raises(InvalidInputError):
            client(real)  # type: ignore[arg-type]
    finally:
        await real.aclose()
    monkeypatch.setenv("DOCKER_HOST", "tcp://outside.invalid:2375")
    async with client(httpx.MockTransport(lambda req: httpx.Response(500))) as c:
        with pytest.raises(ProviderUnavailableError):
            await c.reconcile(lease())


@pytest.mark.parametrize(
    "changes",
    [
        {"max_concurrent_runs": 0},
        {"max_concurrent_runs": 9},
        {"max_records": 0},
        {"max_records": 129},
        {"max_events": 257},
        {"max_polls": 0},
        {"max_polls": 1025},
        {"poll_interval_seconds": 0},
        {"poll_interval_seconds": float("nan")},
    ],
)
def test_supervisor_config_never_unbounds_capacity(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        RuntimeSupervisorConfig.model_validate(changes)


@pytest.mark.parametrize("seconds", [0, -1, 181, True, float("inf")])
def test_outer_budget_is_explicit_and_finite(seconds: object) -> None:
    with pytest.raises(ValidationError):
        RuntimeTaskBudget.model_validate({"remaining_seconds": seconds})


@pytest.mark.parametrize("kind", ["missing", "duplicate", "real-evidence"])
def test_readiness_cannot_omit_controls_or_claim_real_observations(kind: str) -> None:
    data = {
        "runtime_instance_id": "e" * 32,
        "profile_checksum": "a" * 64,
        "image_digest": "b" * 64,
        "controls": list(RUNTIME_CONTROLS),
    }
    if kind == "missing":
        data["controls"].pop()
    elif kind == "duplicate":
        data["controls"][0] = data["controls"][1]
    else:
        data["evidence"] = "measured-real-runtime"
    with pytest.raises(ValidationError):
        RuntimeReadiness.model_validate(data)


@pytest.mark.parametrize(
    "changes",
    [
        {"state": "RUNNING", "exit_code": 0},
        {"state": "EXITED", "exit_code": None},
        {"sequence": 0},
        {"cpu_seconds": float("nan")},
        {"peak_memory_bytes": -1},
        {"evidence": "real"},
    ],
)
def test_poll_record_invariants(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        RuntimePoll.model_validate(
            {"handle": handle(), "sequence": 1, "state": "EXITED", "exit_code": 0} | changes
        )


@pytest.mark.parametrize(
    "changes",
    [
        {"cleanup_confirmed": False},
        {"error_code": "INTERNAL_ERROR"},
        {"exit_code": 1},
        {"status": "QUARANTINED"},
        {"backend": "docker"},
        {"output_truncated": True},
    ],
)
def test_result_cannot_claim_success_without_confirmed_cleanup(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        RuntimeSupervisionResult.model_validate(
            {
                "plan_checksum": "a" * 64,
                "status": "SUCCEEDED",
                "cleanup_confirmed": True,
                "exit_code": 0,
            }
            | changes
        )


def test_mock_script_is_bounded_and_metadata_never_repr_exposes_ownership_token() -> None:
    assert "b" * 32 not in repr(lease()) and "b" * 32 not in repr(handle())
    image = MockSandboxImage(image_ref=SYNTHETIC_IMAGE)
    with pytest.raises(InvalidInputError):
        MockSandboxLauncher((MockLifecycleScript(),) * 129, design=mock_design(), image=image)
