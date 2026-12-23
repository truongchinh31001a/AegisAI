"""Single-host staging releases, bounded smoke checks and recoverable rollback.

Infrastructure stays in the application layer. No IO happens at import time.
The state directory and its archived Compose files belong to a trusted operator.
"""

import argparse
import json
import math
import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from time import monotonic, sleep
from typing import Annotated, Literal, Protocol

import httpx
from pydantic import Field, StringConstraints

from aegis.core.contracts import SHA256, Contract
from apps.api.qa import AskResponse

type ReleaseID = Annotated[
    str, StringConstraints(strict=True, max_length=63, pattern=r"^[a-z0-9][a-z0-9-]*$")
]
type ImagePin = Annotated[
    str,
    StringConstraints(
        strict=True,
        pattern=r"^[a-z0-9][a-z0-9./:_-]*@sha256:[0-9a-f]{64}$",
    ),
]
type ModelName = Annotated[
    str,
    StringConstraints(
        strict=True, max_length=200, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._/-]*:[a-zA-Z0-9._-]+$"
    ),
]


class ModelPin(Contract):
    name: ModelName
    digest: SHA256


class Release(Contract):
    schema_version: Literal[1] = 1
    release_id: ReleaseID
    git_commit: Annotated[str, StringConstraints(strict=True, pattern=r"^[0-9a-f]{40}$")]
    api_image: ImagePin
    ollama_image: ImagePin
    generation: ModelPin
    embedding: ModelPin
    embedding_dimensions: int = Field(default=1024, strict=True, ge=1, le=4096)
    api_port: int = Field(default=18000, strict=True, ge=1024, le=65535)
    gpu: bool = Field(default=True, strict=True)

    def environment(self) -> dict[str, str]:
        return {
            "API_IMAGE": self.api_image,
            "OLLAMA_IMAGE": self.ollama_image,
            "RELEASE_ID": self.release_id,
            "API_PORT": str(self.api_port),
            "GENERATION_MODEL": self.generation.name,
            "EMBEDDING_MODEL": self.embedding.name,
            "EMBEDDING_DIMENSIONS": str(self.embedding_dimensions),
        }


class DeploymentState(Contract):
    current: Release | None = None
    previous: Release | None = None
    # Written before changing containers; retained on failed/interrupted recovery.
    pending: Release | None = None


class DeploymentError(RuntimeError):
    """Operator-safe error; subprocess output and model answers are never echoed."""


class CommandRunner(Protocol):
    def __call__(self, args: list[str], env: dict[str, str], timeout: int) -> str: ...


