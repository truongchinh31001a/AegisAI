"""P4-02 static profile/preview contracts; no container is created or started."""

import pytest
from pydantic import ValidationError

from aegis.core.sandbox_launcher import SandboxLaunchPlan, SandboxLaunchProfile
from aegis.sandbox.planning import SandboxPlanner
from apps.adapters.sandbox_docker import DockerSandboxDesign, MockSandboxImage
from apps.sandbox_smoke import demo_policy, demo_principal, demo_spec


@pytest.mark.parametrize(
    "changes",
    [
        {"uid": 0},
        {"uid": True},
        {"gid": 0},
        {"gid": 65_536},
        {"version": "latest"},
        {"isolation": "host"},
        {"cpu_millis": 0},
        {"cpu_millis": 1001},
        {"workspace_bytes": 0},
        {"workspace_bytes": 33_554_433},
        {"tmp_bytes": 0},
        {"shm_bytes": 1_048_577},
        {"nofile": 0},
        {"nofile": 129},
        {"kill_grace_seconds": 0},
        {"kill_grace_seconds": 2.01},
        {"kill_grace_seconds": float("nan")},
        {"cleanup_timeout_seconds": 5.01},
        {"max_limits": {"cpu_seconds": 0.5}},
        {"max_limits": {"cpu_seconds": 1.5}},
        {"max_limits": {"memory_bytes": 1}},
        {"workspace_bytes": 1_048_576},
        {"network_enabled": True},
        {"privileged": True},
        {"seccomp": "unconfined"},
        {"mounts": ["/var/run/docker.sock"]},
        {"environment": {"SECRET": "canary"}},
    ],
)
def test_profile_rejects_invalid_or_weakened_declarations(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        SandboxLaunchProfile.model_validate(changes)


@pytest.mark.parametrize(
    "changes",
    [
        {"execution": "enabled"},
        {"engine_api_version": "latest"},
        {"platform": "windows/amd64"},
        {"image_ref": "python:latest"},
        {"image_ref": "python@sha256:" + "a" * 64},
        {"image_ref": "example.invalid/aegis@sha256:" + "A" * 64},
        {"image_ref": "example.invalid/aegis:latest@sha256:" + "a" * 64},
        {"image_ref": "example.invalid/aegis@sha256:" + "a" * 63},
        {"image_ref": "example.invalid/../aegis@sha256:" + "a" * 64},
        {"image_ref": "example.invalid/aegis@sha256:" + "a" * 64 + ";whoami"},
        {"docker_host": "tcp://untrusted.invalid:2375"},
        {"HostConfig": {"Privileged": True}},
    ],
)
def test_docker_design_rejects_unpinned_images_and_escape_hatches(
    changes: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        DockerSandboxDesign.model_validate(changes)


@pytest.mark.parametrize(
    "changes",
    [
        {"source": "observed-real"},
        {"platform": "linux/arm64"},
        {"extra": "secret"},
    ],
)
def test_mock_metadata_cannot_claim_real_observation(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        MockSandboxImage.model_validate(
            {"image_ref": "example.invalid/aegis@sha256:" + "a" * 64} | changes
        )


@pytest.mark.parametrize(
    "changes",
    [
        {"execution": "enabled"},
        {"mode": "live"},
        {"profile_checksum": "b" * 64},
        {"code_size_bytes": 65_536},
        {"code_checksum": "not-a-sha"},
        {"limits": {"timeout_seconds": 31}},
        {"limits": {"cpu_seconds": 1.5}},
        {"limits": {"memory_bytes": 536_870_912}},
        {"authorization": {"revision": -1}},
        {"code": "print('not a plan field')"},
        {"mounts": []},
    ],
)
def test_plan_rejects_forged_or_inconsistent_metadata(changes: dict[str, object]) -> None:
    plan = SandboxPlanner(SandboxLaunchProfile(), policy=demo_policy()).plan(
        demo_spec(), (), demo_principal()
    )
    with pytest.raises(ValidationError):
        SandboxLaunchPlan.model_validate(plan.model_dump() | changes)


def test_profile_and_plan_round_trip_with_stable_semantic_checksums() -> None:
    profile = SandboxLaunchProfile()
    plan = SandboxPlanner(profile, policy=demo_policy()).plan(demo_spec(), (), demo_principal())
    assert SandboxLaunchPlan.model_validate_json(plan.model_dump_json()) == plan
    assert (
        profile.checksum
        == SandboxLaunchProfile.model_validate_json(profile.model_dump_json()).checksum
    )
    assert plan.execution == "disabled" and plan.mode == "design-only"
    assert len(plan.checksum) == 64 and len(plan.profile_checksum) == 64
