"""P4-04: reproducible mock recovery/wire gaps, no daemon or code execution."""

import gzip
from hashlib import sha256

import httpx
import pytest

from aegis.core.errors import InvalidInputError, VerificationFailedError
from aegis.core.json import canonical_json, parse_json
from aegis.core.sandbox import ExecutionSpec, SandboxLimits
from aegis.core.sandbox_launcher import SandboxLaunchPlan
from aegis.core.sandbox_runtime import (
    RuntimeInput,
    RuntimeLease,
    RuntimeOwnership,
    RuntimeTaskBudget,
)
from aegis.sandbox.planning import SandboxPlanner
from aegis.sandbox.supervisor import SandboxSupervisor
from apps.adapters.sandbox_docker import MockSandboxImage
from apps.adapters.sandbox_mock import MockLifecycleScript, MockSandboxLauncher
from apps.adapters.sandbox_runtime import PROTOCOL, MockLauncherRuntimeClient
from apps.sandbox_runtime_smoke import SYNTHETIC_IMAGE, mock_design
from apps.sandbox_smoke import demo_policy, demo_principal, demo_spec


def server() -> MockSandboxLauncher:
    return MockSandboxLauncher(
        (MockLifecycleScript(),) * 3,
        design=mock_design(),
        image=MockSandboxImage(image_ref=SYNTHETIC_IMAGE),
    )


def client(transport: httpx.MockTransport) -> MockLauncherRuntimeClient:
    return MockLauncherRuntimeClient(
        design=mock_design(), image=MockSandboxImage(image_ref=SYNTHETIC_IMAGE), transport=transport
    )


def plan() -> SandboxLaunchPlan:
    return SandboxPlanner(mock_design().profile, policy=demo_policy()).plan(
        demo_spec(), (), demo_principal()
    )


async def bound_lease(c: MockLauncherRuntimeClient, p: SandboxLaunchPlan) -> RuntimeLease:
    ready = await c.preflight(p)
    data = {"lease_id": "a" * 32, "ownership_token": "b" * 32, "plan_checksum": p.checksum}
    data["runtime_instance_id"] = ready.runtime_instance_id
    return RuntimeLease.model_validate(data)


def envelope(op: str, payload: object) -> dict[str, object]:
    result = {"protocol": PROTOCOL, "payload": payload}
    result.update(request_id="c" * 32, operation=op)
    return result


@pytest.mark.asyncio
async def test_restart_with_lost_launcher_ledger_cannot_confirm_old_cleanup() -> None:
    original = server()
    replacement = server()
    active = original

    async def restart(req: httpx.Request) -> httpx.Response:
        nonlocal active
        response = await active.handle_request(req)
        if req.url.path.endswith("/create"):
            active = replacement
            raise httpx.ReadError("ack lost during restart", request=req)
        return response

    async with client(httpx.MockTransport(restart)) as c:
        supervisor = SandboxSupervisor(c, profile=mock_design().profile, policy=demo_policy())
        result = await supervisor.run(
            demo_spec(), (), demo_principal(), budget=RuntimeTaskBudget(remaining_seconds=60.0)
        )
        assert result.status == "QUARANTINED" and not result.cleanup_confirmed
        assert supervisor.quarantined_runs == supervisor.occupied_slots == 1
        assert original.live_resources == 1 and replacement.live_resources == 0


@pytest.mark.asyncio
async def test_supervisor_restart_cannot_replay_completed_execution_on_same_launcher() -> None:
    s = server()
    async with client(httpx.MockTransport(s.handle_request)) as c:
        first = SandboxSupervisor(c, profile=mock_design().profile, policy=demo_policy())
        assert (
            await first.run(
                demo_spec(), (), demo_principal(), budget=RuntimeTaskBudget(remaining_seconds=60.0)
            )
        ).status == "SUCCEEDED"
        restarted = SandboxSupervisor(c, profile=mock_design().profile, policy=demo_policy())
        result = await restarted.run(
            demo_spec(), (), demo_principal(), budget=RuntimeTaskBudget(remaining_seconds=60.0)
        )
        assert result.status == "FAILED" and s.calls["start"] == 1
        assert s.live_resources == 0


@pytest.mark.asyncio
async def test_reconciliation_seal_blocks_late_stage_as_well_as_start() -> None:
    s = server()
    async with client(httpx.MockTransport(s.handle_request)) as c:
        p = plan()
        h = await c.create(await bound_lease(c, p), p)
        await c.reconcile(h.lease)
        try:
            with pytest.raises(VerificationFailedError):
                await c.stage(h, RuntimeInput(code=demo_spec().code))
        finally:
            await c.remove(h)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["checksum", "size", "quota"])
async def test_stage_verifies_actual_code_against_all_declared_metadata(kind: str) -> None:
    p = plan()
    if kind == "checksum":
        p = p.model_copy(update={"code_checksum": "f" * 64})
    elif kind == "size":
        p = p.model_copy(update={"code_size_bytes": 1})
    else:
        spec = ExecutionSpec.model_validate(
            demo_spec().model_dump() | {"limits": SandboxLimits(max_code_bytes=1)}
        )
        digest = sha256(
            canonical_json({"spec": spec.model_dump(mode="json"), "input_refs": []}).encode()
        ).hexdigest()
        p = p.model_copy(
            update={"limits": spec.limits, "code_size_bytes": 1, "request_checksum": digest}
        )
    s = server()
    async with client(httpx.MockTransport(s.handle_request)) as c:
        h = await c.create(await bound_lease(c, p), p)
        try:
            with pytest.raises(VerificationFailedError):
                await c.stage(h, RuntimeInput(code=demo_spec().code))
        finally:
            await c.reconcile(h.lease)
            await c.remove(h)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["gzip", "charset"])