def run_command(args: list[str], env: dict[str, str], timeout: int) -> str:
    try:
        return subprocess.run(
            args,
            env=env,
            check=True,
            capture_output=True,
            text=True,
            timeout=timeout,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        raise DeploymentError(
            "Docker command failed or timed out; inspect the host locally"
        ) from None


def verify_models(client: httpx.Client, pins: tuple[ModelPin, ModelPin]) -> None:
    response = client.get("/api/tags", timeout=10)
    response.raise_for_status()
    data = response.json()
    rows = data.get("models") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise DeploymentError("Invalid Ollama model inventory")
    for pin in pins:
        matches = [row for row in rows if isinstance(row, dict) and row.get("name") == pin.name]
        if (
            len(matches) != 1
            or matches[0].get("digest") != pin.digest
            or matches[0].get("remote_host")
            or matches[0].get("remote_model")
        ):
            raise DeploymentError("Installed model does not match the local release pin")


def smoke(release: Release, *, client: httpx.Client | None = None, timeout: float = 480) -> None:
    """Probe the published host port, wait for real warm-up, then generate once."""
    if not math.isfinite(timeout) or timeout <= 0 or timeout > 900:
        raise DeploymentError("Smoke timeout must be between zero and 900 seconds")
    if client is None:
        with httpx.Client(
            base_url=f"http://127.0.0.1:{release.api_port}",
            trust_env=False,
            follow_redirects=False,
        ) as local:
            smoke(release, client=local, timeout=timeout)
        return
    deadline = monotonic() + timeout
    health = client.get("/health", timeout=min(5, timeout))
    health.raise_for_status()
    body = health.json()
    if (
        not isinstance(body, dict)
        or body.get("status") != "ok"
        or body.get("service") != "aegis-ai"
        or body.get("version") != release.release_id
    ):
        raise DeploymentError("Health endpoint does not identify the requested release")
    while True:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise DeploymentError("Readiness smoke timed out")
        try:
            ready = client.get("/ready", timeout=min(5, remaining))
            if ready.status_code == 200:
                readiness = ready.json()
                if not isinstance(readiness, dict) or readiness.get("status") != "ready":
                    raise DeploymentError("Invalid readiness response")
                break
            if ready.status_code != 503:
                raise DeploymentError("Unexpected readiness status")
        except httpx.TransportError:
            pass
        sleep(min(2, max(0, deadline - monotonic())))
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise DeploymentError("Generation smoke deadline exceeded")
    result = client.post(
        "/ask",
        json={"question": "Đây là kiểm tra kết nối. Hãy chào ngắn gọn bằng tiếng Việt."},
        timeout=min(95, remaining),
    )
    result.raise_for_status()
    payload = result.json()
    if not isinstance(payload, dict) or payload.get("verification_status") != "unverified":
        raise DeploymentError("Generation smoke is missing the unverified-answer label")
    answer = AskResponse.model_validate(payload)
    if (
        not answer.answer.strip()
        or answer.provider != "ollama"
        or answer.model != release.generation.name
    ):
        raise DeploymentError("Generation smoke returned an empty answer or unexpected model")


class SmokeCheck(Protocol):
    def __call__(self, release: Release) -> None: ...


def atomic_json(path: Path, value: Contract) -> None:
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(value.model_dump_json(indent=2) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)


@contextmanager
def deployment_lock(folder: Path) -> Iterator[None]:
    folder.mkdir(parents=True, exist_ok=True)
    lock = folder / "deploy.lock"
    try:
        descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise DeploymentError(
            "Deployment locked; inspect any interrupted run before recovery"
        ) from None
    try:
        os.write(descriptor, str(os.getpid()).encode("ascii"))
        os.close(descriptor)
        yield
    finally:
        lock.unlink()


class Staging:
    def __init__(
        self,
        folder: Path,
        *,
        runner: CommandRunner = run_command,
        check: SmokeCheck = smoke,
    ) -> None:
        self.folder = folder.resolve()
        self.runner = runner
        self.check = check

    def state(self) -> DeploymentState:
        path = self.folder / "state.json"
        return (
            DeploymentState.model_validate_json(path.read_text(encoding="utf-8"))
            if path.exists()
            else DeploymentState()
        )

    def save(self, state: DeploymentState) -> None:
        atomic_json(self.folder / "state.json", state)

    def snapshot(self, release: Release, source: Path) -> None:
        destination = self.folder / "releases" / release.release_id
        destination.mkdir(parents=True, exist_ok=False)
        for name in ("compose.staging.yaml", "compose.staging.gpu.yaml"):
            (destination / name).write_bytes((source / name).read_bytes())
        atomic_json(destination / "release.json", release)
        (destination / "release.env").write_text(
            "".join(f"{key}={value}\n" for key, value in release.environment().items()),
            encoding="utf-8",
        )

    def compose(self, release: Release, *arguments: str, timeout: int = 180) -> str:
        snapshot = self.folder / "releases" / release.release_id
        archived = Release.model_validate_json(
            (snapshot / "release.json").read_text(encoding="utf-8")
        )
        if archived != release:
            raise DeploymentError("Archived release does not match deployment state")
        args = [
            "docker",
            "compose",
            "--project-name",
            "aegis-staging",
            "--env-file",
            str(snapshot / "release.env"),
            "-f",
            str(snapshot / "compose.staging.yaml"),
        ]
        if release.gpu:
            args.extend(["-f", str(snapshot / "compose.staging.gpu.yaml")])
        # Host .env and COMPOSE_* settings must not silently alter a release.
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.upper().startswith("COMPOSE_")
        }
        env.update(release.environment())
        return self.runner([*args, *arguments], env, timeout)

    def verify(self, release: Release, *, running: bool) -> None:
        command = (
            ("exec", "-T", "api")
            if running
            else ("run", "--rm", "--no-deps", "--pull", "never", "api")
        )
        self.compose(
            release,
            *command,
            "python",
            "-m",
            "apps.staging",
            "models",
            "--generation-digest",
            release.generation.digest,
            "--embedding-digest",
            release.embedding.digest,
        )

    def activate(self, release: Release, *, pull_models: bool) -> None:
        self.compose(release, "stop", "api")
        self.compose(
            release, "up", "-d", "--pull", "never", "--wait", "--wait-timeout", "90", "ollama"
        )
        if pull_models:
            for pin in (release.generation, release.embedding):
                self.compose(
                    release, "exec", "-T", "ollama", "ollama", "pull", pin.name, timeout=1800
                )
        # A rollback never pulls mutable model tags from a registry.
        self.verify(release, running=False)
        self.compose(
            release,
            "up",
            "-d",
            "--pull",
            "never",
            "--no-deps",
            "--wait",
            "--wait-timeout",
            "90",
            "api",
        )
        self.check(release)
        self.verify(release, running=True)

    def recover(self, state: DeploymentState) -> None:
        if state.pending is None:
            raise DeploymentError("No interrupted deployment to recover")
        if state.current is None:
            self.compose(state.pending, "down", "--timeout", "120")
        else:
            self.activate(state.current, pull_models=False)
        self.save(DeploymentState(current=state.current, previous=state.previous))

    def halt(self, release: Release) -> None:
        """Best effort: do not leave an unaccepted API serving after failed recovery."""
        try:
            self.compose(release, "stop", "api")
        except Exception:
            pass  # The journal remains pending, even when the Docker daemon is lost.

    def deploy(self, release: Release, source: Path) -> None:
        with deployment_lock(self.folder):
            state = self.state()
            if state.pending is not None:
                raise DeploymentError(
                    "An interrupted deployment requires rollback before deploying"
                )
            self.snapshot(release, source)
            self.compose(release, "config", "--quiet")
            # Pull failures cannot replace the running stack or its state.
            self.compose(release, "pull", timeout=900)
            pending = DeploymentState(
                current=state.current, previous=state.previous, pending=release
            )
            self.save(pending)
            try:
                self.activate(release, pull_models=True)
                self.save(DeploymentState(current=release, previous=state.current))
            except Exception:
                try:
                    self.recover(pending)
                except Exception:
                    # Keep the journal for explicit operator recovery and fail the job.
                    self.halt(state.current if state.current is not None else release)
                    raise DeploymentError(
                        "Deployment and rollback failed; pending state retained"
                    ) from None
                raise DeploymentError(
                    "Deployment failed; prior release restored (or first stack stopped)"
                ) from None

    def rollback(self) -> None:
        with deployment_lock(self.folder):
            state = self.state()
            if state.pending is not None:
                try:
                    self.recover(state)
                except Exception:
                    self.halt(state.current if state.current is not None else state.pending)
                    raise DeploymentError("Recovery failed; pending state retained") from None
                return
            if state.previous is None:
                raise DeploymentError("No previous successful release to roll back to")
            self.save(
                DeploymentState(
                    current=state.current, previous=state.previous, pending=state.previous
                )
            )
            try:
                self.activate(state.previous, pull_models=False)
            except Exception:
                self.halt(state.previous)
                raise DeploymentError("Rollback failed; pending state retained") from None
            self.save(DeploymentState(current=state.previous, previous=state.current))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    manifest = commands.add_parser("manifest", help="Create a validated release manifest")
    for name in (
        "release-id",
        "git-commit",
        "api-image",
        "ollama-image",
        "generation-model",
        "generation-digest",
        "embedding-model",
        "embedding-digest",
    ):
        manifest.add_argument(f"--{name}", required=True)
    manifest.add_argument("--embedding-dimensions", type=int, default=1024)
    manifest.add_argument("--api-port", type=int, default=18000)
    manifest.add_argument("--cpu", action="store_true")
    manifest.add_argument("--output", type=Path, required=True)
    for name in ("deploy", "rollback"):
        command = commands.add_parser(name)
        command.add_argument("--state-dir", type=Path, required=True)
        if name == "deploy":
            command.add_argument("--release", type=Path, required=True)
            command.add_argument("--source-dir", type=Path, default=Path.cwd())
    probe = commands.add_parser("smoke")
    probe.add_argument("--release", type=Path, required=True)
    models = commands.add_parser("models", help="Internal container model-pin check")
    models.add_argument("--generation-digest", required=True)
    models.add_argument("--embedding-digest", required=True)
    args = parser.parse_args()
    try:
        if args.command == "manifest":
            release = Release(
                release_id=args.release_id,
                git_commit=args.git_commit,
                api_image=args.api_image,
                ollama_image=args.ollama_image,
                generation=ModelPin(name=args.generation_model, digest=args.generation_digest),
                embedding=ModelPin(name=args.embedding_model, digest=args.embedding_digest),
                embedding_dimensions=args.embedding_dimensions,
                api_port=args.api_port,
                gpu=not args.cpu,
            )
            args.output.parent.mkdir(parents=True, exist_ok=True)
            atomic_json(args.output, release)
        elif args.command == "models":
            pins = (
                ModelPin(name=os.environ["LLM_MODEL"], digest=args.generation_digest),
                ModelPin(name=os.environ["OLLAMA_EMBEDDING_MODEL"], digest=args.embedding_digest),
            )
            with httpx.Client(
                base_url="http://ollama:11434", trust_env=False, follow_redirects=False
            ) as client:
                verify_models(client, pins)
        elif args.command == "rollback":
            Staging(args.state_dir).rollback()
        else:
            release = Release.model_validate_json(args.release.read_text(encoding="utf-8"))
            if args.command == "deploy":
                Staging(args.state_dir).deploy(release, args.source_dir)
            else:
                smoke(release)
    except (DeploymentError, OSError, ValueError, KeyError, httpx.HTTPError) as error:
        message = (
            str(error)
            if isinstance(error, DeploymentError)
            else "Invalid input or staging operation failed; inspect the host locally"
        )
        print(json.dumps({"status": "failed", "message": message}), file=sys.stderr)
        raise SystemExit(1) from None
    print(json.dumps({"status": "passed", "operation": args.command}))


if __name__ == "__main__":
    main()
