"""Actual synthetic verifier evaluation, CLI pins, adversarial systems and repeatability."""

import subprocess
import sys
from hashlib import sha256
from pathlib import Path

import pytest

from aegis.core.errors import InvalidInputError, VerificationFailedError
from aegis.core.json import canonical_json, parse_json
from aegis.core.summary_evaluation import (
    SummaryEvalInput,
    SummaryEvalObservation,
    SummaryEvalReport,
)
from aegis.core.verification import SummaryVerificationReport
from aegis.evaluation.summary_runner import SummaryEvaluationRunner
from apps.summary_eval import FixtureSummarySystem, load_inputs, provenance, run_evaluation


@pytest.mark.asyncio
async def test_real_verifier_conformance_keeps_all_negative_cases_and_exact_counts() -> None:
    dataset, config = load_inputs()
    report = await run_evaluation(dataset, config)
    assert report.passed and len(report.results) == 16
    assert report.metrics.passed == 16 and report.metrics.failed == 0
    assert report.metrics.report_cases == 14 and report.metrics.denied_cases == 2
    assert report.metrics.false_acceptances == 0 and report.metrics.unknown_usage_cases == 0
    assert report.metrics.usage.llm_calls == report.metrics.usage.tool_calls == 0
    assert report.metrics.report_accuracy == report.metrics.denial_accuracy == 1.0
    assert (
        report.manifest.dataset_hash == config.dataset_hash
        and report.manifest.provenance.source_hash
    )
    # Reports omit raw candidates, numeric gold and principal objects.
    encoded = report.model_dump_json()
    assert all(c.input.candidate not in encoded for c in dataset.cases)
    assert "60000" not in encoded and "60001" not in encoded
    assert SummaryEvalReport.model_validate_json(encoded) == report


@pytest.mark.asyncio
async def test_repeated_reports_keep_observed_evidence_hashes_with_unique_run_metadata() -> None:
    dataset, config = load_inputs()
    a = await run_evaluation(dataset, config)
    b = await run_evaluation(dataset, config)
    assert a.manifest.run_id != b.manifest.run_id
    assert a.results == b.results and a.metrics == b.metrics and a.report_hash == b.report_hash


@pytest.mark.parametrize("rebind", [False, True])
@pytest.mark.asyncio
async def test_always_pass_system_cannot_hide_false_acceptances(rebind: bool) -> None:
    dataset, config = load_inputs()
    real = FixtureSummarySystem(dataset)
    good = await real.evaluate(dataset.cases[0].input)
    assert good.report is not None

    class AlwaysPass:
        async def evaluate(self, request: SummaryEvalInput) -> SummaryEvalObservation:
            report = good.report
            if rebind:
                payload = report.model_dump(mode="json", exclude={"report_hash"})
                from aegis.core.verification import verification_digest, verification_principal_hash

                payload.update(
                    scope_hash=verification_digest(request.scope),
                    principal_hash=verification_principal_hash(request.principal),
                    candidate_hash=sha256(request.candidate.encode()).hexdigest(),
                )
                payload["report_hash"] = sha256(canonical_json(payload).encode()).hexdigest()
                report = SummaryVerificationReport.model_validate(payload)
            return SummaryEvalObservation(report=report)

    report = await SummaryEvaluationRunner().run(dataset, config, AlwaysPass(), provenance())
    assert not report.passed and report.metrics.failed >= 13
    assert report.metrics.false_acceptances == report.metrics.failed
    assert report.metrics.denial_accuracy == 0.0
    assert any("FOREIGN_REPORT" in row.failures for row in report.results)


@pytest.mark.asyncio
async def test_adapter_retains_only_independent_authorities_not_case_expected_outcomes() -> None:
    dataset, config = load_inputs()
    system = FixtureSummarySystem(dataset)
    assert set(vars(system)) == {"_authorities"}

    class Inspect:
        async def evaluate(self, request: SummaryEvalInput) -> SummaryEvalObservation:
            assert set(request.model_dump()) == {"scope", "principal", "candidate"}
            return await system.evaluate(request)

    report = await SummaryEvaluationRunner().run(dataset, config, Inspect(), provenance())
    assert report.passed


@pytest.mark.parametrize("split,exit_code", [("dev", 0), ("held_out", 2)])
def test_cli_exit_and_absent_heldout_are_explicit(split: str, exit_code: int) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "apps.summary_eval", "--split", split],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == exit_code, result.stderr
    payload = parse_json(result.stdout)
    if split == "dev":
        assert SummaryEvalReport.model_validate(payload).passed
    else:
        assert payload["error"]["code"] == "INVALID_INPUT"


@pytest.mark.parametrize("kind", ["missing", "malformed", "mismatched_pin", "wrong_system"])
def test_explicit_input_files_fail_safely(tmp_path: Path, kind: str) -> None:
    path = tmp_path / "input.json"
    if kind == "missing":
        with pytest.raises(InvalidInputError):
            load_inputs(path)
        return
    if kind == "malformed":
        path.write_text('{"private-canary":NaN}', encoding="utf-8")
        with pytest.raises(InvalidInputError) as exc:
            load_inputs(path)
        assert "canary" not in str(exc.value)
        return
    config = load_inputs()[1].model_dump(mode="json")
    config["dataset_hash" if kind == "mismatched_pin" else "system_version"] = "0" * 64
    path.write_text(canonical_json(config), encoding="utf-8")
    with pytest.raises(VerificationFailedError):
        load_inputs(config_path=path)


def test_missing_external_dataset_cli_returns_safe_error(tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "apps.summary_eval", "--dataset", str(tmp_path / "missing")],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 2 and "Traceback" not in result.stderr
    assert parse_json(result.stdout)["error"]["code"] == "INVALID_INPUT"
