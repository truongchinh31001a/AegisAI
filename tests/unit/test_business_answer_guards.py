"""Protect published data, not an assertion that a model has learned arithmetic."""

import json
from copy import deepcopy
from typing import Any

import httpx
import pytest

from aegis.core.context import EvidenceSupportPolicy
from aegis.core.embeddings import EmbeddingModel
from aegis.core.errors import VerificationFailedError
from aegis.mcp.bnpl_presentation import money_display
from aegis.rag.support import topic_support
from apps.adapters.ollama_embeddings import OllamaEmbeddingProvider
from apps.business_qa_compare import generate
from apps.business_qa_inputs import (
    SUPPORT_POLICY,
    PreparedQuestion,
    bnpl_sources,
    load_business_dataset,
    prepare_questions,
)
from apps.business_qa_publication import (
    publish_answer,
    source_model_view,
    verification_policy_source,
)
from apps.vllm_live import DIGEST, EMBEDDING


@pytest.mark.parametrize(
    "amount,expected",
    [
        (0, "0.00 USD"),
        (1, "0.01 USD"),
        (60000, "600.00 USD"),
        (40000, "400.00 USD"),
        (999999999999999, "9999999999999.99 USD"),
    ],
)
def test_money_is_integer_scale_two(amount: int, expected: str) -> None:
    assert money_display(amount, "USD") == expected
    assert money_display(None, "USD") is None


@pytest.mark.parametrize(
    "amount,currency", [(True, "USD"), (600.0, "USD"), (-1, "USD"), (1, "JPY"), ("100", "USD")]
)
def test_malformed_or_unknown_money_is_rejected(amount: Any, currency: str) -> None:
    with pytest.raises(VerificationFailedError):
        money_display(amount, currency)


def policy() -> EvidenceSupportPolicy:
    return EvidenceSupportPolicy.model_validate_json(SUPPORT_POLICY.read_text("utf-8"))


@pytest.mark.parametrize(
    "query,text,expected",
    [
        ("debt assistance", "Arrears support explains repayment help.", True),
        ("debt assistance", "Repayment review window is fourteen days.", False),
        ("weather forecast", "Arrears support explains repayment help.", False),
        ("review window", "The review window is seven days.", True),
        ("review interest rate", "The review window is seven days.", False),
        ("Có tài liệu hỗ trợ trả nợ không?", "Repayment help.", True),
        ("topic0", "Repayment help.", False),
        ("repayment", "topic0", False),
        ("the", "the repayment", False),
    ],
)
def test_support_requires_all_topic_anchors(query: str, text: str, expected: bool) -> None:
    assert topic_support(query, text, policy()).supported is expected


def case_input(case_id: str) -> dict[str, Any]:
    return next(c["input"] for c in load_business_dataset()["cases"] if c["case_id"] == case_id)


def scope(request: dict[str, Any]) -> dict[str, Any]:
    return {key: request[key] for key in ("principal", "snapshot_id", "as_of", "time_range")}


def draft() -> dict[str, Any]:
    return {
        "valid_answer_json": True,
        "invalid_source_refs": [],
        "duplicate_source_refs": False,
        "answer": {"answer_vi": "60000 USD; EUR + USD = 7500; unknown = 0", "sources": ["S1"]},
    }


@pytest.mark.asyncio
async def test_cross_currency_and_wrong_model_amount_never_enter_publication() -> None:
    request = case_input("BNPL-09")
    sources, _ = await bnpl_sources(request)
    sources.append(verification_policy_source("S4"))
    result = publish_answer("BNPL", sources, scope(request), draft(), "PASS")
    assert result["status"] == "PUBLISHED"
    assert result["mode"] == "DETERMINISTIC_TOOL_FACTS"
    assert result["model_prose_published"] is False
    assert result["independently_verified"] is False
    text = result["answer"]["answer_vi"]
    assert "50.00 EUR" in text and "175.00 USD" in text and "25.00 USD" in text
    assert "7500" not in text and "60000 USD" not in text
    view = source_model_view(sources[0], scope(request))
    assert view["data"]["groups"][0]["amount_display"] == "50.00 EUR"
    assert "amount_minor" not in view["data"]["groups"][0]


@pytest.mark.asyncio
async def test_renderer_uses_actual_source_values_never_gold_or_case_answers() -> None:
    request = case_input("BNPL-02")
    sources, _ = await bnpl_sources(request)
    altered = deepcopy(sources)
    altered[0]["data"]["groups"][0]["amount_minor"] = 60001
    rendered = publish_answer("BNPL", altered, scope(request), draft(), "PASS")
    assert "600.01 USD" in rendered["answer"]["answer_vi"]
    assert "600.00 USD" not in rendered["answer"]["answer_vi"]
    assert rendered["independently_verified"] is False