async def test_mock_wire_rejects_compression_and_non_utf8_declarations(kind: str) -> None:
    p = plan()
    s = server()
    async with client(httpx.MockTransport(s.handle_request)) as setup:
        owner_lease = await bound_lease(setup, p)

    def response(req: httpx.Request) -> httpx.Response:
        wire = {
            "protocol": PROTOCOL,
            "result": RuntimeOwnership(
                lease=owner_lease, state="ABSENT", no_descendants=True, creation_settled=True
            ).model_dump(mode="json"),
        }
        incoming = parse_json(req.content.decode())
        wire.update(request_id=incoming["request_id"], operation="reconcile")
        raw = canonical_json(wire).encode()
        return httpx.Response(
            200,
            content=gzip.compress(raw) if kind == "gzip" else raw,
            headers={
                "Content-Type": "application/json"
                if kind == "gzip"
                else "application/json; charset=iso-8859-1",
                **({"Content-Encoding": "gzip"} if kind == "gzip" else {}),
            },
        )

    async with client(httpx.MockTransport(response)) as c:
        with pytest.raises(VerificationFailedError):
            await c.reconcile(owner_lease)


@pytest.mark.asyncio
async def test_signal_invalid_container_type_is_a_safe_input_error() -> None:
    s = server()
    async with client(httpx.MockTransport(s.handle_request)) as c:
        p = plan()
        h = await c.create(await bound_lease(c, p), p)
        try:
            with pytest.raises(InvalidInputError):
                await c.signal(h, [])  # type: ignore[arg-type]
        finally:
            await c.reconcile(h.lease)
            await c.remove(h)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["query", "encoding"])
async def test_mock_request_router_rejects_noncanonical_http_metadata(kind: str) -> None:
    s = server()
    req = httpx.Request(
        "POST",
        "http://sandbox.invalid/v1/runtime/preflight" + ("?extra=1" if kind == "query" else ""),
        json=envelope("preflight", {"plan": plan().model_dump(mode="json")}),
        headers={
            "Content-Type": "application/json",
            **({"Content-Encoding": "gzip"} if kind == "encoding" else {}),
        },
    )
    assert (await s.handle_request(req)).status_code == 400


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "phase", ["preflight", "create", "inspect", "stage", "start", "poll", "collect", "remove"]
)
async def test_launcher_generation_change_during_lifecycle_never_releases_old_ownership(
    phase: str,
) -> None:
    original, replacement = server(), server()
    active = original

    async def restart(req: httpx.Request) -> httpx.Response:
        nonlocal active
        response = await active.handle_request(req)
        if req.url.path.endswith("/" + phase):
            active = replacement
        return response

    async with client(httpx.MockTransport(restart)) as c:
        supervisor = SandboxSupervisor(c, profile=mock_design().profile, policy=demo_policy())
        result = await supervisor.run(
            demo_spec(), (), demo_principal(), budget=RuntimeTaskBudget(remaining_seconds=60.0)
        )
        assert result.status == "QUARANTINED" and not result.cleanup_confirmed
        assert supervisor.occupied_slots == 1 and supervisor.active_runs == 0
        # An old start may reach the replacement, but its instance fence denies
        # it before resource lookup/mutation. Cleanup never guesses a target.
        assert replacement.live_resources == 0
        assert replacement.calls["remove"] == replacement.calls["signal"] == 0


@pytest.mark.asyncio
async def test_new_supervisor_cannot_replay_live_execution_or_clean_another_lease() -> None:
    s = server()
    async with client(httpx.MockTransport(s.handle_request)) as c:
        p = plan()
        h = await c.create(await bound_lease(c, p), p)
        await c.stage(h, RuntimeInput(code=demo_spec().code))
        await c.start(h)
        restarted = SandboxSupervisor(c, profile=mock_design().profile, policy=demo_policy())
        result = await restarted.run(
            demo_spec(), (), demo_principal(), budget=RuntimeTaskBudget(remaining_seconds=60.0)
        )
        assert result.status == "FAILED" and result.cleanup_confirmed
        assert s.calls["start"] == 1 and s.calls["signal"] == s.calls["remove"] == 0
        assert s.live_resources == 1  # untouched original ownership, not global cleanup
        await c.reconcile(h.lease)
        await c.signal(h, "KILL")
        await c.remove(h)


@pytest.mark.asyncio
async def test_framed_stage_has_no_plain_input_field_or_ownership_credentials_in_runner_body() -> (
    None
):
    from aegis.sandbox.runner_wire import HEADER_BYTES, unarmor_frame

    s = server()
    observed: list[dict[str, object]] = []

    async def record(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/stage"):
            observed.append(parse_json(req.content.decode())["payload"])
        return await s.handle_request(req)

    async with client(httpx.MockTransport(record)) as c:
        supervisor = SandboxSupervisor(c, profile=mock_design().profile, policy=demo_policy())
        assert (
            await supervisor.run(
                demo_spec(), (), demo_principal(), budget=RuntimeTaskBudget(remaining_seconds=60.0)
            )
        ).status == "SUCCEEDED"
    assert len(observed) == 1 and set(observed[0]) == {"handle", "runner_frame"}
    body = parse_json(unarmor_frame(observed[0]["runner_frame"])[HEADER_BYTES:].decode())
    assert body["input"]["code"] == demo_spec().code
    assert "lease" not in body and "ownership_token" not in canonical_json(body)
