"""Windows-only probes fail before process or network operations on other platforms."""

import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from aegis.core.config import Settings
from apps.ollama_acceptance import OwnedDaemon, run_acceptance
from apps.ollama_console import main as console_main
from apps.ollama_r1_technical import owned_processes_exited

pytestmark = pytest.mark.parametrize("platform", ["linux", "darwin"])


@pytest.fixture
def daemon(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> OwnedDaemon:
    executable = tmp_path / "ollama.exe"
    executable.write_bytes(b"synthetic fixture; never executed")
    with monkeypatch.context() as context:
        context.setattr(sys, "platform", "win32")
        return OwnedDaemon(executable, tmp_path / "evidence.json")


def test_constructor_rejects_non_windows_with_valid_executable(
    daemon: OwnedDaemon, platform: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    with pytest.raises(ValueError, match="Windows ollama.exe"):
        OwnedDaemon(daemon.executable, daemon.output)


@pytest.mark.parametrize("method", ["start", "process_tree", "stop"])
def test_process_operations_reject_non_windows_before_subprocess_calls(
    daemon: OwnedDaemon, platform: str, method: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    process = Mock()
    process.poll.return_value = None
    daemon.process = process
    popen = Mock()
    run = Mock()
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(ValueError, match="requires Windows"):
        getattr(daemon, method)()
    popen.assert_not_called()
    run.assert_not_called()
    assert not list(daemon.output.parent.glob("*.log"))


def test_console_rejects_non_windows_before_reading_arguments(
    platform: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(sys, "argv", ["ollama_console.py"])
    with pytest.raises(ValueError, match="requires Windows"):
        console_main()


@pytest.mark.asyncio
async def test_acceptance_rejects_non_windows_before_starting_daemon(
    daemon: OwnedDaemon, platform: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = Mock()
    monkeypatch.setattr(daemon, "start", start)
    monkeypatch.setattr(sys, "platform", platform)
    with pytest.raises(ValueError, match="requires Windows"):
        await run_acceptance(daemon, Settings(), [])
    start.assert_not_called()


@pytest.mark.asyncio
async def test_exit_query_rejects_non_windows_before_running_powershell(
    platform: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = Mock()
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(sys, "platform", platform)
    with pytest.raises(ValueError, match="requires Windows"):
        await owned_processes_exited([123])
    run.assert_not_called()
