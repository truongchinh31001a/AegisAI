import hashlib

import pytest
import pytest_asyncio
from pydantic import ValidationError

from aegis.core.evaluation import RetrievalEvalReport
from aegis.core.json import canonical_json
from apps.retrieval_eval import load_inputs, run_evaluation


@pytest_asyncio.fixture
async def report() -> RetrievalEvalReport:
    dataset, config = load_inputs()
    return await run_evaluation(dataset, config, ("lexical", "hybrid-context"))


def rehash(payload: dict[str, object]) -> str:
    manifest = dict(payload["manifest"])
    manifest.pop("run_id")
    manifest.pop("started_at")
    payload["report_hash"] = hashlib.sha256(
        canonical_json(
            {"manifest": manifest, "results": payload["results"], "summaries": payload["summaries"]}
        ).encode()
    ).hexdigest()
    return canonical_json(payload)


def test_serialized_report_digest_is_checked(report: RetrievalEvalReport) -> None:
    payload = report.model_dump(mode="json")
    payload["report_hash"] = "0" * 64
    with pytest.raises(ValidationError):
        RetrievalEvalReport.model_validate_json(canonical_json(payload))


@pytest.mark.parametrize(
    "changes",
    [
        {"expectation": "empty"},
        {"empty_correct": True},
        {"policy_violations": 1},
        {"relevant_total": 6, "relevant_hits": 6},
    ],
)
def test_case_rows_cannot_claim_inconsistent_kind_safety_or_top_five_hits(
    report: RetrievalEvalReport, changes: dict[str, object]
) -> None:
    row = report.results[0]
    with pytest.raises(ValidationError):
        type(row).model_validate(row.model_copy(update=changes))


@pytest.mark.parametrize(
    "field,value",
    [
        ("macro_recall_at_5", 1.0),
        ("answerable_cases", 0),
        ("no_answer_cases", 0),
        ("correct_empty", 0),
        ("no_answer_accuracy", 0.0),
        ("expected_error_cases", 0),
        ("correct_errors", 0),
        ("policy_violations", 1),
        ("invalid_citations", 1),
        ("duplicate_citations", 1),
    ],
)
def test_rehash_does_not_bless_inconsistent_summary(
    report: RetrievalEvalReport, field: str, value: object
) -> None:
    payload = report.model_dump(mode="json")
    payload["summaries"][0][field] = value
    with pytest.raises(ValidationError):
        RetrievalEvalReport.model_validate_json(rehash(payload))


@pytest.mark.parametrize("field,value", [("llm_calls", 0), ("input_tokens", 0), ("cost_usd", "0")])
def test_rehash_cannot_zero_known_calls_or_unknown_measurements(
    report: RetrievalEvalReport, field: str, value: object
) -> None:
    payload = report.model_dump(mode="json")
    payload["summaries"][1]["usage"][field] = value
    with pytest.raises(ValidationError):
        RetrievalEvalReport.model_validate_json(rehash(payload))


@pytest.mark.parametrize("mutation", ["missing_case", "duplicate_case"])
def test_variants_must_cover_same_unique_ordered_cases(
    report: RetrievalEvalReport, mutation: str
) -> None:
    payload = report.model_dump(mode="json")
    rows = payload["results"]
    hybrid = [row for row in rows if row["system"] == "hybrid-context"]
    if mutation == "missing_case":
        rows.remove(hybrid[0])
    else:
        rows.append(hybrid[0])
    summary = payload["summaries"][1]
    summary["cases"] += -1 if mutation == "missing_case" else 1
    summary["passed"] += -1 if mutation == "missing_case" else 1
    with pytest.raises(ValidationError):
        RetrievalEvalReport.model_validate_json(rehash(payload))
