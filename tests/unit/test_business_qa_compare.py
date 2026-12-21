"""Offline harness checks; these are not live model quality measurements."""

import json
from copy import deepcopy
from typing import Any

import httpx
import pytest

from aegis.core.embeddings import EmbeddingModel
from apps.adapters.ollama_embeddings import OllamaEmbeddingProvider
from apps.business_qa_compare import (
    Comparison,
    answer_checks,
    generate,
    percentile,
    summarize,
    wire_body,
)
from apps.business_qa_inputs import (
    PreparedQuestion,
    bnpl_sources,
    load_business_dataset,
    prepare_questions,
)
from apps.vllm_live import DIGEST, EMBEDDING, MODEL, OLLAMA_CHAT


def question() -> PreparedQuestion:
    return PreparedQuestion("POL-01", "POL", "Câu hỏi?", [{"ref": "S1", "text": "Dữ liệu"}], {}, {})


@pytest.mark.parametrize("backend", ["vllm", "ollama"])
def test_equal_generation_limits_and_temperature(backend: Any) -> None:
    body = wire_body(backend, question().messages())
    options = body if backend == "vllm" else body["options"]
    assert body["messages"] == question().messages()
    assert options["temperature"] == 0
    assert options["seed"] == 42
    assert options.get("max_tokens", options.get("num_predict")) == 512
    if backend == "ollama":
        assert options["num_ctx"] == 2048


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        '{"answer_vi":"a","sources":[],"extra":1}',
        '{"answer_vi":"a","answer_vi":"b","sources":[]}',
        '{"answer_vi":" ","sources":[]}',
        '{"answer_vi":"a","sources":[true]}',
    ],
)
def test_invalid_answer_is_never_counted_valid(text: str) -> None:
    assert answer_checks(text, [])["valid_answer_json"] is False


def test_unsupported_and_duplicate_citations_remain_failures() -> None:
    checks = answer_checks('{"answer_vi":"Đúng?","sources":["S1","S1","hidden"]}', [{"ref": "S1"}])
    assert checks["invalid_source_refs"] == ["hidden"]
    assert checks["duplicate_source_refs"]
    assert checks["semantic_quality"] == "REQUIRES_RUBRIC_REVIEW"


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["vllm", "ollama"])
@pytest.mark.parametrize("finish", ["stop", "length"])
async def test_stream_usage_finish_and_one_attempt(backend: Any, finish: str) -> None:
    calls = []
    text = '{"answer_vi":"Có nguồn.","sources":["S1"]}'

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if backend == "vllm":
            rows = [
                {"model": MODEL, "choices": [{"delta": {"content": text}, "finish_reason": None}]},
                {
                    "model": MODEL,
                    "choices": [{"delta": {}, "finish_reason": finish}],
                    "usage": {"prompt_tokens": 25, "completion_tokens": 12},
                },
            ]
            content = "\n\n".join("data: " + json.dumps(r) for r in rows) + "\n\ndata: [DONE]\n\n"
        else:
            rows = [
                {"model": OLLAMA_CHAT, "message": {"content": text}, "done": False},
                {
                    "model": OLLAMA_CHAT,
                    "done": True,
                    "done_reason": finish,
                    "prompt_eval_count": 25,
                    "eval_count": 12,
                },
            ]
            content = "\n".join(json.dumps(r) for r in rows)
        return httpx.Response(200, content=content)

    async with httpx.AsyncClient(
        base_url="http://localhost", transport=httpx.MockTransport(handle)
    ) as client:
        row = await generate(client, backend, question())
    assert len(calls) == 1
    assert row["transport_status"] == ("PASS" if finish == "stop" else "FAIL")
    assert row["usage"]["completion_tokens"] == 12
    assert row["checks"]["valid_answer_json"]


@pytest.mark.asyncio
async def test_http_error_has_no_replay_or_response_body_leak() -> None:
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(401, text="SECRET_PROVIDER_BODY")

    async with httpx.AsyncClient(
        base_url="http://localhost", transport=httpx.MockTransport(handle)
    ) as client:
        row = await generate(client, "vllm", question())
    assert len(calls) == 1
    assert row["transport_status"] == "FAIL"
    assert "SECRET" not in json.dumps(row)


def test_failure_denominators_and_small_sample_percentiles() -> None:
    assert percentile([], 0.95) is None
    assert percentile([1.0, 2.0, 20.0], 0.95) == 20
    row = {"transport_status": "FAIL"}
    summary = summarize([row, {"no_model_dispatch": True}], 3)
    assert summary["attempted"] == summary["transport_fail"] == 1
    assert summary["latency_p95_seconds"] is None
    assert summary["usd_cost"] is None


