"""Staging transaction tests without Docker, model downloads or live inference."""

import json
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from apps.staging import (
    DeploymentError,
    DeploymentState,
    Release,
    Staging,
    deployment_lock,
    main,
    run_command,
    smoke,
    verify_models,
)

ROOT = Path(__file__).resolve().parents[2]


def release(name: str = "first", **changes: object) -> Release:
    return Release.model_validate(
        {
            "release_id": name,
            "git_commit": "a" * 40,
            "api_image": "ghcr.io/example/api@sha256:" + "b" * 64,
            "ollama_image": "ollama/ollama@sha256:" + "c" * 64,
            "generation": {"name": "qwen3:4b", "digest": "d" * 64},
            "embedding": {"name": "qwen3-embedding:0.6b", "digest": "e" * 64},
            **changes,
        }
    )


class Host:
    def __init__(self) -> None:
        self.calls: list[tuple[list[str], dict[str, str], int]] = []
        self.checks: list[str] = []
        self.fail_commands: set[str] = set()
        self.fail_smokes: set[str] = set()

    def run(self, args: list[str], env: dict[str, str], timeout: int) -> str:
        self.calls.append((args, env, timeout))
        if any(failure in args for failure in self.fail_commands):
            raise DeploymentError("synthetic Docker failure")
        return ""

    def check(self, candidate: Release) -> None:
        self.checks.append(candidate.release_id)
        if candidate.release_id in self.fail_smokes:
            raise DeploymentError("synthetic smoke failure")


@pytest.fixture
def staging(tmp_path: Path) -> tuple[Staging, Host]:
    host = Host()
    return Staging(tmp_path / "state", runner=host.run, check=host.check), host


