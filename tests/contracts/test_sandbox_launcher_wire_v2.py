"""P4-04 strict correlation, protocol generation and malformed request regressions."""

import httpx
import pytest
from pydantic import ValidationError

from aegis.core.errors import VerificationFailedError
from aegis.core.json import canonical_json, parse_json
from aegis.core.sandbox_runtime import RuntimeInput, RuntimeLease, RuntimeOwnership
from aegis.sandbox.planning import SandboxPlanner
from apps.adapters._sandbox_wire import PROTOCOL
from apps.adapters.sandbox_docker import MockSandboxImage
from apps.adapters.sandbox_mock import MockLifecycleScript, MockSandboxLauncher
from apps.adapters.sandbox_runtime import MockLauncherRuntimeClient
from apps.sandbox_runtime_smoke import SYNTHETIC_IMAGE, mock_design
from apps.sandbox_smoke import demo_policy, demo_principal, demo_spec


def lease() -> RuntimeLease:
    return RuntimeLease(
        runtime_instance_id="e" * 32,
        lease_id="a" * 32,
        ownership_token="b" * 32,
        plan_checksum="c" * 64,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind",
    ["request-id", "operation", "missing-id", "missing-operation", "legacy-version", "deep-json"],
)
async def test_correlated_reply_cannot_be_replayed_across_request_or_operation(kind: str) -> None:
    responses: list[httpx.Response] = []

    def reply(req: httpx.Request) -> httpx.Response:
        incoming = parse_json(req.content.decode())
        wire = {
            "protocol": PROTOCOL,
            "request_id": incoming["request_id"],
            "operation": "reconcile",
            "result": RuntimeOwnership(
                lease=lease(), state="ABSENT", creation_settled=True, no_descendants=True
            ).model_dump(mode="json"),
        }
        if kind == "request-id":
            wire["request_id"] = "f" * 32
        elif kind == "operation":
            wire["operation"] = "remove"
        elif kind == "missing-id":
            wire.pop("request_id")
        elif kind == "missing-operation":
            wire.pop("operation")
        elif kind == "legacy-version":
            wire["protocol"] = "aegis-runtime-mock-v1"
        raw = (
            b"[" * 2000 + b"0" + b"]" * 2000
            if kind == "deep-json"
            else canonical_json(wire).encode()
        )
        response = httpx.Response(200, content=raw, headers={"Content-Type": "application/json"})
        responses.append(response)
        return response

    async with MockLauncherRuntimeClient(
        design=mock_design(),
        image=MockSandboxImage(image_ref=SYNTHETIC_IMAGE),
        transport=httpx.MockTransport(reply),
    ) as c:
        with pytest.raises(VerificationFailedError):
            await c.reconcile(lease())
    assert len(responses) == 1 and responses[0].is_closed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind",
    [
        "legacy",
        "operation",
        "request-id",
        "extra",
        "payload",
        "deep-json",
        "duplicate",
        "content-type",
    ],
)
async def test_malformed_request_cannot_mutate_mock_state_or_leak_untyped_exceptions(
    kind: str,
) -> None:
    server = MockSandboxLauncher(
        (MockLifecycleScript(),),
        design=mock_design(),
        image=MockSandboxImage(image_ref=SYNTHETIC_IMAGE),
    )
    wire = {
        "protocol": PROTOCOL,
        "request_id": "c" * 32,
        "operation": "reconcile",
        "payload": {"lease": lease().model_dump(mode="json")},
    }
    if kind == "legacy":
        wire["protocol"] = "aegis-runtime-mock-v1"
    elif kind == "operation":
        wire["operation"] = "create"
    elif kind == "request-id":
        wire["request_id"] = []
    elif kind == "extra":
        wire["HostConfig"] = {"Privileged": True}
    elif kind == "payload":
        wire["payload"] = []
    raw = canonical_json(wire).encode()
    if kind == "deep-json":
        raw = b"[" * 2000 + b"0" + b"]" * 2000
    elif kind == "duplicate":
        raw = b'{"request_id":"a","request_id":"b"}'
    response = await server.handle_request(
        httpx.Request(
            "POST",
            "http://sandbox.invalid/v1/runtime/reconcile",
            content=raw,
            headers={
                "Content-Type": "application/json; charset=iso-8859-1"
                if kind == "content-type"
                else "application/json"
            },
        )
    )
    assert response.status_code == 400 and not server.calls and server.live_resources == 0


def test_generation_is_required_and_cannot_be_filled_by_legacy_defaults() -> None:
    data = lease().model_dump()
    data.pop("runtime_instance_id")
    with pytest.raises(ValidationError):
        RuntimeLease.model_validate(data)


@pytest.mark.asyncio
async def test_raw_signal_with_unhashable_value_has_safe_failure_without_mutation() -> None:
    server = MockSandboxLauncher(
        (MockLifecycleScript(),),
        design=mock_design(),
        image=MockSandboxImage(image_ref=SYNTHETIC_IMAGE),
    )
    async with MockLauncherRuntimeClient(
        design=mock_design(),
        image=MockSandboxImage(image_ref=SYNTHETIC_IMAGE),
        transport=httpx.MockTransport(server.handle_request),
    ) as c:
        plan = SandboxPlanner(mock_design().profile, policy=demo_policy()).plan(
            demo_spec(), (), demo_principal()
        )
        ready = await c.preflight(plan)
        owner = RuntimeLease(
            runtime_instance_id=ready.runtime_instance_id,
            lease_id="a" * 32,
            ownership_token="b" * 32,
            plan_checksum=plan.checksum,
        )
        handle = await c.create(owner, plan)
        wire = {
            "protocol": PROTOCOL,
            "request_id": "c" * 32,
            "operation": "signal",
            "payload": {"handle": handle.model_dump(mode="json"), "signal": []},
        }
        reply = await server.handle_request(
            httpx.Request("POST", "http://sandbox.invalid/v1/runtime/signal", json=wire)
        )
        assert reply.status_code == 400
        assert (await c.inspect(handle)).state == "CREATED"
        await c.stage(handle, RuntimeInput(code=demo_spec().code))
        await c.reconcile(handle.lease)
        await c.remove(handle)
