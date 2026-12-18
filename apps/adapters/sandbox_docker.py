"""Docker API 1.47 preview renderer. No client, socket, subprocess or start path."""

from typing import Annotated, Literal

from pydantic import Field, JsonValue, StringConstraints

from aegis.core.contracts import SHA256, Contract, validate_contract
from aegis.core.errors import ProviderUnavailableError, VerificationFailedError
from aegis.core.sandbox_launcher import SandboxLaunchPlan, SandboxLaunchProfile

type PinnedSandboxImage = Annotated[
    str,
    StringConstraints(
        strict=True,
        max_length=256,
        pattern=r"^[a-z0-9]+(?:[._-][a-z0-9]+)*(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)+@sha256:[0-9a-f]{64}$",
    ),
]

RUNNER = "/opt/aegis/bin/sandbox-runner"
ENVIRONMENT = (
    "PATH=/usr/local/bin:/usr/bin:/bin",
    "LANG=C.UTF-8",
    "HOME=/workspace",
    "TMPDIR=/tmp",
    "PYTHONDONTWRITEBYTECODE=1",
    "PYTHONNOUSERSITE=1",
    "PYTHONUNBUFFERED=1",
)


class DockerSandboxDesign(Contract):
    schema_version: Literal["sandbox-docker-design-v1"] = "sandbox-docker-design-v1"
    engine_api_version: Literal["1.47"] = "1.47"
    platform: Literal["linux/amd64"] = "linux/amd64"
    execution: Literal["disabled"] = "disabled"
    image_ref: PinnedSandboxImage | None = None
    profile: SandboxLaunchProfile = Field(default_factory=SandboxLaunchProfile)


class MockSandboxImage(Contract):
    """Synthetic image metadata, explicitly not observed/trusted daemon evidence."""

    source: Literal["synthetic-mock"] = "synthetic-mock"
    image_ref: PinnedSandboxImage
    platform: Literal["linux/amd64"] = "linux/amd64"
    environment: Annotated[tuple[str, ...], Field(max_length=32)] = Field(default=(), repr=False)
    declared_volumes: Annotated[tuple[str, ...], Field(max_length=16)] = ()


class DockerCreatePreview(Contract):
    mode: Literal["design-only"] = "design-only"
    execution: Literal["disabled"] = "disabled"
    evidence: Literal["synthetic-mock"] = "synthetic-mock"
    engine_api_version: Literal["1.47"] = "1.47"
    platform: Literal["linux/amd64"] = "linux/amd64"
    plan_checksum: SHA256
    # Fresh review data only. Frozen models do not freeze nested JSON; no code in
    # this module accepts a body for dispatch, including a caller-mutated preview.
    body: dict[str, JsonValue] = Field(repr=False)


def render_docker_create(
    plan: SandboxLaunchPlan, design: DockerSandboxDesign, image: MockSandboxImage
) -> DockerCreatePreview:
    plan = validate_contract(SandboxLaunchPlan, plan)
    design = validate_contract(DockerSandboxDesign, design)
    image = validate_contract(MockSandboxImage, image)
    if design.image_ref is None:
        raise ProviderUnavailableError()
    if (
        design.profile != plan.profile
        or image.image_ref != design.image_ref
        or image.platform != design.platform
        or image.declared_volumes
        or any(item not in ENVIRONMENT for item in image.environment)
    ):
        raise VerificationFailedError()
    profile = plan.profile
    limits = plan.limits

    def scratch(size: int) -> str:
        return f"rw,nosuid,nodev,noexec,size={size},uid={profile.uid},gid={profile.gid},mode=0700"

    body: dict[str, JsonValue] = {
        "Image": design.image_ref,
        "User": f"{profile.uid}:{profile.gid}",
        "Entrypoint": [RUNNER],
        "Cmd": [],
        "Env": list(ENVIRONMENT),
        "WorkingDir": "/workspace",
        "OpenStdin": True,
        "StdinOnce": True,
        "AttachStdin": True,
        "AttachStdout": True,
        "AttachStderr": True,
        "Tty": False,
        "NetworkDisabled": True,
        "ExposedPorts": {},
        "Volumes": {},
        "Healthcheck": {"Test": ["NONE"]},
        "StopSignal": "SIGTERM",
        # Docker StopTimeout is integral. Round down, never extend the grace budget.
        "StopTimeout": int(profile.kill_grace_seconds),
        "Labels": {"aegis.sandbox.plan": plan.checksum, "aegis.sandbox.profile": profile.checksum},
        "HostConfig": {
            "NetworkMode": "none",
            "ReadonlyRootfs": True,
            "Privileged": False,
            "CapDrop": ["ALL"],
            "CapAdd": [],
            "SecurityOpt": ["no-new-privileges"],
            # Omit seccomp override to inherit the daemon's default. A future
            # launcher must independently attest that the default is active.
            "Binds": [],
            "Mounts": [],
            "VolumesFrom": [],
            "Devices": [],
            "DeviceRequests": [],
            "PublishAllPorts": False,
            "PortBindings": {},
            "PidMode": "",
            "IpcMode": "private",
            "UTSMode": "",
            "UsernsMode": "",
            "CgroupnsMode": "private",
            "Memory": limits.memory_bytes,
            "MemorySwap": limits.memory_bytes,
            "NanoCpus": profile.cpu_millis * 1_000_000,
            "PidsLimit": limits.max_processes,
            "OomKillDisable": False,
            "Init": True,
            "ShmSize": profile.shm_bytes,
            "Tmpfs": {
                "/workspace": scratch(profile.workspace_bytes),
                "/tmp": scratch(profile.tmp_bytes),
            },
            "Ulimits": [
                {"Name": "core", "Soft": 0, "Hard": 0},
                {"Name": "nofile", "Soft": profile.nofile, "Hard": profile.nofile},
                {"Name": "cpu", "Soft": int(limits.cpu_seconds), "Hard": int(limits.cpu_seconds)},
            ],
            "AutoRemove": False,
            "RestartPolicy": {"Name": "no", "MaximumRetryCount": 0},
            "LogConfig": {"Type": "none", "Config": {}},
        },
    }
    return DockerCreatePreview(plan_checksum=plan.checksum, body=body)