@pytest.mark.parametrize(
    "changes",
    [
        {"release_id": "../escape"},
        {"release_id": "INVALID"},
        {"git_commit": "main"},
        {"api_image": "example:latest"},
        {"ollama_image": "ollama/ollama:latest"},
        {"api_image": "example@sha256:" + "z" * 64},
        {"api_port": 80},
        {"api_port": True},
        {"embedding_dimensions": 0},
        {"gpu": "false"},
        {"generation": {"name": "qwen3:4b\nEVIL=yes", "digest": "d" * 64}},
        {"generation": {"name": "qwen3:4b", "digest": "d" * 12}},
        {"schema_version": 2},
        {"secret": "SYNTHETIC_CANARY"},
    ],
)
def test_invalid_or_mutable_release_is_rejected(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        release(**changes)


def test_success_archives_compose_and_only_then_commits_state(
    staging: tuple[Staging, Host],
) -> None:
    deployment, host = staging
    first = release()
    deployment.deploy(first, ROOT)
    assert deployment.state() == DeploymentState(current=first)
    assert host.checks == ["first"]
    assert (deployment.folder / "releases/first/compose.staging.yaml").read_bytes() == (
        ROOT / "compose.staging.yaml"
    ).read_bytes()
    assert any("pull" in args and "ollama" in args for args, _, _ in host.calls)
    assert sum("models" in args for args, _, _ in host.calls) == 2
    assert not (deployment.folder / "deploy.lock").exists()


def test_failed_upgrade_restores_previous_images_models_and_configuration(
    staging: tuple[Staging, Host],
) -> None:
    deployment, host = staging
    first, second = release(), release("second", api_port=18001, gpu=False)
    deployment.deploy(first, ROOT)
    before = len(host.calls)
    host.fail_smokes.add("second")
    with pytest.raises(DeploymentError, match="prior release restored"):
        deployment.deploy(second, ROOT)
    assert deployment.state() == DeploymentState(current=first)
    assert host.checks == ["first", "second", "first"]
    calls = host.calls[before:]
    rollback_calls = [(args, env) for args, env, _ in calls if env["RELEASE_ID"] == "first"]
    assert rollback_calls
    assert all(
        env["API_IMAGE"] == first.api_image and env["API_PORT"] == "18000"
        for _, env in rollback_calls
    )
    assert all("--volumes" not in args and "-v" not in args for args, _, _ in calls)
    assert not any("pull" in args for args, _ in rollback_calls)
    assert all(
        any("compose.staging.gpu.yaml" in value for value in args) for args, _ in rollback_calls
    )


def test_first_release_failure_stops_stack_without_deleting_volume(
    staging: tuple[Staging, Host],
) -> None:
    deployment, host = staging
    host.fail_smokes.add("first")
    with pytest.raises(DeploymentError, match="first stack stopped"):
        deployment.deploy(release(), ROOT)
    assert deployment.state() == DeploymentState()
    assert "down" in host.calls[-1][0]
    assert "--volumes" not in host.calls[-1][0]


def test_pull_failure_does_not_change_stack_or_release_state(staging: tuple[Staging, Host]) -> None:
    deployment, host = staging
    deployment.deploy(release(), ROOT)
    before = len(host.calls)
    host.fail_commands.add("pull")
    with pytest.raises(DeploymentError):
        deployment.deploy(release("second"), ROOT)
    assert deployment.state() == DeploymentState(current=release())
    assert not any("stop" in args or "up" in args for args, _, _ in host.calls[before:])


def test_failed_rollback_keeps_pending_journal_and_blocks_next_deploy(
    staging: tuple[Staging, Host],
) -> None:
    deployment, host = staging
    first, second = release(), release("second")
    deployment.deploy(first, ROOT)
    host.fail_smokes.update({"first", "second"})
    with pytest.raises(DeploymentError, match="pending state retained"):
        deployment.deploy(second, ROOT)
    assert deployment.state() == DeploymentState(current=first, pending=second)
    before = len(host.calls)
    with pytest.raises(DeploymentError, match="interrupted"):
        deployment.deploy(release("third"), ROOT)
    assert len(host.calls) == before
    host.fail_smokes.clear()
    deployment.rollback()
    assert deployment.state() == DeploymentState(current=first)


def test_manual_rollback_rechecks_and_swaps_successful_releases(
    staging: tuple[Staging, Host],
) -> None:
    deployment, host = staging
    first, second = release(), release("second")
    deployment.deploy(first, ROOT)
    deployment.deploy(second, ROOT)
    before = len(host.calls)
    deployment.rollback()
    assert deployment.state() == DeploymentState(current=first, previous=second)
    assert host.checks == ["first", "second", "first"]
    assert not any("pull" in args for args, _, _ in host.calls[before:])


def test_rollback_without_previous_does_not_mutate_stack(staging: tuple[Staging, Host]) -> None:
    deployment, host = staging
    with pytest.raises(DeploymentError, match="No previous"):
        deployment.rollback()
    assert not host.calls


def test_lock_rejects_concurrent_deploy_and_is_released_after_exception(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="test failure"), deployment_lock(tmp_path):
        with pytest.raises(DeploymentError, match="locked"), deployment_lock(tmp_path):
            pytest.fail("lock must be exclusive")
        raise RuntimeError("test failure")
    assert not (tmp_path / "deploy.lock").exists()


def test_inherited_compose_settings_cannot_override_release(
    staging: tuple[Staging, Host], monkeypatch: pytest.MonkeyPatch
) -> None:
    deployment, host = staging
    monkeypatch.setenv("COMPOSE_FILE", "evil.yaml")
    monkeypatch.setenv("API_IMAGE", "evil:latest")
    monkeypatch.setenv("RELEASE_ID", "evil")
    deployment.deploy(release(), ROOT)
    assert all(
        "COMPOSE_FILE" not in env and env["API_IMAGE"] == release().api_image
        for _, env, _ in host.calls
    )


def test_release_id_cannot_overwrite_an_archived_release(staging: tuple[Staging, Host]) -> None:
    deployment, host = staging
    deployment.deploy(release(), ROOT)
    before = len(host.calls)
    with pytest.raises(FileExistsError):
        deployment.deploy(release(), ROOT)
    assert len(host.calls) == before


def test_corrupt_state_and_archive_fail_before_docker_mutation(
    staging: tuple[Staging, Host],
) -> None:
    deployment, host = staging
    deployment.deploy(release(), ROOT)
    deployment.deploy(release("second"), ROOT)
    (deployment.folder / "releases/first/release.json").write_text(
        release("other").model_dump_json()
    )
    before = len(host.calls)
    with pytest.raises(DeploymentError, match="Rollback failed"):
        deployment.rollback()
    assert len(host.calls) == before
    (deployment.folder / "state.json").write_text("not JSON")
    with pytest.raises(ValidationError):
        deployment.deploy(release("third"), ROOT)
    assert len(host.calls) == before


@pytest.mark.parametrize(
    "bad_inventory",
    [
        {},
        {"models": None},
        {"models": []},
        {"models": [{"name": "qwen3:4b", "digest": "f" * 64}]},
        {"models": [{"name": "qwen3:4b", "digest": "d" * 64, "remote_host": "cloud.example"}]},
    ],
)
def test_missing_changed_or_cloud_models_fail_pin_check(bad_inventory: dict[str, object]) -> None:
    with httpx.Client(
        base_url="http://ollama",
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=bad_inventory)),
    ) as client:
        with pytest.raises(DeploymentError):
            verify_models(client, (release().generation, release().embedding))