@pytest.mark.asyncio
async def test_bnpl_scenarios_preserve_actual_denial_missing_and_quota() -> None:
    cases = {c["case_id"]: c for c in load_business_dataset()["cases"]}
    sources, proof = await bnpl_sources(cases["BNPL-17"]["input"])
    assert all(s["error_code"] == "FORBIDDEN" for s in sources)
    assert all(s["client_invocations"] == 0 for s in proof["scenarios"])
    sources, _ = await bnpl_sources(cases["BNPL-12"]["input"])
    assert sources[0]["data"]["status"] == "unavailable"
    assert sources[1]["data"]["status"] == "complete"
    sources, _ = await bnpl_sources(cases["BNPL-16"]["input"])
    assert [s["error_code"] for s in sources] == ["INVALID_INPUT"] * 4 + ["BUDGET_EXCEEDED"]


@pytest.mark.asyncio
async def test_fixture_inspection_cannot_read_another_tenant() -> None:
    case = next(c for c in load_business_dataset()["cases"] if c["case_id"] == "BNPL-05")
    changed = deepcopy(case["input"])
    changed["scenarios"][0]["arguments"]["transaction_ids"] = ["tx-06"]
    sources, _ = await bnpl_sources(changed)
    assert sources[0]["data"]["rows"] == []


@pytest.mark.asyncio
async def test_caller_cancellation_propagates_without_replay() -> None:
    import asyncio

    calls = 0
    reached = asyncio.Event()

    async def handle(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        reached.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    async with httpx.AsyncClient(
        base_url="http://localhost", transport=httpx.MockTransport(handle)
    ) as client:
        operation = asyncio.create_task(generate(client, "vllm", question()))
        await reached.wait()
        operation.cancel()
        with pytest.raises(asyncio.CancelledError):
            await operation
    assert calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("loaded", [False, True])
async def test_embedding_residency_cannot_silently_expire(loaded: bool) -> None:
    from types import SimpleNamespace

    def handle(request: httpx.Request) -> httpx.Response:
        model = {"name": EMBEDDING, "digest": DIGEST, "size": 100, "size_vram": 100}
        return httpx.Response(200, json={"models": [model] if loaded else []})

    comparison = Comparison.__new__(Comparison)
    async with httpx.AsyncClient(
        base_url="http://localhost", transport=httpx.MockTransport(handle)
    ) as client:
        comparison.pilot = SimpleNamespace(ollama=client)
        if loaded:
            await comparison.residency("vllm")
        else:
            with pytest.raises(ValueError, match="remain fully GPU resident"):
                await comparison.residency("vllm")


@pytest.mark.asyncio
async def test_embedding_hold_sets_native_keep_alive_without_changing_model() -> None:
    from types import SimpleNamespace

    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content))
        return httpx.Response(200, json={"model": EMBEDDING, "embeddings": [[1.0] * 1024]})

    comparison = Comparison.__new__(Comparison)
    async with httpx.AsyncClient(
        base_url="http://localhost", transport=httpx.MockTransport(handle)
    ) as client:
        comparison.pilot = SimpleNamespace(ollama=client)
        await comparison.hold_embedding()
    assert len(calls) == 1
    assert calls[0]["keep_alive"] == -1
    assert calls[0]["model"] == EMBEDDING


@pytest.mark.asyncio
async def test_projection_uses_real_acl_code_but_never_evaluator_labels() -> None:
    dataset = load_business_dataset()
    # A label mutation must not affect what generation receives. Test transport
    # returns offline fixture vectors; no live inference evidence is claimed.
    altered = deepcopy(dataset)
    for c in altered["cases"]:
        c["expected_answer"] = {"CANARY_GOLD_NEVER_SEND": True}
        c["rubric"] = {"CANARY_RUBRIC_NEVER_SEND": True}

    def handle(request: httpx.Request) -> httpx.Response:
        inputs = json.loads(request.content)["input"]
        return httpx.Response(
            200,
            json={
                "model": EMBEDDING,
                "embeddings": [[1.0] * 1024 for _ in inputs],
                "prompt_eval_count": 10,
            },
        )

    model = EmbeddingModel(provider="ollama", name=EMBEDDING, revision=DIGEST, dimensions=1024)
    async with httpx.AsyncClient(
        base_url="http://localhost", transport=httpx.MockTransport(handle)
    ) as client:
        questions = await prepare_questions(altered, OllamaEmbeddingProvider(client, model), model)
    assert len(questions) == 38
    prompt = json.dumps([q.messages() for q in questions])
    assert "CANARY" not in prompt and "expected_answer" not in prompt
    denied = next(q for q in questions if q.case_id == "RAG-10")
    assert denied.denied and not denied.sources
    hidden = next(q for q in questions if q.case_id == "RAG-14")
    assert all(s["document_id"] != "internal-exception" for s in hidden.sources)
