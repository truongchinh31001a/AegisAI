"""Static bundle integration and CLI; planned runtime cases stay NOT_RUN."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from aegis.core.contracts import validate_contract
from aegis.core.errors import InvalidInputError
from aegis.core.json import parse_json
from apps.sandbox_design import (
    REQUIREMENTS,
    SCENARIOS,
    IsolationEnvironmentDesign,
    design_report,
    load_environment_design,
    load_profile_design,
)

ROOT = Path(__file__).resolve().parents[2]


def test_versioned_bundle_matches_reviewed_defaults_without_image_or_live_results() -> None:
    profile = load_profile_design()
    environment = load_environment_design()
    source = parse_json((ROOT / "infra/sandbox/profile.v1.json").read_text(encoding="utf-8"))
    assert profile.model_dump(mode="json") == source
    assert profile.image_ref is None and profile.execution == "disabled"
    assert environment.status == "NOT_RUN" and environment.execution == "disabled"
    assert environment.target == "dedicated-linux-vm-rootless-cgroupv2"
    assert set(environment.requirements) == REQUIREMENTS
    assert {case.scenario for case in environment.cases} == set(SCENARIOS)
    assert {case.test_plan_id for case in environment.cases} == {
        "SBX-01",
        "SBX-02",
        "SBX-03",
        "SBX-04",
        "SBX-05",
        "SBX-06",
        "E2E-06",
    }
    assert len(environment.cases) == 18 and all(c.status == "NOT_RUN" for c in environment.cases)
    report = design_report()
    assert report["runtime"] == "NOT_IMPLEMENTED" and report["executed_isolation_cases"] == 0
    assert report["isolation"] == "NOT_RUN" and report["image_configured"] is False


@pytest.mark.parametrize(
    "kind",
    [
        "enabled",
        "pass",
        "host-share",
        "credentials",
        "daemon",
        "target",
        "requirement",
        "duplicate-requirement",
        "missing-case",
        "duplicate-case",
        "scenario",
        "family",
        "case-pass",
        "missing-observation",
        "unknown-observation",
    ],
)
def test_bundle_cannot_claim_acceptance_or_remove_isolation_requirements(kind: str) -> None:
    data = load_environment_design().model_dump(mode="json")
    if kind == "enabled":
        data["execution"] = "enabled"
    elif kind == "pass":
        data["status"] = "PASS"
    elif kind == "host-share":
        data["host_shares"] = "allowed"
    elif kind == "credentials":
        data["credentials"] = "production"
    elif kind == "daemon":
        data["daemon_access"] = "api-and-worker"
    elif kind == "target":
        data["target"] = "developer-host"
    elif kind == "requirement":
        data["requirements"].pop()
    elif kind == "duplicate-requirement":
        data["requirements"][0] = data["requirements"][1]
    elif kind == "missing-case":
        data["cases"].pop()
    elif kind == "duplicate-case":
        data["cases"][0] = data["cases"][1]
    elif kind == "scenario":
        data["cases"][0]["scenario"] = "run-arbitrary-host-code"
    elif kind == "family":
        data["cases"][0]["test_plan_id"] = "SBX-04"
    elif kind == "case-pass":
        data["cases"][0]["status"] = "PASS"
    elif kind == "missing-observation":
        data["cases"][0]["observations"].pop()
    else:
        data["cases"][0]["observations"][0] = "unreviewed-check"
    with pytest.raises(InvalidInputError):
        validate_contract(IsolationEnvironmentDesign, data)


class Resource:
    def __init__(self, payload: bytes) -> None:
        self.payload = payload

    def joinpath(self, name: str) -> "Resource":
        return self

    def is_file(self) -> bool:
        return True

    def read_bytes(self) -> bytes:
        return self.payload


@pytest.mark.parametrize(
    "payload",
    [
        b'{"execution":"disabled","execution":"enabled"}',
        b"{}" * 40_000,
        b'{"cpu":NaN}',
        b"\xff",
        b"{malformed",
        b"[]",
    ],
)
def test_bundle_loader_rejects_invalid_json_without_echoing_payload(
    payload: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("apps.sandbox_design.files", lambda name: Resource(payload))
    with pytest.raises(InvalidInputError) as exc:
        load_profile_design()
    assert "NaN" not in str(exc.value) and "malformed" not in str(exc.value)


def test_design_cli_reports_zero_execution() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "apps.sandbox_design"],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    report = json.loads(result.stdout)
    assert not result.stderr and report["mode"] == "design-only"
    assert report["execution"] == "disabled" and report["isolation"] == "NOT_RUN"
    assert report["planned_isolation_cases"] == 18 and report["executed_isolation_cases"] == 0
    assert report["kill_grace_seconds"] == 2 and report["cleanup_timeout_seconds"] == 5
