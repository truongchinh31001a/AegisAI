"""Offline safeguards for pilot ownership, metrics, redaction and explicit selection."""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from pydantic import SecretStr

from aegis.core.config import Settings
from aegis.core.errors import ProviderUnavailableError, VerificationFailedError
from aegis.core.llm import LLMProvider, ModelMessage, ModelRequest, ModelResponse
from apps import llm
from apps.vllm_live import Pilot, metric
from apps.vllm_wsl_service import command, process_matches


def test_process_identity_uses_start_ticks_and_handles_process_names_with_spaces(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "123"
    folder.mkdir()
    fields = ["S"] + ["0"] * 18 + ["987"] + ["0"] * 5
    (folder / "stat").write_text("123 (worker with spaces) " + " ".join(fields))
    state = {"pid": 123, "start_ticks": "987"}
    assert process_matches(state, tmp_path)
    assert not process_matches({**state, "start_ticks": "988"}, tmp_path)
    fields[0] = "Z"
    (folder / "stat").write_text("123 (worker) " + " ".join(fields))
    assert not process_matches(state, tmp_path)


@pytest.mark.parametrize(
    "state",
    [
        {"pid": 0, "start_ticks": "1"},
        {"pid": True, "start_ticks": "1"},
        {"pid": 123, "start_ticks": 1},
        {"pid": 123, "start_ticks": "1"},
    ],
)
def test_invalid_missing_or_reused_process_is_not_signal_eligible(
    tmp_path: Path, state: dict[str, object]
) -> None:
    assert not process_matches(state, tmp_path)


def test_service_profile_is_local_single_api_server_and_never_contains_credentials(
    tmp_path: Path,
) -> None:
    args = command(tmp_path, 0.5)
    for flag, value in [
        ("--host", "127.0.0.1"),
        ("--api-server-count", "1"),
        ("--shutdown-timeout", "60"),
        ("--max-num-seqs", "2"),
    ]:
        assert args[args.index(flag) + 1] == value
    assert "--api-key" not in args and "--enable-scale-out" not in args
    assert "--enforce-eager" in args
    assert args[args.index("--max-log-len") + 1] == "0"


@pytest.mark.parametrize("budget", [0.0, 0.39, 0.66, float("nan")])
def test_service_budget_is_bounded(budget: float, tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        command(tmp_path, budget)


def test_metrics_do_not_treat_missing_or_other_names_as_zero() -> None:
    assert metric('vllm:num_requests_running{engine="0"} 2.0\n', "vllm:num_requests_running") == 2
    with pytest.raises(VerificationFailedError):
        metric('vllm:num_requests_waiting{engine="0"} 0.0\n', "vllm:num_requests_running")


def test_secret_is_redacted_and_pilot_logs_are_constrained_to_state_directory(
    tmp_path: Path,
) -> None:
    (tmp_path / "api-key").write_text("SYNTHETIC_PRIVATE_CANARY")
    (tmp_path / "service-state.json").write_text(json.dumps({"log": "/home/example/serve-one.log"}))
    (tmp_path / "serve-one.log").write_text("SYNTHETIC_PRIVATE_CANARY public event")
    pilot = Pilot(tmp_path, "offline")
    assert pilot.log() == "[REDACTED] public event"
    pilot.state["log"] = "/etc/passwd"
    with pytest.raises(VerificationFailedError):
        pilot.log()


def test_vllm_secret_is_not_exposed_in_configuration_output() -> None:
    settings = Settings(vllm_api_key=SecretStr("SYNTHETIC_PRIVATE_CANARY"))
    assert "SYNTHETIC_PRIVATE_CANARY" not in repr(settings)
    assert "SYNTHETIC_PRIVATE_CANARY" not in settings.model_dump_json()
    assert settings.llm_provider == "ollama"


@pytest.mark.asyncio
async def test_vllm_outage_is_one_attempt_and_never_implicitly_replayed_to_ollama(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    class Local:
        async def generate(self, request: ModelRequest) -> ModelResponse:
            nonlocal calls
            calls += 1
            raise ProviderUnavailableError(retryable=True)

    @asynccontextmanager
    async def local(settings: Settings) -> AsyncIterator[LLMProvider]:
        yield Local()

    @asynccontextmanager
    async def forbidden(settings: Settings) -> AsyncIterator[LLMProvider]:
        raise AssertionError("No implicit model switch/replay")
        yield Local()

    monkeypatch.setattr(llm, "vllm_provider", local)
    monkeypatch.setattr(llm, "ollama_provider", forbidden)
    with pytest.raises(ProviderUnavailableError):
        await llm.generate(
            Settings(llm_provider="vllm", llm_model="synthetic"),
            ModelRequest(
                model="synthetic", messages=(ModelMessage(role="user", content="synthetic"),)
            ),
        )
    assert calls == 1
