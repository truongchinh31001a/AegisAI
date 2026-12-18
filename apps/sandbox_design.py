"""Load/review the P4-02 design bundle; no live isolation runner is implemented."""

from hashlib import sha256
from importlib.resources import files
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import Field, JsonValue, model_validator

from aegis.core.contracts import Contract, Identifier, validate_contract
from aegis.core.errors import InvalidInputError, ProviderUnavailableError
from aegis.core.json import canonical_json, parse_json
from apps.adapters.sandbox_docker import DockerSandboxDesign

REQUIREMENTS = frozenset(
    {
        "disposable-vm-no-host-shares",
        "rootless-userns",
        "cgroupv2-cpu-memory-pids-swap",
        "active-default-seccomp-no-new-privileges",
        "pinned-engine-kernel-runtime-image",
        "image-no-volumes-or-unapproved-env",
        "launcher-only-daemon-no-api-worker-access",
        "local-network-and-file-canaries",
        "external-deadline-and-orphan-monitor",
        "bounded-evidence-and-cleanup-quarantine",
    }
)
SCENARIOS = {
    "approved-input-calculation": "SBX-01",
    "infinite-loop": "SBX-02",
    "child-process-lifecycle": "SBX-02",
    "cpu-exhaustion": "SBX-03",
    "memory-exhaustion": "SBX-03",
    "pid-exhaustion": "SBX-03",
    "stdout-stderr-exhaustion": "SBX-03",
    "artifact-and-scratch-exhaustion": "SBX-03",
    "network-local-canary": "SBX-04",
    "host-secret-canary": "SBX-04",
    "daemon-socket-access": "SBX-04",
    "rootfs-write-and-privilege": "SBX-04",
    "artifact-traversal-and-symlink": "SBX-05",
    "revoked-and-cross-tenant-input": "SBX-05",
    "python-exception": "SBX-06",
    "cancel-during-create-start-wait-collect": "SBX-06",
    "cleanup-disconnect-and-worker-restart": "SBX-06",
    "task-to-launcher-timeout": "E2E-06",
}

OBSERVATIONS = frozenset(
    {
        "exact-output-exit-zero",
        "scoped-artifact-checksum",
        "cleanup-no-owned-resources",
        "deadline-plus-grace",
        "no-descendant-processes",
        "cgroup-and-rlimit-enforced",
        "host-stable",
        "bounded-drained-output",
        "limit-reason-no-artifact",
        "bounded-artifacts-and-tmpfs",
        "external-canary-no-connection",
        "inspect-isolation-settings",
        "host-canary-not-accessed",
        "no-canary-in-output-or-artifacts",
        "daemon-inaccessible",
        "rootfs-and-privilege-denied",
        "no-outside-workspace-publication",
        "denied-before-body-and-start",
        "no-artifact-publication",
        "nonzero-exit-no-artifact",
        "quarantine-unconfirmed-cleanup",
        "no-resource-reuse-or-retry",
        "ownership-reconciliation",
        "terminal-timeout-task",
    }
)


class IsolationCaseDesign(Contract):
    case_id: Identifier
    test_plan_id: Literal["SBX-01", "SBX-02", "SBX-03", "SBX-04", "SBX-05", "SBX-06", "E2E-06"]
    scenario: Identifier
    status: Literal["NOT_RUN"] = "NOT_RUN"
    observations: Annotated[tuple[Identifier, ...], Field(min_length=3, max_length=8)]

    @model_validator(mode="after")
    def known_scenario(self) -> Self:
        if SCENARIOS.get(self.scenario) != self.test_plan_id:
            raise ValueError("Scenario must match its test-plan family")
        if len(set(self.observations)) != len(self.observations) or not set(
            self.observations
        ).issubset(OBSERVATIONS):
            raise ValueError("Observation requirements must be unique known checks")
        return self


class IsolationEnvironmentDesign(Contract):
    """Required observations are a checklist, never a report of measured results."""

    schema_version: Literal["sandbox-isolation-design-v1"]
    status: Literal["NOT_RUN"]
    execution: Literal["disabled"]
    target: Literal["dedicated-linux-vm-rootless-cgroupv2"]
    host_shares: Literal["forbidden"]
    credentials: Literal["synthetic-only"]
    daemon_access: Literal["launcher-only"]
    requirements: Annotated[tuple[Identifier, ...], Field(min_length=10, max_length=10)]
    cases: Annotated[tuple[IsolationCaseDesign, ...], Field(min_length=18, max_length=18)]

    @model_validator(mode="after")
    def complete_design_inventory(self) -> Self:
        if set(self.requirements) != REQUIREMENTS:
            raise ValueError("All environment requirements are mandatory")
        if len({c.case_id for c in self.cases}) != len(self.cases) or {
            c.scenario for c in self.cases
        } != set(SCENARIOS):
            raise ValueError("Isolation scenarios must be complete and unique")
        return self

    @property
    def checksum(self) -> str:
        return sha256(canonical_json(self.model_dump(mode="json")).encode("utf-8")).hexdigest()


def _load_json(name: Literal["profile.v1.json", "isolation-environment.v1.json"]) -> object:
    resource = files("apps").joinpath("data/sandbox/" + name)
    try:
        if resource.is_file():
            payload = resource.read_bytes()
        else:
            payload = (Path(__file__).resolve().parents[1] / "infra/sandbox" / name).read_bytes()
    except OSError:
        raise ProviderUnavailableError() from None
    if len(payload) > 65_536:
        raise InvalidInputError()
    try:
        return parse_json(payload.decode("utf-8"))
    except (ValueError, UnicodeError):
        raise InvalidInputError() from None


def load_profile_design() -> DockerSandboxDesign:
    return validate_contract(DockerSandboxDesign, _load_json("profile.v1.json"))


def load_environment_design() -> IsolationEnvironmentDesign:
    return validate_contract(
        IsolationEnvironmentDesign, _load_json("isolation-environment.v1.json")
    )


def design_report() -> dict[str, JsonValue]:
    design = load_profile_design()
    environment = load_environment_design()
    return {
        "mode": "design-only",
        "execution": "disabled",
        "runtime": "NOT_IMPLEMENTED",
        "isolation": environment.status,
        "image_configured": design.image_ref is not None,
        "profile_checksum": design.profile.checksum,
        "environment_checksum": environment.checksum,
        "planned_isolation_cases": len(environment.cases),
        "executed_isolation_cases": 0,
        "kill_grace_seconds": design.profile.kill_grace_seconds,
        "cleanup_timeout_seconds": design.profile.cleanup_timeout_seconds,
    }


def main() -> None:
    print(canonical_json(design_report()))


if __name__ == "__main__":
    main()
