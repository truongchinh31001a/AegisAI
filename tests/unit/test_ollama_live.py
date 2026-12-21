"""Offline checks of the opt-in runner; these tests never claim live acceptance."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from aegis.core.errors import BudgetExceededError
from apps.ollama_live import EMBEDDING_INPUTS, LiveConfig, _Suite, main

GENERATION = "synthetic-chat:v1"
EMBEDDING = "synthetic-embed:v1"
GENERATION_DIGEST = "a" * 64
EMBEDDING_DIGEST = "b" * 64


def config(**updates: object) -> LiveConfig:
    return LiveConfig.model_validate(
        {
            "generation_model": GENERATION,
            "embedding_model": EMBEDDING,
            "embedding_dimensions": 2,
            "expected_generation_digest": GENERATION_DIGEST,
            "expected_embedding_digest": EMBEDDING_DIGEST,
            **updates,
        }
    )


class Server:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.tags_calls = 0

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path in {"/api/chat", "/api/embed"}:
            await request.extensions["trace"]("http11.send_request_body.complete", {})
        if path == "/api/version":
            return httpx.Response(200, json={"version": "synthetic-server"})
        if path == "/api/tags":
            self.tags_calls += 1
            return httpx.Response(
                200,
                json={
                    "models": [
                        {"name": GENERATION, "digest": GENERATION_DIGEST, "size": 100},
                        {"name": EMBEDDING, "digest": EMBEDDING_DIGEST, "size": 50},
                    ]
                },
            )
        if path == "/api/ps":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {"name": GENERATION, "digest": GENERATION_DIGEST},
                        {"name": EMBEDDING, "digest": EMBEDDING_DIGEST},
                    ]
                },
            )
        payload = json.loads(request.content)
        if path == "/api/show":
            embedding = payload["model"] == EMBEDDING
            return httpx.Response(
                200,
                json={
                    "capabilities": ["embedding" if embedding else "completion"],
                    "model_info": {"synthetic.embedding_length": 2},
                    "details": {"family": "synthetic", "private": "PRIVATE_CANARY"},
                    "system": "PRIVATE_CANARY",
                    "template": "PRIVATE_CANARY",
                },
            )
        if payload["model"].startswith("aegis-r1-missing-"):
            return httpx.Response(404, json={"error": "PRIVATE_CANARY"})
        await asyncio.sleep(0.002)
        if path == "/api/chat":
            return httpx.Response(
                200,
                json={
                    "model": GENERATION,
                    "done": True,
                    "done_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": (
                            '{"action":{"type":"STOP","reason":"synthetic-live-check"}}'
                            if "format" in payload
                            else "AEGIS_LIVE_OK"
                        ),
                    },
                    "prompt_eval_count": 10,
                    "eval_count": 20,
                },
            )
        assert path == "/api/embed"
        return httpx.Response(
            200,
            json={
                "model": EMBEDDING,
                "embeddings": [
                    [1.0, 0.0] if text == EMBEDDING_INPUTS[0] else [0.0, 1.0]
                    for text in payload["input"]
                ],
                "prompt_eval_count": 12,
            },
        )


async def execute(
    handler: Callable[[httpx.Request], Awaitable[httpx.Response]],
    settings: LiveConfig | None = None,
) -> dict[str, object]:
    suite = _Suite(config() if settings is None else settings, evidence_mode="offline-test")
    async with httpx.AsyncClient(
        base_url=str(suite.config.base_url),
        transport=httpx.MockTransport(handler),
        event_hooks={"request": [suite.on_request]},
    ) as client:
        suite.client = client
        return await suite.execute()


@pytest.mark.parametrize(
    "url",
    [
        "https://cloud.example",
        "http://192.168.1.2:11434",
        "http://localhost:11434",
        "http://127.0.0.1:11434/api",
        "http://user:secret@127.0.0.1:11434",
        "http://127.0.0.1:11434?secret=x",
        "http://127.0.0.1:11434#x",
    ],
)
def test_live_configuration_rejects_nonlocal_or_credentialled_origins(url: str) -> None:
    with pytest.raises(ValidationError):
        config(base_url=url)


@pytest.mark.parametrize(
    "updates",
    [
        {"max_output_tokens": 129},
        {"generation_timeout_seconds": 121.0},
        {"embedding_timeout_seconds": 61.0},
        {"suite_timeout_seconds": 301.0},
        {"embedding_dimensions": 0},
        {"embedding_dimensions": 4097},
        {"expected_generation_digest": "bad"},
        {"max_model_requests": 11},
        {"warmup_timeout_seconds": 181.0},
        {"warmup_total_seconds": 361.0},
    ],
)
def test_live_configuration_has_hard_bounds(updates: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        config(**updates)


@pytest.mark.asyncio
async def test_runner_covers_success_order_and_failures_without_claiming_live_or_complete() -> None:
    server = Server()
    report = await execute(server)
    assert report["evidence_mode"] == "offline-test"
    assert report["executed_status"] == "PASS"
    assert report["counts"] == {"PASS": 9, "FAIL": 0, "BLOCKED": 0, "NOT_RUN": 3}
    assert report["r0_status"] == report["r1_status"] == "PARTIAL"
    assert report["http_model_request_entries"] == 14
    assert report["http_metadata_request_entries"] == 7
    assert report["warmup"]["status"] == "ready"
    serialized = json.dumps(report)
    assert "PRIVATE_CANARY" not in serialized
    assert '"aggregate_cost_usd": null' in serialized
    assert "UNKNOWN" in serialized
    assert server.tags_calls == 2
    assert all(request.url.host == "127.0.0.1" for request in server.requests)
    assert all(
        request.url.path not in {"/api/pull", "/api/generate"} for request in server.requests
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["missing", "dimension", "capability", "digest", "cloud"])
async def test_preflight_failure_blocks_all_model_work(failure: str) -> None:
    server = Server()

    async def handle(request: httpx.Request) -> httpx.Response:
        response = await server(request)
        if request.url.path == "/api/tags":
            data = response.json()
            if failure == "missing":
                data["models"] = data["models"][:1]
            elif failure == "digest":
                data["models"][0]["digest"] = "c" * 64
            elif failure == "cloud":
                data["models"][0]["remote_host"] = "https://cloud.example"
            return httpx.Response(200, json=data)
        if request.url.path == "/api/show":
            data = response.json()
            if failure == "dimension":
                data["model_info"] = {"synthetic.embedding_length": 3}
            elif failure == "capability":
                data["capabilities"] = []
            return httpx.Response(200, json=data)
        return response

    report = await execute(handle)
    assert report["executed_status"] == "FAIL"
    assert report["http_model_request_entries"] == 0
    assert report["counts"] == {"PASS": 0, "FAIL": 0, "BLOCKED": 9, "NOT_RUN": 3}
    assert report["r1_status"] == "NOT_ACCEPTED"


@pytest.mark.asyncio
async def test_embedding_warmup_timeout_blocks_core_cases_and_preserves_partial_timings() -> None:
    server = Server()

    async def cold(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/embed":
            await asyncio.sleep(1)
        return await server(request)

    report = await execute(cold, config(warmup_timeout_seconds=0.1))
    assert report["counts"] == {"PASS": 0, "FAIL": 0, "BLOCKED": 9, "NOT_RUN": 3}
    assert report["terminal_error"] == "TIMEOUT"
    assert report["warmup"]["status"] == "failed"
    assert report["warmup"]["generation_seconds"] is not None
    assert report["warmup"]["embedding_seconds"] is not None
    assert report["http_model_request_entries"] == 2
    assert report["inference_elapsed_seconds"] is None


def test_live_defaults_match_application_qwen3_defaults() -> None:
    from aegis.core.config import Settings

    settings = Settings()
    live = LiveConfig()
    assert live.generation_model == settings.llm_model
    assert live.embedding_model == settings.ollama_embedding_model
    assert live.embedding_dimensions == settings.ollama_embedding_dimensions == 1024


@pytest.mark.asyncio
async def test_model_drift_after_work_suppresses_acceptance() -> None:
    server = Server()

    async def handle(request: httpx.Request) -> httpx.Response:
        response = await server(request)
        if request.url.path == "/api/tags" and server.tags_calls == 2:
            data = response.json()
            data["models"][0]["digest"] = "c" * 64
            return httpx.Response(200, json=data)
        return response

    report = await execute(handle)
    assert report["executed_status"] == "FAIL"
    assert report["terminal_error"] == "VERIFICATION_FAILED"


@pytest.mark.asyncio
async def test_consistently_reversed_batches_must_fail_against_single_input_vectors() -> None:
    server = Server()

    async def handle(request: httpx.Request) -> httpx.Response:
        response = await server(request)
        if request.url.path == "/api/embed" and response.status_code == 200:
            data = response.json()
            data["embeddings"].reverse()
            return httpx.Response(200, json=data)
        return response

    report = await execute(handle)
    assert report["executed_status"] == "FAIL"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure", ["wrong_text", "malformed_action", "wrong_order", "zero_vector"]
)
async def test_bad_response_cannot_become_success(failure: str) -> None:
    server = Server()

    async def handle(request: httpx.Request) -> httpx.Response:
        response = await server(request)
        if response.status_code != 200 or request.url.path not in {"/api/chat", "/api/embed"}:
            return response
        data = response.json()
        payload = json.loads(request.content)
        if request.url.path == "/api/chat":
            if failure == "wrong_text" and "format" not in payload:
                data["message"]["content"] = "incorrect"
            elif failure == "malformed_action" and "format" in payload:
                data["message"]["content"] = "not valid JSON"
        elif failure == "wrong_order":
            data["embeddings"] = [[1.0, 0.0], [0.0, 1.0]]
        elif failure == "zero_vector":
            data["embeddings"] = [[0.0, 0.0], [0.0, 0.0]]
        return httpx.Response(200, json=data)

    report = await execute(handle)
    assert report["executed_status"] == "FAIL"
    assert report["r1_status"] == "NOT_ACCEPTED"


@pytest.mark.asyncio
async def test_service_outage_records_blocked_without_raw_exception() -> None:
    async def unavailable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("PRIVATE_CANARY", request=request)

    report = await execute(unavailable)
    assert report["executed_status"] == "FAIL"
    assert report["http_model_request_entries"] == 0
    assert "PRIVATE_CANARY" not in json.dumps(report)


@pytest.mark.asyncio
async def test_whole_suite_deadline_records_unattempted_cases_as_blocked() -> None:
    server = Server()
    warmed = False

    async def slow(request: httpx.Request) -> httpx.Response:
        nonlocal warmed
        if warmed:
            await asyncio.sleep(1)
            raise AssertionError("must time out first")
        response = await server(request)
        if request.url.path == "/api/ps":
            warmed = True
        return response

    report = await execute(slow, config(suite_timeout_seconds=0.005))
    assert report["terminal_error"] == "SUITE_DEADLINE"
    assert report["counts"] == {"PASS": 0, "FAIL": 0, "BLOCKED": 9, "NOT_RUN": 3}


@pytest.mark.asyncio
async def test_request_budget_rejects_before_a_fifteenth_model_entry() -> None:
    suite = _Suite(config(), evidence_mode="offline-test")
    request = httpx.Request("POST", "http://127.0.0.1:11434/api/chat")
    for _ in range(14):
        await suite.on_request(request)
    with pytest.raises(BudgetExceededError):
        await suite.on_request(request)
    assert suite.model_requests == len(suite.requests) == 14


@pytest.mark.asyncio
async def test_unexercised_cancellation_cannot_pass_the_executed_subset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def already_complete(self: _Suite, *, embedding: bool) -> dict[str, object]:
        return {"status": "NOT_RUN", "reason": "COMPLETED_BEFORE_CANCEL"}

    monkeypatch.setattr(_Suite, "cancellation_case", already_complete)
    report = await execute(Server())
    assert report["executed_status"] == "INCOMPLETE"
    assert report["r1_status"] == "NOT_ACCEPTED"
    assert report["counts"] == {"PASS": 7, "FAIL": 0, "BLOCKED": 0, "NOT_RUN": 5}


@pytest.mark.asyncio
async def test_metadata_budget_does_not_allow_unbounded_inventory_requests() -> None:
    suite = _Suite(config(), evidence_mode="offline-test")
    request = httpx.Request("GET", "http://127.0.0.1:11434/api/tags")
    for _ in range(8):
        await suite.on_request(request)
    with pytest.raises(BudgetExceededError):
        await suite.on_request(request)
    assert suite.metadata_requests == len(suite.requests) == 8


@pytest.mark.asyncio
async def test_real_caller_cancellation_is_not_mistaken_for_a_successful_probe() -> None:
    suite = _Suite(config(), evidence_mode="offline-test")
    server = Server()
    operation: asyncio.Task[dict[str, object]]

    async def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/api/chat":
            return await server(request)
        await request.extensions["trace"]("http11.send_request_body.complete", {})
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            operation.cancel()
            raise
        raise AssertionError("probe must be cancelled")

    async with httpx.AsyncClient(
        base_url=str(suite.config.base_url),
        transport=httpx.MockTransport(handle),
        event_hooks={"request": [suite.on_request]},
    ) as client:
        suite.client = client
        await suite.preflight()
        operation = asyncio.create_task(suite.cancellation_case(embedding=False))
        with pytest.raises(asyncio.CancelledError):
            await operation
        assert operation.cancelled()


def test_cli_invalid_config_has_safe_error_and_no_artifact(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    output = tmp_path / "report.json"
    monkeypatch.setattr(
        "sys.argv",
        [
            "ollama_live",
            "--generation-model",
            GENERATION,
            "--embedding-model",
            EMBEDDING,
            "--embedding-dimensions",
            "2",
            "--base-url",
            "http://PRIVATE_CANARY.example",
            "--output",
            str(output),
        ],
    )
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
    assert "INVALID_LIVE_CONFIGURATION" in capsys.readouterr().err
    assert not output.exists()
