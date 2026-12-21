"""Evidence correlation cannot substitute another task/slot or startup for cancellation."""

import os
from pathlib import Path

import httpx
import pytest

from apps.ollama_acceptance import OwnedDaemon
from apps.ollama_r1_technical import (
    batch_cancel_proven,
    endpoint_unavailable,
    owned_processes_exited,
    task_events,
)


def test_cancel_and_release_must_match_task_and_slot() -> None:
    events = task_events(
        "\n".join(
            [
                "slot launch_slot_: id  0 | task 8 | processing task, is_child = 0",
                "slot launch_slot_: id  1 | task 17 | processing task, is_child = 0",
                "srv stop: cancel task, id_task = 8",
                "slot release: id  0 | task 8 | stop processing: n_tokens = 37",
                "srv update_slots: all slots are idle",
            ]
        )
    )
    assert events[(0, 8)] == {"start", "cancel", "release"}
    assert events[(1, 17)] == {"start"}


@pytest.mark.parametrize(
    "release",
    [
        "slot release: id  0 | task 9 | stop processing",
        "slot release: id  1 | task 8 | stop processing",
    ],
)
def test_unrelated_release_or_idle_does_not_prove_cancelled_task_ended(release: str) -> None:
    events = task_events(
        "slot launch_slot_: id  0 | task 8 | processing task\n"
        "srv stop: cancel task, id_task = 8\n" + release + "\nsrv update_slots: all slots are idle"
    )
    assert not any({"start", "cancel", "release"} <= states for states in events.values())


def test_natural_completion_does_not_prove_cancel_acknowledgement() -> None:
    events = task_events(
        "slot launch_slot_: id  0 | task 8 | processing task\n"
        "slot release: id  0 | task 8 | stop processing"
    )
    assert "cancel" not in events[(0, 8)]


@pytest.mark.asyncio
@pytest.mark.parametrize("ids", [[], [0], [-1], [True]])
async def test_process_query_never_uses_invalid_or_unowned_snapshot_values(ids: list[int]) -> None:
    with pytest.raises(ValueError):
        await owned_processes_exited(ids)


@pytest.mark.skipif(os.name != "nt", reason="Windows-only daemon manager")
def test_graceful_stop_cannot_signal_a_daemon_without_private_console(tmp_path: Path) -> None:
    executable = tmp_path / "ollama.exe"
    executable.write_bytes(b"synthetic fixture; never executed")
    daemon = OwnedDaemon(executable, tmp_path / "evidence.json")
    with pytest.raises(ValueError):
        daemon.graceful_stop()
    daemon.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["refused", "connect_timeout", "responding"])
async def test_shutdown_check_handles_windows_connect_deadlines(failure: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if failure == "refused":
            raise httpx.ConnectError("synthetic", request=request)
        if failure == "connect_timeout":
            raise httpx.ConnectTimeout("synthetic", request=request)
        return httpx.Response(200, json={"version": "synthetic"})

    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:1234", transport=httpx.MockTransport(handler)
    ) as client:
        assert await endpoint_unavailable(client) is (failure != "responding")


@pytest.mark.parametrize(
    "scenario",
    ["valid", "whole_batch_ran", "no_work_started", "not_idle", "not_cancelled", "no_control"],
)
def test_batch_cancel_needs_control_and_strictly_less_completed_work(scenario: str) -> None:
    control = {(0, index): {"start", "release"} for index in range(4)}
    cancelled = {(0, 10): {"start", "release"}}
    if scenario == "whole_batch_ran":
        cancelled = control
    elif scenario == "no_work_started":
        cancelled = {}
    elif scenario == "no_control":
        control = {}
    assert batch_cancel_proven(
        control,
        cancelled,
        4,
        client_cancelled=scenario != "not_cancelled",
        idle=scenario != "not_idle",
    ) is (scenario == "valid")