def test_model_inventory_requires_exact_unique_local_digests() -> None:
    pins = (release().generation, release().embedding)
    inventory = {"models": [pin.model_dump() for pin in pins]}
    with httpx.Client(
        base_url="http://ollama",
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=inventory)),
    ) as client:
        verify_models(client, pins)
        inventory["models"].append(pins[0].model_dump())
        with pytest.raises(DeploymentError):
            verify_models(client, pins)


def smoke_client(
    *,
    version: str = "first",
    answer: str = "Xin chào",
    model: str = "qwen3:4b",
    ask_status: int = 200,
) -> httpx.Client:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(
                200, json={"status": "ok", "service": "aegis-ai", "version": version}
            )
        if request.url.path == "/ready":
            return httpx.Response(200, json={"status": "ready"})
        assert request.method == "POST" and request.url.path == "/ask"
        assert set(json.loads(request.content)) == {"question"}
        return httpx.Response(
            ask_status,
            json={
                "answer": answer,
                "provider": "ollama",
                "model": model,
                "usage": {},
                "verification_status": "unverified",
            },
        )

    return httpx.Client(base_url="http://127.0.0.1", transport=httpx.MockTransport(respond))


def test_smoke_validates_health_ready_and_real_generation_contract() -> None:
    with smoke_client() as client:
        smoke(release(), client=client)


@pytest.mark.parametrize(
    "changes",
    [
        {"version": "stale"},
        {"answer": " "},
        {"model": "other:latest"},
        {"ask_status": 503},
    ],
)
def test_smoke_rejects_wrong_release_empty_answers_and_generation_errors(
    changes: dict[str, str | int],
) -> None:
    with smoke_client(**changes) as client:  # type: ignore[arg-type]
        with pytest.raises((DeploymentError, httpx.HTTPError)):
            smoke(release(), client=client)


def test_smoke_readiness_deadline_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("apps.staging.sleep", lambda _: None)
    ticks = iter([0.0, 0.0, 2.0, 2.0])
    monkeypatch.setattr("apps.staging.monotonic", lambda: next(ticks))

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(
                200, json={"status": "ok", "service": "aegis-ai", "version": "first"}
            )
        return httpx.Response(503)

    with httpx.Client(
        base_url="http://127.0.0.1", transport=httpx.MockTransport(respond)
    ) as client:
        with pytest.raises(DeploymentError, match="timed out"):
            smoke(release(), client=client, timeout=1)


def test_release_example_cannot_accidentally_be_deployed() -> None:
    with pytest.raises(ValidationError):
        Release.model_validate_json((ROOT / "infra/staging/release.example.json").read_text())


def test_staging_does_not_modify_process_environment(staging: tuple[Staging, Host]) -> None:
    before = dict(os.environ)
    staging[0].deploy(release(), ROOT)
    assert dict(os.environ) == before