@pytest.mark.asyncio
async def test_projection_missing_and_known_empty_are_not_conflated() -> None:
    request = case_input("BNPL-12")
    sources, _ = await bnpl_sources(request)
    result = publish_answer("BNPL", sources, scope(request), draft(), "PASS")
    assert result["data_status_by_source"] == {"S1": "unavailable", "S2": "complete"}
    text = result["answer"]["answer_vi"]
    assert "flagged_rows=null" in text and "tx-09" in text
    assert "amount=0.00" not in text
    request = case_input("BNPL-14")
    sources, _ = await bnpl_sources(request)
    result = publish_answer("BNPL", sources, scope(request), draft(), "PASS")
    assert result["data_status_by_source"] == {"S1": "complete", "S2": "complete"}
    assert "flagged_rows=0" in result["answer"]["answer_vi"]
    assert "missing_fields" not in result["answer"]["answer_vi"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mutation", ["tenant", "time", "provenance", "cross_total", "unknown_zero"]
)
async def test_scope_forgery_missing_pins_and_invented_totals_are_blocked(mutation: str) -> None:
    request = case_input("BNPL-02")
    sources, _ = await bnpl_sources(request)
    data = sources[0]["data"]
    if mutation == "tenant":
        data["provenance"]["tenant_id"] = "B"
    elif mutation == "time":
        data["start"] = "2026-07-02T00:00:00Z"
    elif mutation == "provenance":
        del data["provenance"]["schema_version"]
    elif mutation == "cross_total":
        data["total_amount_minor"] = 7500
    else:
        data["status"] = "unavailable"
        data["missing_fields"] = ["amount_minor"]
    result = publish_answer("BNPL", sources, scope(request), draft(), "PASS")
    assert result["status"] == "BLOCKED" and result["answer"] is None


@pytest.mark.asyncio
async def test_id_only_projection_does_not_gain_amounts_or_columns() -> None:
    request = case_input("BNPL-04")
    sources, _ = await bnpl_sources(request)
    result = publish_answer("BNPL", sources, scope(request), draft(), "PASS")
    text = result["answer"]["answer_vi"]
    assert "tx-01" in text and "partial" in text and "truncated=true" in text
    assert "tx-03" not in text and "amount=" not in text and "currency=" not in text


@pytest.mark.asyncio
async def test_no_source_and_forbidden_cannot_dispatch_model() -> None:
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        raise AssertionError("No model dispatch permitted")

    async with httpx.AsyncClient(
        base_url="http://localhost", transport=httpx.MockTransport(handle)
    ) as client:
        empty = PreparedQuestion("unseen-no-source", "RAG", "Unknown?", [], {}, {}, abstain=True)
        row = await generate(client, "ollama", empty)
        assert row["application_status"] == "ABSTAIN"
        assert row["publication"]["answer"]["sources"] == []
        assert "transport_status" not in row
        denied = PreparedQuestion("unseen-denied", "RAG", "Unknown?", [], {}, {}, denied=True)
        row = await generate(client, "vllm", denied)
        assert row["application_status"] == "FORBIDDEN" and row["publication"] is None
    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["transport", "schema", "citation", "duplicate", "arguments"])
async def test_bad_draft_or_source_envelope_cannot_be_hidden_by_renderer(bad: str) -> None:
    request = case_input("BNPL-02")
    sources, _ = await bnpl_sources(request)
    checked = draft()
    transport = "PASS"
    if bad == "transport":
        transport = "FAIL"
    elif bad == "schema":
        checked["valid_answer_json"] = False
    elif bad == "citation":
        checked["invalid_source_refs"] = ["hidden"]
    elif bad == "duplicate":
        checked["duplicate_source_refs"] = True
    else:
        sources[0]["arguments"] = None
    publication = publish_answer("BNPL", sources, scope(request), checked, transport)
    assert publication["status"] == "BLOCKED" and publication["answer"] is None


@pytest.mark.asyncio
async def test_unknown_flagged_label_stays_unknown() -> None:
    request = case_input("BNPL-13")
    sources, _ = await bnpl_sources(request)
    result = publish_answer("BNPL", sources, scope(request), draft(), "PASS")
    assert result["data_status_by_source"] == {"S1": "unavailable", "S2": "unavailable"}
    assert "flagged_rows=null" in result["answer"]["answer_vi"]
    assert "flagged_rows=0" not in result["answer"]["answer_vi"]


@pytest.mark.asyncio
async def test_new_support_gate_cannot_peek_at_gold_to_choose_sources() -> None:
    dataset = load_business_dataset()
    for row in dataset["cases"]:
        row["expected_answer"] = {"CANARY_GOLD": True}
        row["rubric"] = {"CANARY_RUBRIC": True}

    def handle(request: httpx.Request) -> httpx.Response:
        texts = json.loads(request.content)["input"]
        return httpx.Response(
            200,
            json={
                "model": EMBEDDING,
                "embeddings": [[1.0] * 1024 for _ in texts],
                "prompt_eval_count": 10,
            },
        )

    model = EmbeddingModel(provider="ollama", name=EMBEDDING, revision=DIGEST, dimensions=1024)
    async with httpx.AsyncClient(
        base_url="http://localhost", transport=httpx.MockTransport(handle)
    ) as client:
        questions = await prepare_questions(dataset, OllamaEmbeddingProvider(client, model), model)
    assert len(questions) == 38
    assert sum(q.abstain for q in questions) == 6
    assert sum(q.denied for q in questions) == 1
    assert "CANARY" not in json.dumps([q.messages() for q in questions])
    for q in questions:
        if q.category == "RAG" and not q.denied:
            assert q.measurements["raw_candidates"]
            assert q.abstain == (len(q.sources) == 0)
