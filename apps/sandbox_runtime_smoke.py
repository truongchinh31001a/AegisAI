"""Explicit mock launcher lifecycle composition; no daemon or submitted code runs."""

import asyncio

import httpx
from pydantic import JsonValue

from aegis.core.json import canonical_json
from aegis.core.sandbox_runtime import RuntimeTaskBudget
from aegis.sandbox.supervisor import SandboxSupervisor
from apps.adapters.sandbox_docker import DockerSandboxDesign, MockSandboxImage
from apps.adapters.sandbox_mock import MockLifecycleScript, MockSandboxLauncher
from apps.adapters.sandbox_runtime import PROTOCOL, MockLauncherRuntimeClient
from apps.sandbox_design import load_profile_design
from apps.sandbox_smoke import demo_policy, demo_principal, demo_spec

SYNTHETIC_IMAGE = "example.invalid/aegis-mock@sha256:" + "a" * 64


def mock_design() -> DockerSandboxDesign:
    return DockerSandboxDesign(image_ref=SYNTHETIC_IMAGE, profile=load_profile_design().profile)


async def run_smoke() -> dict[str, JsonValue]:
    design = mock_design()
    image = MockSandboxImage(image_ref=SYNTHETIC_IMAGE)
    server = MockSandboxLauncher((MockLifecycleScript(),), design=design, image=image)
    async with MockLauncherRuntimeClient(
        design=design,
        image=image,
        transport=httpx.MockTransport(server.handle_request),
    ) as client:
        supervisor = SandboxSupervisor(client, profile=design.profile, policy=demo_policy())
        result = await supervisor.run(
            demo_spec(), (), demo_principal(), budget=RuntimeTaskBudget(remaining_seconds=60.0)
        )
    return {
        "mode": "synthetic-mock-lifecycle",
        "status": result.status,
        "backend": result.backend,
        "launcher_protocol": PROTOCOL,
        "runner_protocol": "aegis-runner-frame-v1",
        "cleanup_confirmed": result.cleanup_confirmed,
        "create_calls": server.calls["create"],
        "start_calls": server.calls["start"],
        "live_mock_resources": server.live_resources,
        "occupied_slots": supervisor.occupied_slots,
        "code_executed": False,
        "daemon_connected": False,
        "isolation": "NOT_RUN",
        "executed_isolation_cases": 0,
    }


def main() -> None:
    print(canonical_json(asyncio.run(run_smoke())))


if __name__ == "__main__":
    main()
