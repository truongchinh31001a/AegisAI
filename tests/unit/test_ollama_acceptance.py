"""Offline assertions about evidence classification; never live acceptance claims."""

import json
from copy import deepcopy
from pathlib import Path

import httpx
import pytest

from aegis.core.config import Settings
from apps.ollama_acceptance import OwnedDaemon, invalid_whitespace_stop, malformed_case, summarize


def payload(reason: str = " ") -> dict[str, object]:
    return {
        "model": Settings().llm_model,
        "done": True,
        "done_reason": "stop",
        "message": {
            "role": "assistant",
            "content": json.dumps({"action": {"type": "STOP", "reason": reason}}),
        },
        "prompt_eval_count": 10,
        "eval_count": 15,
    }


@pytest.mark.parametrize("reason", [" ", "\t", "\u00a0"])
def test_real_malformed_proof_requires_observed_invalid_nonblank_field(reason: str) -> None:
    assert invalid_whitespace_stop(payload(reason), Settings().llm_model)


@pytest.mark.parametrize("change", ["model", "length", "done", "content", "valid_reason"])
def test_unrelated_failures_cannot_be_used_as_invalid_action_evidence(change: str) -> None:
    row = payload("valid") if change == "valid_reason" else payload()
    if change == "model":
        row["model"] = "other"
    elif change == "length":
        row["done_reason"] = "length"
    elif change == "done":
        row["done"] = False
    elif change == "content":
        row["message"] = {"role": "assistant", "content": "invalid JSON"}
    assert not invalid_whitespace_stop(row, Settings().llm_model)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["invalid", "repair", "truncated"])
async def test_malformed_probe_reports_only_the_observed_failure(mode: str) -> None:
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        outgoing = json.loads(request.content)
        assert outgoing["format"] and outgoing["options"]["num_predict"] == 64
        row = payload("repaired" if mode == "repair" else " ")
        if mode == "truncated":
            row["done_reason"] = "length"
        return httpx.Response(200, json=row)

    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:1234", transport=httpx.MockTransport(handler)
    ) as client:
        probe = await malformed_case(client, Settings())
        assert not client.event_hooks["response"]  # No capture hook leaks into other calls.
    assert probe["status"] == ("PASS" if mode == "invalid" else "NOT_RUN")
    assert calls == (1 if mode == "invalid" else 3)
    if mode == "invalid":
        assert probe["raw_ollama_response"] == payload()


@pytest.mark.parametrize(
    "status,expected", [("PASS", "PASS"), ("FAIL", "FAIL"), ("NOT_RUN", "INCOMPLETE")]
)
def test_summary_does_not_upgrade_incomplete_evidence(status: str, expected: str) -> None:
    core: dict[str, object] = {
        "terminal_error": None,
        "cases": [
            {"case_id": "core", "status": "PASS"},
            {"case_id": "probe", "status": "NOT_RUN"},
        ],
    }
    before = deepcopy(core)
    result = summarize(core, [{"case_id": "probe", "status": status}])
    assert result["executed_status"] == expected
    assert core == before
    assert result["r1_status"] != "COMPLETE"


def test_core_failure_cannot_be_hidden_by_passing_lifecycle_probe() -> None:
    result = summarize({"terminal_error": "TIMEOUT", "cases": []}, [])
    assert result["executed_status"] == "FAIL"


def test_daemon_manager_requires_explicit_real_ollama_executable(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        OwnedDaemon(tmp_path / "nonexistent.exe", tmp_path / "evidence.json")
