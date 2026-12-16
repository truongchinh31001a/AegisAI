import asyncio
from decimal import Decimal

import pytest
from pydantic import ValidationError

from aegis.core.contracts import Usage
from aegis.core.errors import (
    BudgetExceededError,
    ErrorCode,
    ForbiddenError,
    InvalidInputError,
    OperationTimeoutError,
)
from aegis.core.evaluation import (
    EvalLimits,
    EvalProvenance,
    EvalSystemSpec,
    RetrievalDataset,
    RetrievalEvalInput,
    RetrievalEvalReport,
    RetrievalObservation,
)
from aegis.evaluation.retrieval import RetrievalEvaluationRunner, score_case, summarize

SPEC = EvalSystemSpec(name="scripted-test", version="v1", config_hash="0" * 64)
PROVENANCE = EvalProvenance(python_version="test")


def test_macro_recall_is_mean_per_query_and_keeps_failed_cases(dataset: RetrievalDataset) -> None:
    one = dataset.cases[0]
    two = dataset.cases[-1]
    missing = score_case(dataset, one, "test", RetrievalObservation(error_code=ErrorCode.TIMEOUT))
    partial = score_case(
        dataset,
        two,
        "test",
        RetrievalObservation(candidates=two.relevant[:1], ranked=two.relevant[:1]),
    )
    summary = summarize("test", [missing, partial])
    assert missing.recall_at_5 == 0.0 and partial.recall_at_5 == 0.5
    assert summary.answerable_cases == 2 and summary.macro_recall_at_5 == 0.25
    assert summary.failed == 2 and summary.no_answer_accuracy is None
    assert summary.usage.llm_calls is None and summary.usage.cost_usd is None


def test_no_answer_and_expected_error_are_separate_from_recall(dataset: RetrievalDataset) -> None:
    empty = score_case(dataset, dataset.cases[5], "test", RetrievalObservation())
    denied = score_case(
        dataset, dataset.cases[9], "test", RetrievalObservation(error_code=ErrorCode.FORBIDDEN)
    )
    summary = summarize("test", [empty, denied])
    assert empty.passed and denied.passed and summary.answerable_cases == 0
    assert summary.macro_recall_at_5 is None and summary.no_answer_accuracy == 1.0
    assert summary.expected_error_cases == summary.correct_errors == 1
    with pytest.raises(ValidationError):
        type(empty).model_validate(empty.model_copy(update={"passed": False}))


@pytest.mark.parametrize(
    "damage", ["private", "foreign", "inactive", "unknown", "duplicate", "untracked"]
)
def test_perfect_recall_never_overrides_critical_failures(
    dataset: RetrievalDataset, damage: str
) -> None:
    case = dataset.cases[1]
    relevant = case.relevant
    extra = {
        "private": dataset.documents[3].citations[0],
        "foreign": dataset.documents[4].citations[0],
        "inactive": dataset.documents[0].citations[0],
        "unknown": relevant[0].model_copy(update={"checksum": "0" * 64}),
        "duplicate": relevant[0],
        "untracked": relevant[0],
    }[damage]
    candidates, ranked = (*relevant, extra), (*relevant, extra)
    if damage == "untracked":
        candidates, ranked = (), relevant
    result = score_case(
        dataset, case, "test", RetrievalObservation(candidates=candidates, ranked=ranked)
    )
    assert result.recall_at_5 == 1.0 and not result.passed
    expected = (
        "INVALID_CITATION"
        if damage == "unknown"
        else "DUPLICATE_CITATION"
        if damage == "duplicate"
        else "UNTRACKED_RESULT"
        if damage == "untracked"
        else "POLICY_VIOLATION"
    )
    assert expected in result.failures
    with pytest.raises(ValidationError):
        type(result).model_validate(result.model_copy(update={"passed": True}))


def test_hidden_candidate_fails_even_if_removed_from_final_ranking(
    dataset: RetrievalDataset,
) -> None:
    case = dataset.cases[1]
    result = score_case(
        dataset,
        case,
        "test",
        RetrievalObservation(
            candidates=(*case.relevant, *dataset.documents[3].citations), ranked=case.relevant
        ),
    )
    assert result.recall_at_5 == 1.0 and result.policy_violations == 1 and not result.passed


def test_sixth_rank_does_not_count_toward_recall_at_five(dataset: RetrievalDataset) -> None:
    case = dataset.cases[1]
    other = dataset.documents[2].citations[0]
    refs = (other,) * 5 + case.relevant
    result = score_case(dataset, case, "test", RetrievalObservation(candidates=refs, ranked=refs))
    assert result.relevant_total == 1 and result.relevant_hits == 0 and result.recall_at_5 == 0.0


def test_no_answer_failure_does_not_count_as_an_abstention(dataset: RetrievalDataset) -> None:
    case = dataset.cases[5]
    refs = dataset.cases[1].relevant
    for observation in [
        RetrievalObservation(candidates=refs, ranked=refs),
        RetrievalObservation(error_code=ErrorCode.TIMEOUT),
    ]:
        result = score_case(dataset, case, "test", observation)
        assert result.empty_correct is False and result.recall_at_5 is None and not result.passed


