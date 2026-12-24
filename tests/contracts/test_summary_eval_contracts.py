"""EVAL-04/05: report readers reject omissions and tampering even after rehash."""

from hashlib import sha256

import pytest
import pytest_asyncio
from pydantic import ValidationError

from aegis.core.errors import VerificationFailedError
from aegis.core.json import canonical_json
from aegis.core.summary_evaluation import (
    SummaryEvalObservation,
    SummaryEvalOracle,
    SummaryEvalReport,
    summary_eval_metrics,
)
from aegis.evaluation.summary_runner import validate_summary_report
from apps.summary_eval import load_inputs, run_evaluation


@pytest_asyncio.fixture
async def report() -> SummaryEvalReport:
    return await run_evaluation(*load_inputs())


def sealed(payload: dict) -> dict:
    manifest = dict(payload["manifest"])
    manifest.pop("run_id")
    manifest.pop("started_at")
    unsigned = {k: v for k, v in payload.items() if k != "report_hash"} | {"manifest": manifest}
    return payload | {"report_hash": sha256(canonical_json(unsigned).encode()).hexdigest()}


@pytest.mark.parametrize(
    "field,value",
    [
        ("cases", 15),
        ("passed", 15),
        ("failed", 1),
        ("report_cases", 15),
        ("correct_reports", 13),
        ("report_accuracy", 0.0),
        ("denied_cases", 0),
        ("correct_denials", 0),
        ("denial_accuracy", None),
        ("false_acceptances", 1),
        ("unknown_usage_cases", 1),
    ],
)
def test_recomputed_hash_cannot_bless_wrong_metrics(
    report: SummaryEvalReport, field: str, value: object
) -> None:
    payload = report.model_dump(mode="json")
    payload["metrics"][field] = value
    with pytest.raises(ValidationError):
        SummaryEvalReport.model_validate(sealed(payload))


@pytest.mark.parametrize(
    "change",
    [
        "omit",
        "duplicate",
        "reorder",
        "plan",
        "oracle",
        "passed",
        "row_pass",
        "failure",
        "digest",
        "limit",
        "usage",
    ],
)
def test_changed_case_history_is_rejected(report: SummaryEvalReport, change: str) -> None:
    payload = report.model_dump(mode="json")
    if change == "omit":
        payload["results"].pop()
    elif change == "duplicate":
        payload["results"][1] = payload["results"][0]
    elif change == "reorder":
        payload["results"].reverse()
    elif change == "plan":
        payload["manifest"]["cases"][0]["case_id"] = "unplanned"
    elif change == "oracle":
        payload["manifest"]["cases"][0]["oracle_hash"] = "0" * 64
    elif change == "passed":
        payload["passed"] = False
    elif change == "row_pass":
        payload["results"][0]["passed"] = False
    elif change == "failure":
        payload["results"][0]["failures"] = ["STATUS_MISMATCH"]
    elif change == "limit":
        payload["manifest"]["limits"]["max_trials"] = 1
    elif change == "usage":
        payload["metrics"]["usage"]["total_tokens"] = 1
    else:
        payload["report_hash"] = "0" * 64
        with pytest.raises(ValidationError):
            SummaryEvalReport.model_validate(payload)
        return
    with pytest.raises(ValidationError):
        SummaryEvalReport.model_validate(sealed(payload))


def test_empty_run_is_not_perfect_and_roundtrip_is_stable(report: SummaryEvalReport) -> None:
    assert SummaryEvalReport.model_validate_json(report.model_dump_json()) == report
    payload = report.model_dump(mode="json")
    payload["results"] = []
    payload["manifest"]["cases"] = []
    with pytest.raises(ValidationError):
        SummaryEvalReport.model_validate(sealed(payload))


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"error_code": "TIMEOUT"},
        {"status": "PASSED"},
        {"status": "FAILED", "error_code": "FORBIDDEN"},
    ],
)
def test_oracle_requires_explicit_report_checks_or_denial(payload: dict) -> None:
    with pytest.raises(ValidationError):
        SummaryEvalOracle.model_validate(payload)


def test_observation_cannot_omit_outcome_or_publish_data_with_error(
    report: SummaryEvalReport,
) -> None:
    with pytest.raises(ValidationError):
        SummaryEvalObservation()
    with pytest.raises(ValidationError):
        SummaryEvalObservation(report=report.results[0].observation.report, error_code="FORBIDDEN")


@pytest.mark.parametrize("change", ["omit_both", "input_pin", "config", "dataset"])
def test_external_pins_detect_consistent_but_foreign_or_incomplete_reports(
    report: SummaryEvalReport,
    change: str,
) -> None:
    dataset, config = load_inputs()
    payload = report.model_dump(mode="json")
    if change == "omit_both":
        payload["results"].pop()
        payload["manifest"]["cases"].pop()
        payload["metrics"] = summary_eval_metrics(report.results[:-1]).model_dump(mode="json")
    elif change == "input_pin":
        payload["manifest"]["cases"][0]["input_hash"] = "0" * 64
    elif change == "config":
        payload["manifest"]["config_hash"] = "0" * 64
    else:
        payload["manifest"]["dataset_hash"] = "0" * 64
    internally_consistent = SummaryEvalReport.model_validate(sealed(payload))
    with pytest.raises(VerificationFailedError):
        validate_summary_report(internally_consistent, dataset, config)
