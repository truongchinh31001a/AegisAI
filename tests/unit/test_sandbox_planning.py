"""P4-02 metadata planning and fixed Docker rendering; no isolation measurements."""

import ast
from hashlib import sha256
from pathlib import Path

import pytest

from aegis.core.contracts import Principal, Role
from aegis.core.errors import (
    BudgetExceededError,
    ForbiddenError,
    InvalidInputError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.json import canonical_json
from aegis.core.mcp import MCPDataRef, MCPToolPin
from aegis.core.sandbox import ExecutionSpec
from aegis.core.sandbox_launcher import SandboxLaunchPlanner, SandboxLaunchProfile
from aegis.sandbox.planning import SandboxPlanner
from apps.adapters.sandbox_docker import (
    ENVIRONMENT,
    RUNNER,
    DockerSandboxDesign,
    MockSandboxImage,
    render_docker_create,
)
from apps.sandbox_design import load_profile_design
from apps.sandbox_smoke import demo_policy, demo_principal, demo_spec

IMAGE = "example.invalid/aegis-synthetic@sha256:" + "a" * 64
ROOT = Path(__file__).resolve().parents[2]


def spec(**changes: object) -> ExecutionSpec:
    return ExecutionSpec.model_validate(demo_spec().model_dump() | changes)


def reference() -> MCPDataRef:
    return MCPDataRef(
        tenant_id="A",
        snapshot_id="S1",
        tool_alias="bnpl.synthetic",
        call_id="call",
        request_hash="a" * 64,
        policy_version="sandbox-demo-v1",
        ref_id="a" * 32,
        checksum=sha256(b"{}").hexdigest(),
        size_bytes=2,
        pin=MCPToolPin(
            server_id="synthetic",
            server_version="v1",
            tool_name="read",
            tool_version="v1",
            descriptor_hash="b" * 64,
        ),
    )


def test_plan_is_metadata_only_with_exact_request_and_profile_pins() -> None:
    profile = SandboxLaunchProfile()
    planner: SandboxLaunchPlanner = SandboxPlanner(profile, policy=demo_policy())
    request = spec(code="invalid Python; never execute !@#")
    refs = (reference(),)
    plan = planner.plan(request, refs, demo_principal())
    expected = canonical_json(
        {
            "spec": request.model_dump(mode="json"),
            "input_refs": [reference().model_dump(mode="json")],
        }
    ).encode()
    assert plan.request_checksum == sha256(expected).hexdigest()
    assert plan.code_checksum == sha256(request.code.encode()).hexdigest()
    assert (
        plan.code_size_bytes == len(request.code.encode())
        and plan.profile_checksum == profile.checksum
    )
    assert plan.scope.tenant_id == "A" and plan.scope.snapshot_id == "S1"
    assert request.code not in plan.model_dump_json() and request.code not in repr(plan)
    assert not hasattr(planner, "run") and not hasattr(planner, "start")


@pytest.mark.parametrize(
    "kind", ["tenant", "user", "task", "snapshot", "policy", "viewer", "scope"]
)
def test_planning_requires_current_scoped_policy(kind: str) -> None:
    request = demo_spec()
    principal = demo_principal()
    if kind in {"tenant", "user", "task", "snapshot"}:
        request = spec(**{f"{kind}_id": "other"})
    elif kind == "policy":
        principal = principal.model_copy(update={"policy_version": "old"})
    else:
        principal = principal.model_copy(
            update={"roles": (Role.VIEWER,)} if kind == "viewer" else {"scopes": ()}
        )
    planner = SandboxPlanner(SandboxLaunchProfile(), policy=demo_policy())
    with pytest.raises(ForbiddenError):
        planner.plan(request, (), principal)


@pytest.mark.parametrize("kind", ["tenant_id", "snapshot_id", "policy_version"])
def test_mismatched_ref_metadata_is_denied_without_a_resolver(kind: str) -> None:
    planner = SandboxPlanner(SandboxLaunchProfile(), policy=demo_policy())
    with pytest.raises(ForbiddenError):
        planner.plan(
            demo_spec(), (reference().model_copy(update={kind: "other"}),), demo_principal()
        )


@pytest.mark.parametrize("count", [2, 17])
def test_duplicate_or_excess_ref_descriptors_rejected(count: int) -> None:
    with pytest.raises(InvalidInputError):
        SandboxPlanner(SandboxLaunchProfile(), policy=demo_policy()).plan(
            demo_spec(), (reference(),) * count, demo_principal()
        )


@pytest.mark.parametrize(
    "changes",
    [
        {"code": "😀", "limits": {"max_code_bytes": 3}},
        {"limits": {"timeout_seconds": 30.0, "max_input_bytes": 1_048_577}},
        {"limits": {"cpu_seconds": 11.0}},
        {"limits": {"max_stdout_bytes": 16_385}},
        {"limits": {"memory_bytes": 268_435_457}},
        {"limits": {"max_processes": 5}},
        {"limits": {"max_artifacts": 5}},
    ],
)
def test_planning_does_not_silently_enlarge_any_profile_cap(changes: dict[str, object]) -> None:
    with pytest.raises(BudgetExceededError):
        SandboxPlanner(SandboxLaunchProfile(), policy=demo_policy()).plan(
            spec(**changes), (), demo_principal()
        )


@pytest.mark.parametrize(
    "limits", [{"cpu_seconds": 1.5}, {"cpu_seconds": 0.5}, {"memory_bytes": 1}]
)
def test_unsupported_backend_budget_is_not_rounded_up(limits: dict[str, object]) -> None:
    with pytest.raises(InvalidInputError):
        SandboxPlanner(SandboxLaunchProfile(), policy=demo_policy()).plan(
            spec(limits=limits), (), demo_principal()
        )


def test_profile_bounded_plan_accepts_exact_smaller_limits() -> None:
    request = spec(
        limits={
            "cpu_seconds": 1.0,
            "memory_bytes": 67_108_864,
            "max_code_bytes": 4,
            "max_input_bytes": 2,
        },
        code="pass",
    )
    plan = SandboxPlanner(SandboxLaunchProfile(), policy=demo_policy()).plan(
        request, (reference(),), demo_principal()
    )
    assert plan.code_size_bytes == 4 and plan.limits.memory_bytes == 67_108_864


def test_pure_preview_enforces_all_fixed_hardening_options() -> None:
    design = DockerSandboxDesign(image_ref=IMAGE)
    plan = SandboxPlanner(design.profile, policy=demo_policy()).plan(
        demo_spec(), (), demo_principal()
    )
    preview = render_docker_create(plan, design, MockSandboxImage(image_ref=IMAGE))
    body = preview.body
    host = body["HostConfig"]
    assert isinstance(host, dict)
    assert body["Image"] == IMAGE and body["User"] == "10001:10001"
    assert body["Entrypoint"] == [RUNNER] and body["Cmd"] == []
    assert body["Env"] == list(ENVIRONMENT) and body["Volumes"] == {}
    assert body["NetworkDisabled"] is True and body["Tty"] is False
    assert body["Healthcheck"] == {"Test": ["NONE"]} and body["StopTimeout"] == 2
    assert host["ReadonlyRootfs"] is True and host["Privileged"] is False
    assert host["CapDrop"] == ["ALL"] and host["CapAdd"] == []
    assert host["SecurityOpt"] == ["no-new-privileges"] and host["NetworkMode"] == "none"
    assert host["Binds"] == host["Mounts"] == host["VolumesFrom"] == []
    assert host["Devices"] == host["DeviceRequests"] == []
    assert host["PortBindings"] == {} and host["PublishAllPorts"] is False
    assert host["PidMode"] == host["UTSMode"] == host["UsernsMode"] == ""
    assert host["IpcMode"] == host["CgroupnsMode"] == "private"
    assert host["Memory"] == host["MemorySwap"] == 268_435_456
    assert host["NanoCpus"] == 500_000_000 and host["PidsLimit"] == 4
    assert host["OomKillDisable"] is False and host["Init"] is True
    assert host["AutoRemove"] is False and host["RestartPolicy"] == {
        "Name": "no",
        "MaximumRetryCount": 0,
    }
    assert host["LogConfig"] == {"Type": "none", "Config": {}}
    assert host["Ulimits"] == [
        {"Name": "core", "Soft": 0, "Hard": 0},
        {"Name": "nofile", "Soft": 64, "Hard": 64},
        {"Name": "cpu", "Soft": 10, "Hard": 10},
    ]
    assert host["Tmpfs"] == {
        "/workspace": "rw,nosuid,nodev,noexec,size=8388608,uid=10001,gid=10001,mode=0700",
        "/tmp": "rw,nosuid,nodev,noexec,size=8388608,uid=10001,gid=10001,mode=0700",
    }
    assert preview.execution == "disabled" and preview.evidence == "synthetic-mock"
    assert preview.plan_checksum == plan.checksum


@pytest.mark.parametrize("kind", ["missing", "digest", "environment", "volume", "profile"])
def test_renderer_fails_closed_on_unconfigured_or_unsafe_mock_image(kind: str) -> None:
    design = DockerSandboxDesign(image_ref=IMAGE)
    plan = SandboxPlanner(design.profile, policy=demo_policy()).plan(
        demo_spec(), (), demo_principal()
    )
    image = MockSandboxImage(image_ref=IMAGE)
    if kind == "missing":
        design = load_profile_design()
    elif kind == "digest":
        image = image.model_copy(update={"image_ref": IMAGE.replace("a" * 64, "b" * 64)})
    elif kind == "environment":
        image = image.model_copy(update={"environment": ("SECRET=never-expose-canary",)})
    elif kind == "volume":
        image = image.model_copy(update={"declared_volumes": ("/host",)})
    else:
        design = design.model_copy(update={"profile": SandboxLaunchProfile(cpu_millis=600)})
    with pytest.raises(
        ProviderUnavailableError if kind == "missing" else VerificationFailedError
    ) as exc:
        render_docker_create(plan, design, image)
    assert "never-expose-canary" not in str(exc.value)


def test_preview_mutation_does_not_change_later_rendering_or_profile() -> None:
    design = DockerSandboxDesign(image_ref=IMAGE)
    plan = SandboxPlanner(design.profile, policy=demo_policy()).plan(
        demo_spec(), (), demo_principal()
    )
    image = MockSandboxImage(image_ref=IMAGE, environment=ENVIRONMENT)
    first = render_docker_create(plan, design, image)
    first.body["HostConfig"] = {"Privileged": True, "Binds": ["/:/host"]}
    next_body = render_docker_create(plan, design, image).body
    assert next_body["HostConfig"]["Privileged"] is False
    assert next_body["HostConfig"]["Binds"] == []


@pytest.mark.parametrize(
    "path",
    [
        "aegis/sandbox/planning.py",
        "apps/adapters/sandbox_docker.py",
        "apps/sandbox_design.py",
    ],
)
def test_design_modules_have_no_execution_or_transport_apis(path: str) -> None:
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    forbidden_imports = {"subprocess", "socket", "docker", "httpx", "requests", "ctypes", "os"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert not {a.name.split(".")[0] for a in node.names}.intersection(forbidden_imports)
        elif isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[0] not in forbidden_imports
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id not in {"eval", "exec", "compile", "__import__"}


def test_forged_boundary_values_are_revalidated_before_planning_or_rendering() -> None:
    with pytest.raises(InvalidInputError):
        SandboxPlanner(SandboxLaunchProfile().model_copy(update={"uid": 0}), policy=demo_policy())
    planner = SandboxPlanner(SandboxLaunchProfile(), policy=demo_policy())
    bad_principal: Principal = demo_principal().model_copy(update={"tenant_id": ""})
    with pytest.raises(InvalidInputError):
        planner.plan(demo_spec(), (), bad_principal)


def test_declared_input_size_is_bounded_without_materialization() -> None:
    ref = reference().model_copy(update={"size_bytes": 1_048_577})
    planner = SandboxPlanner(SandboxLaunchProfile(), policy=demo_policy())
    with pytest.raises(BudgetExceededError):
        planner.plan(demo_spec(), (ref,), demo_principal())


def test_revoked_policy_cannot_issue_another_plan_or_enable_an_existing_one() -> None:
    policy = demo_policy()
    planner = SandboxPlanner(SandboxLaunchProfile(), policy=policy)
    original = planner.plan(demo_spec(), (), demo_principal())
    policy.replace_grants(policy_version="sandbox-demo-v1")
    with pytest.raises(ForbiddenError):
        planner.plan(demo_spec(), (), demo_principal())
    assert original.execution == "disabled" and original.mode == "design-only"