@pytest.mark.parametrize("failure_stage", ["up", "models"])
def test_startup_and_model_pin_failures_trigger_rollback(
    staging: tuple[Staging, Host], failure_stage: str
) -> None:
    deployment, host = staging
    first = release()
    deployment.deploy(first, ROOT)

    def fail_candidate(args: list[str], env: dict[str, str], timeout: int) -> str:
        if env["RELEASE_ID"] == "second" and failure_stage in args:
            raise DeploymentError("synthetic startup or model verification failure")
        return host.run(args, env, timeout)

    deployment.runner = fail_candidate
    with pytest.raises(DeploymentError, match="prior release restored"):
        deployment.deploy(release("second"), ROOT)
    assert deployment.state() == DeploymentState(current=first)
    assert host.checks == ["first", "first"]


def test_failed_manual_rollback_stops_api_and_can_recover_last_current(
    staging: tuple[Staging, Host],
) -> None:
    deployment, host = staging
    first, second = release(), release("second")
    deployment.deploy(first, ROOT)
    deployment.deploy(second, ROOT)
    host.fail_smokes.add("first")
    with pytest.raises(DeploymentError, match="Rollback failed"):
        deployment.rollback()
    assert deployment.state() == DeploymentState(current=second, previous=first, pending=first)
    assert host.calls[-1][0][-2:] == ["stop", "api"]
    deployment.rollback()
    assert deployment.state() == DeploymentState(current=second, previous=first)


def test_crash_during_first_release_requires_cleanup_before_new_deploy(
    staging: tuple[Staging, Host],
) -> None:
    deployment, host = staging
    deployment.folder.mkdir()
    deployment.snapshot(release(), ROOT)
    deployment.save(DeploymentState(pending=release()))
    deployment.rollback()
    assert deployment.state() == DeploymentState()
    assert "down" in host.calls[-1][0]


@pytest.mark.parametrize("timeout", [0, -1, 901, float("inf"), float("nan")])
def test_smoke_rejects_unbounded_or_invalid_deadlines(timeout: float) -> None:
    with pytest.raises(DeploymentError, match="timeout"):
        smoke(release(), timeout=timeout)


@pytest.mark.parametrize("bad_ready", [True, False])
def test_smoke_rejects_malformed_readiness_and_missing_verification_label(bad_ready: bool) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(
                200, json={"status": "ok", "service": "aegis-ai", "version": "first"}
            )
        if request.url.path == "/ready":
            return httpx.Response(200, json=[] if bad_ready else {"status": "ready"})
        return httpx.Response(
            200,
            json={"answer": "hello", "model": "qwen3:4b", "provider": "ollama", "usage": {}},
        )

    with httpx.Client(
        base_url="http://127.0.0.1", transport=httpx.MockTransport(respond)
    ) as client:
        with pytest.raises(DeploymentError):
            smoke(release(), client=client)


def test_subprocess_errors_do_not_disclose_captured_output(monkeypatch: pytest.MonkeyPatch) -> None:
    def failure(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.CalledProcessError(1, ["docker"], stderr="SYNTHETIC_PRIVATE_CANARY")

    monkeypatch.setattr("apps.staging.subprocess.run", failure)
    with pytest.raises(DeploymentError) as error:
        run_command(["docker", "info"], {}, 10)
    assert "SYNTHETIC_PRIVATE_CANARY" not in str(error.value)


def test_cli_manifest_round_trip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    expected = release(gpu=False)
    output = tmp_path / "release.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "staging",
            "manifest",
            "--release-id",
            expected.release_id,
            "--git-commit",
            expected.git_commit,
            "--api-image",
            expected.api_image,
            "--ollama-image",
            expected.ollama_image,
            "--generation-model",
            expected.generation.name,
            "--generation-digest",
            expected.generation.digest,
            "--embedding-model",
            expected.embedding.name,
            "--embedding-digest",
            expected.embedding.digest,
            "--cpu",
            "--output",
            str(output),
        ],
    )
    main()
    assert Release.model_validate_json(output.read_text()) == expected


def test_cli_rejects_example_without_exposing_validation_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "staging",
            "deploy",
            "--state-dir",
            str(tmp_path),
            "--release",
            str(ROOT / "infra/staging/release.example.json"),
        ],
    )
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 1
    assert "REPLACE_WITH" not in capsys.readouterr().err
    assert not (tmp_path / "state.json").exists()
