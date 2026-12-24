"""EVAL-04/05: safe denominators, pinned observations and bounded trial execution."""

import asyncio
from decimal import Decimal
from time import sleep

import pytest

from aegis.core.contracts import Usage
from aegis.core.errors import (
    BudgetExceededError,
    ErrorCode,
    ForbiddenError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.evaluation import EvalProvenance
from aegis.core.summary_evaluation import (
    SummaryEvalConfig,
    SummaryEvalDataset,
    SummaryEvalInput,
    SummaryEvalObservation,
    SummaryEvalReport,
)
from aegis.core.verification import verification_digest
from aegis.evaluation.summary_runner import SummaryEvaluationRunner
from apps.summary_eval import FixtureSummarySystem, load_inputs


def inputs(
    *, indices: tuple[int, ...] = (0, 1, 11)
) -> tuple[SummaryEvalDataset, SummaryEvalConfig]:
    dataset, config = load_inputs()
    cases = tuple(dataset.cases[i] for i in indices)
    used = {c.reference_id for c in cases}
    dataset = dataset.model_copy(
        update={
            "cases": cases,
            "references": tuple(a for a in dataset.references if a.reference_id in used),
        }
    )
    return dataset, config.model_copy(update={"dataset_hash": verification_digest(dataset)})


PROVENANCE = EvalProvenance(python_version="synthetic-test")


@pytest.mark.asyncio
async def test_failures_stay_in_denominator_and_usage_remains_unknown() -> None:
    dataset, config = inputs()
    calls = []

    class Failed:
        async def evaluate(self, request: SummaryEvalInput) -> SummaryEvalObservation:
            calls.append(request)
            raise ProviderUnavailableError()

    report = await SummaryEvaluationRunner().run(dataset, config, Failed(), PROVENANCE)
    assert len(calls) == 3 and report.metrics.cases == 3 and report.metrics.failed == 3
    assert report.metrics.report_cases == 2 and report.metrics.report_accuracy == 0.0
    assert report.metrics.denied_cases == 1 and report.metrics.denial_accuracy == 0.0
    assert report.metrics.unknown_usage_cases == 3 and report.metrics.usage.cost_usd is None
    assert not report.passed
    assert set(SummaryEvalInput.model_fields) == {"scope", "principal", "candidate"}


@pytest.mark.parametrize("indices,empty", [((0,), "denial_accuracy"), ((11,), "report_accuracy")])
@pytest.mark.asyncio
async def test_zero_denominator_is_null(indices: tuple[int, ...], empty: str) -> None:
    dataset, config = inputs(indices=indices)
    report = await SummaryEvaluationRunner().run(
        dataset, config, FixtureSummarySystem(dataset), PROVENANCE
    )
    assert report.passed and getattr(report.metrics, empty) is None


@pytest.mark.parametrize(
    "change,error",
    [
        ("pin", VerificationFailedError),
        ("limit", BudgetExceededError),
        ("held_out", InvalidInputError),
    ],
)
@pytest.mark.asyncio
async def test_invalid_run_makes_zero_system_calls(change: str, error: type[Exception]) -> None:
    dataset, config = inputs()

    class Never:
        async def evaluate(self, request: SummaryEvalInput) -> SummaryEvalObservation:
            pytest.fail("invalid run reached system")

    if change == "pin":
        config = config.model_copy(update={"dataset_hash": "0" * 64})
    if change == "limit":
        config = config.model_copy(
            update={"limits": config.limits.model_copy(update={"max_trials": 1})}
        )
    with pytest.raises(error):
        await SummaryEvaluationRunner().run(
            dataset,
            config,
            Never(),
            PROVENANCE,
            split="held_out" if change == "held_out" else "dev",
        )


@pytest.mark.parametrize("kind", ["unknown", "typed", "invalid", "foreign"])
@pytest.mark.asyncio
async def test_bad_system_output_is_counted_and_cannot_publish_false_acceptance(kind: str) -> None:
    dataset, config = inputs(indices=(1,))
    actual = FixtureSummarySystem(dataset)

    class Bad:
        async def evaluate(self, request: SummaryEvalInput) -> SummaryEvalObservation:
            if kind == "unknown":
                raise RuntimeError("private-canary")
            if kind == "typed":
                raise OperationTimeoutError()
            if kind == "invalid":
                return SummaryEvalObservation.model_construct(
                    report=None, error_code=None, usage=Usage()
                )
            result = await actual.evaluate(request)
            return result.model_copy(
                update={"report": result.report.model_copy(update={"scope_hash": "0" * 64})}
            )

    report = await SummaryEvaluationRunner().run(dataset, config, Bad(), PROVENANCE)
    assert not report.passed and report.metrics.cases == 1 and report.metrics.failed == 1
    assert "canary" not in report.model_dump_json()
    assert report.results[0].invalid_observation == (kind in {"invalid", "foreign"})


@pytest.mark.parametrize("late", ["await", "suppress", "no_yield"])
@pytest.mark.asyncio
async def test_case_timeout_is_counted_even_when_system_suppresses_cancellation(late: str) -> None:
    dataset, config = inputs(indices=(0,))
    config = config.model_copy(
        update={"limits": config.limits.model_copy(update={"case_timeout_seconds": 0.01})}
    )
    actual = FixtureSummarySystem(dataset)

    class Slow:
        async def evaluate(self, request: SummaryEvalInput) -> SummaryEvalObservation:
            if late == "no_yield":
                sleep(0.03)
            else:
                try:
                    await asyncio.sleep(1)
                except asyncio.CancelledError:
                    if late == "await":
                        raise
            return await actual.evaluate(request)

    report = await SummaryEvaluationRunner().run(dataset, config, Slow(), PROVENANCE)
    assert (
        report.metrics.failed == 1 and report.results[0].observation.error_code == ErrorCode.TIMEOUT
    )


@pytest.mark.asyncio
async def test_shared_run_timeout_never_publishes_a_successful_prefix() -> None:
    dataset, config = inputs()
    config = config.model_copy(
        update={"limits": config.limits.model_copy(update={"run_timeout_seconds": 0.01})}
    )

    class Slow:
        async def evaluate(self, request: SummaryEvalInput) -> SummaryEvalObservation:
            await asyncio.sleep(1)
            return SummaryEvalObservation(error_code=ErrorCode.TIMEOUT)

    with pytest.raises(OperationTimeoutError):
        await SummaryEvaluationRunner().run(dataset, config, Slow(), PROVENANCE)


@pytest.mark.parametrize("error", [RuntimeError, ForbiddenError])
@pytest.mark.asyncio
async def test_system_error_never_masks_requested_cancel(error: type[Exception]) -> None:
    dataset, config = inputs()

    class Cancel:
        async def evaluate(self, request: SummaryEvalInput) -> SummaryEvalObservation:
            task = asyncio.current_task()
            assert task is not None
            task.cancel()
            raise error()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.create_task(
            SummaryEvaluationRunner().run(dataset, config, Cancel(), PROVENANCE)
        )


@pytest.mark.asyncio
async def test_actual_cancel_reaches_active_evaluation() -> None:
    dataset, config = inputs()
    entered, cancelled = asyncio.Event(), asyncio.Event()

    class Waiting:
        async def evaluate(self, request: SummaryEvalInput) -> SummaryEvalObservation:
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
            raise AssertionError("unreachable")

    task = asyncio.create_task(
        SummaryEvaluationRunner().run(dataset, config, Waiting(), PROVENANCE)
    )
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancelled.is_set()


@pytest.mark.asyncio
async def test_failed_usage_is_aggregated_exactly_without_context_dependence() -> None:
    dataset, config = inputs()

    class Measured:
        async def evaluate(self, request: SummaryEvalInput) -> SummaryEvalObservation:
            raise ProviderUnavailableError(
                usage=Usage(
                    llm_calls=1,
                    tool_calls=0,
                    input_tokens=2,
                    output_tokens=3,
                    total_tokens=5,
                    cost_usd=Decimal(".0001"),
                )
            )

    report = await SummaryEvaluationRunner().run(dataset, config, Measured(), PROVENANCE)
    assert report.metrics.failed == 3 and report.metrics.usage.llm_calls == 3
    assert report.metrics.usage.total_tokens == 15 and report.metrics.usage.cost_usd == Decimal(
        ".0003"
    )
    assert SummaryEvalReport.model_validate_json(report.model_dump_json()) == report