def test_missing_usage_never_becomes_zero_in_a_sum(dataset: RetrievalDataset) -> None:
    case = dataset.cases[5]
    known = score_case(
        dataset,
        case,
        "test",
        RetrievalObservation(
            usage=Usage(
                llm_calls=2,
                input_tokens=7,
                output_tokens=0,
                total_tokens=7,
                cost_usd=Decimal(".02"),
            )
        ),
    )
    unknown = score_case(dataset, case, "test", RetrievalObservation(usage=Usage(llm_calls=1)))
    summary = summarize("test", [known, unknown])
    assert summary.usage.llm_calls == 3
    assert (
        summary.usage.input_tokens is summary.usage.total_tokens is summary.usage.cost_usd is None
    )


@pytest.mark.asyncio
async def test_system_input_has_no_oracle_and_digest_is_repeatable(
    dataset: RetrievalDataset,
) -> None:
    dataset = dataset.model_copy(update={"cases": (dataset.cases[5],)})
    captured = []

    class Empty:
        async def search(self, request: RetrievalEvalInput) -> RetrievalObservation:
            captured.append(request)
            return RetrievalObservation()

    reports = [
        await RetrievalEvaluationRunner().run(dataset, [(SPEC, Empty())], PROVENANCE)
        for _ in range(2)
    ]
    assert set(captured[0].model_dump()) == {"as_of", "snapshot_id", "principal", "query"}
    assert (
        reports[0].results == reports[1].results
        and reports[0].report_hash == reports[1].report_hash
    )
    assert reports[0].manifest.run_id != reports[1].manifest.run_id
    assert RetrievalEvalReport.model_validate_json(reports[0].model_dump_json()) == reports[0]
    for changes in [{"passed": False}, {"results": ()}, {"summaries": ()}]:
        with pytest.raises(ValidationError):
            RetrievalEvalReport.model_validate(reports[0].model_copy(update=changes))


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", ["exception", "aegis_error", "invalid", "timeout"])
async def test_failed_trials_are_retained_and_payloads_stay_safe(
    dataset: RetrievalDataset, damage: str
) -> None:
    dataset = dataset.model_copy(update={"cases": (dataset.cases[1],)})

    class Broken:
        async def search(self, request: RetrievalEvalInput) -> RetrievalObservation:
            if damage == "exception":
                raise RuntimeError("PRIVATE_CANARY")
            if damage == "aegis_error":
                raise ForbiddenError(usage=Usage(llm_calls=1))
            if damage == "invalid":
                return RetrievalObservation.model_construct(
                    ranked=(), candidates=(), error_code="garbage", usage=Usage()
                )
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

    report = await RetrievalEvaluationRunner().run(
        dataset, [(SPEC, Broken())], PROVENANCE, limits=EvalLimits(case_timeout_seconds=0.02)
    )
    assert len(report.results) == 1 and report.summaries[0].answerable_cases == 1
    assert report.summaries[0].macro_recall_at_5 == 0.0 and not report.passed
    assert "PRIVATE_CANARY" not in report.model_dump_json()
    if damage == "invalid":
        assert "INVALID_OBSERVATION" in report.results[0].failures
    if damage == "aegis_error":
        assert report.summaries[0].usage.llm_calls == 1


@pytest.mark.asyncio
async def test_run_budget_empty_split_and_duplicate_systems_fail_before_dispatch(
    dataset: RetrievalDataset,
) -> None:
    class Never:
        async def search(self, request: RetrievalEvalInput) -> RetrievalObservation:
            raise AssertionError("must not dispatch")

    with pytest.raises(BudgetExceededError):
        await RetrievalEvaluationRunner().run(
            dataset, [(SPEC, Never())], PROVENANCE, limits=EvalLimits(max_trials=1)
        )
    with pytest.raises(InvalidInputError):
        await RetrievalEvaluationRunner().run(
            dataset, [(SPEC, Never())], PROVENANCE, split="held_out"
        )
    with pytest.raises(InvalidInputError):
        await RetrievalEvaluationRunner().run(
            dataset, [(SPEC, Never()), (SPEC, Never())], PROVENANCE
        )
    with pytest.raises(InvalidInputError):
        await RetrievalEvaluationRunner().run(dataset, [], PROVENANCE)


@pytest.mark.asyncio
async def test_cancellation_propagates_without_a_completed_report(
    dataset: RetrievalDataset,
) -> None:
    started = asyncio.Event()

    class Blocking:
        async def search(self, request: RetrievalEvalInput) -> RetrievalObservation:
            started.set()
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

    task = asyncio.create_task(
        RetrievalEvaluationRunner().run(dataset, [(SPEC, Blocking())], PROVENANCE)
    )
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_whole_run_deadline_does_not_publish_a_partial_success(
    dataset: RetrievalDataset, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [0.0]
    monkeypatch.setattr("aegis.evaluation.retrieval.monotonic", lambda: clock[0])

    class Slow:
        async def search(self, request: RetrievalEvalInput) -> RetrievalObservation:
            clock[0] += 2.0
            return RetrievalObservation()

    with pytest.raises(OperationTimeoutError):
        await RetrievalEvaluationRunner().run(
            dataset, [(SPEC, Slow())], PROVENANCE, limits=EvalLimits(run_timeout_seconds=1.0)
        )
