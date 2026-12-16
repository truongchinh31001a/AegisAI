import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from aegis.core.errors import InvalidInputError, VerificationFailedError
from aegis.core.evaluation import RetrievalEvalReport
from aegis.evaluation.datasets import content_hash
from apps.retrieval_eval import FixtureRetrievalSystem, load_inputs, run_evaluation


@pytest.mark.asyncio
async def test_real_offline_pipelines_keep_known_lexical_miss_and_exact_denominators() -> None:
    dataset, config = load_inputs()
    report = await run_evaluation(dataset, config, ("lexical", "hybrid", "hybrid-context"))
    assert len(report.results) == 48 and not report.passed
    summaries = {item.system: item for item in report.summaries}
    assert summaries["lexical"].passed == 15 and summaries["lexical"].failed == 1
    assert summaries["lexical"].macro_recall_at_5 == pytest.approx(8 / 9)
    assert summaries["lexical"].usage.llm_calls == 0
    for name in ("hybrid", "hybrid-context"):
        row = summaries[name]
        assert row.passed == 16 and row.failed == 0 and row.macro_recall_at_5 == 1.0
        assert row.usage.llm_calls == 30 and row.usage.input_tokens is row.usage.cost_usd is None
    for row in summaries.values():
        assert row.answerable_cases == 9 and row.no_answer_cases == row.correct_empty == 6
        assert row.expected_error_cases == row.correct_errors == 1
        assert row.policy_violations == row.invalid_citations == row.duplicate_citations == 0
    failed = [(row.system, row.case_id, row.failures) for row in report.results if not row.passed]
    assert failed == [("lexical", "support-synonym", ("RECALL_LOSS",))]
    encoded = report.model_dump_json()
    assert all(doc.text not in encoded for doc in dataset.documents)
    assert RetrievalEvalReport.model_validate_json(encoded) == report


@pytest.mark.asyncio
async def test_repeated_cold_run_results_and_hashes_are_identical() -> None:
    dataset, config = load_inputs()
    first = await run_evaluation(dataset, config)
    second = await run_evaluation(dataset, config)
    assert first.manifest.run_id != second.manifest.run_id
    assert first.results == second.results and first.report_hash == second.report_hash
    assert first.manifest.provenance.source_hash
    assert first.manifest.systems[0].config_hash == content_hash(config)


@pytest.mark.asyncio
async def test_configuration_change_has_different_provenance() -> None:
    dataset, config = load_inputs()
    first = await run_evaluation(dataset, config)
    changed = config.model_copy(
        update={"context": config.context.model_copy(update={"max_sources": 1})}
    )
    second = await run_evaluation(dataset, changed)
    assert first.manifest.systems[0].config_hash != second.manifest.systems[0].config_hash
    assert first.report_hash != second.report_hash and not second.passed
    row = next(row for row in second.results if row.case_id == "multiple-relevant")
    assert row.recall_at_5 == 0.5


@pytest.mark.asyncio
async def test_missing_vector_is_a_counted_failure_without_retry_or_fallback() -> None:
    dataset, config = load_inputs()
    config = config.model_copy(
        update={
            "vectors": tuple(entry for entry in config.vectors if entry.text != "debt assistance")
        }
    )
    report = await run_evaluation(dataset, config, ("hybrid",))
    row = next(row for row in report.results if row.case_id == "support-synonym")
    assert row.observation.error_code.value == "PROVIDER_UNAVAILABLE"
    assert row.observation.usage.llm_calls == 2 and row.recall_at_5 == 0.0 and not row.passed


def test_repinning_changed_text_does_not_bless_old_chunk_identity() -> None:
    dataset, config = load_inputs()
    doc = dataset.documents[0]
    text = doc.text + " Added text."
    changed = doc.model_copy(
        update={"text": text, "source_checksum": hashlib.sha256(text.encode()).hexdigest()}
    )
    dataset = dataset.model_copy(update={"documents": (changed, *dataset.documents[1:])})
    config = config.model_copy(update={"dataset_hash": content_hash(dataset)})
    with pytest.raises(VerificationFailedError):
        FixtureRetrievalSystem(
            dataset.documents,
            dataset.snapshots,
            dataset.ingestion,
            dataset.pipeline_version,
            config,
            "lexical",
        )


@pytest.mark.asyncio
async def test_wrong_dataset_pin_prevents_execution() -> None:
    dataset, config = load_inputs()
    with pytest.raises(VerificationFailedError):
        await run_evaluation(dataset, config.model_copy(update={"dataset_hash": "0" * 64}))


@pytest.mark.parametrize(
    "body", ['{"x":1,"x":2}', '{"x":NaN}', '{"x":1e999}', "PRIVATE_CANARY", "{}"]
)
def test_loader_rejects_bad_json_without_raw_payload(body: str, tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text(body, encoding="utf-8")
    with pytest.raises(InvalidInputError) as error:
        load_inputs(path)
    assert "PRIVATE_CANARY" not in str(error.value.to_dict())


def test_loader_missing_and_oversized_files_are_safe(tmp_path: Path) -> None:
    with pytest.raises(InvalidInputError):
        load_inputs(tmp_path / "missing.json")
    oversized = tmp_path / "large.json"
    oversized.write_bytes(b" " * 4_000_001)
    with pytest.raises(InvalidInputError):
        load_inputs(oversized)


@pytest.mark.parametrize(
    "arguments,exit_code",
    [
        ([], 0),
        (["--systems", "lexical", "hybrid", "hybrid-context"], 1),
        (["--split", "held_out"], 2),
    ],
)
def test_cli_outputs_machine_readable_report_and_meaningful_exit_code(
    arguments: list[str], exit_code: int
) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "apps.retrieval_eval", *arguments],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == exit_code and not result.stderr
    payload = json.loads(result.stdout)
    if exit_code == 2:
        assert payload["error"]["code"] == "INVALID_INPUT"
    else:
        assert payload["passed"] is (exit_code == 0)
        assert payload["manifest"]["split"] == "dev"
        assert len(payload["results"]) == (16 if exit_code == 0 else 48)


def test_cli_missing_file_has_safe_error_and_no_traceback(tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "apps.retrieval_eval", "--dataset", str(tmp_path / "missing.json")],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 2 and not result.stderr
    assert json.loads(result.stdout)["error"]["code"] == "INVALID_INPUT"
