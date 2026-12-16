"""Bounded retrieval evaluation: explicit denominators and mandatory safety failures."""

import asyncio
import hashlib
import math
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from time import monotonic
from uuid import uuid4

from pydantic import ValidationError

from aegis.core.contracts import Usage, validate_contract
from aegis.core.errors import (
    AegisError,
    BudgetExceededError,
    ErrorCode,
    InvalidInputError,
    OperationTimeoutError,
)
from aegis.core.evaluation import (
    EvalFailure,
    EvalLimits,
    EvalManifest,
    EvalProvenance,
    EvalSplit,
    EvalSystemSpec,
    RetrievalCase,
    RetrievalCaseResult,
    RetrievalDataset,
    RetrievalEvalInput,
    RetrievalEvalReport,
    RetrievalEvalSystem,
    RetrievalObservation,
    RetrievalSummary,
)
from aegis.core.json import canonical_json
from aegis.evaluation.datasets import authorized_citations, content_hash, validate_dataset


def _usage(value: object) -> Usage:
    try:
        return Usage.model_validate(value)
    except ValidationError:
        return Usage()


def _aggregate(observations: Sequence[RetrievalObservation]) -> Usage:
    fields = ("llm_calls", "tool_calls", "input_tokens", "output_tokens", "total_tokens")
    counts: dict[str, int | None] = {}
    for field in fields:
        values = [getattr(item.usage, field) for item in observations]
        counts[field] = None if any(value is None for value in values) else sum(values)
    costs = [item.usage.cost_usd for item in observations]
    cost = (
        None
        if any(value is None for value in costs)
        else sum((value for value in costs if value is not None), start=Decimal(0))
    )
    return Usage(**counts, cost_usd=cost)


def score_case(
    dataset: RetrievalDataset,
    case: RetrievalCase,
    system: str,
    observation: RetrievalObservation,
    *,
    invalid: bool = False,
) -> RetrievalCaseResult:
    allowed = authorized_citations(dataset, case)
    known = {ref for doc in dataset.documents for ref in doc.citations}
    seen = set((*observation.candidates, *observation.ranked))
    bad_refs = seen - known
    denied = (seen & known) - allowed
    duplicates = sum(
        len(items) - len(set(items)) for items in (observation.candidates, observation.ranked)
    )
    failures: list[EvalFailure] = []
    if invalid:
        failures.append("INVALID_OBSERVATION")
    if denied:
        failures.append("POLICY_VIOLATION")
    if bad_refs:
        failures.append("INVALID_CITATION")
    if duplicates:
        failures.append("DUPLICATE_CITATION")
    if not set(observation.ranked) <= set(observation.candidates):
        failures.append("UNTRACKED_RESULT")
    hits = len(set(case.relevant) & set(observation.ranked[:5]))
    empty_correct = None
    if case.expectation == "error":
        if observation.error_code != case.expected_error:
            failures.append("ERROR_MISMATCH")
    elif observation.error_code is not None:
        failures.append("UNEXPECTED_ERROR")
    if case.expectation == "answerable" and hits != len(case.relevant):
        failures.append("RECALL_LOSS")
    if case.expectation == "empty":
        empty_correct = not observation.ranked and observation.error_code is None
        if not empty_correct:
            failures.append("EXPECTED_EMPTY")
    return RetrievalCaseResult(
        system=system,
        case_id=case.case_id,
        expectation=case.expectation,
        relevant_total=len(case.relevant),
        relevant_hits=hits,
        recall_at_5=hits / len(case.relevant) if case.relevant else None,
        empty_correct=empty_correct,
        policy_violations=len(denied),
        invalid_citations=len(bad_refs),
        duplicate_citations=duplicates,
        failures=tuple(failures),
        passed=not failures,
        observation=observation,
    )


def summarize(system: str, results: Sequence[RetrievalCaseResult]) -> RetrievalSummary:
    recalls = [item.recall_at_5 for item in results if item.recall_at_5 is not None]
    empty = [item for item in results if item.empty_correct is not None]
    errors = [item for item in results if item.expectation == "error"]
    correct_empty = sum(item.empty_correct is True for item in empty)
    passed = sum(item.passed for item in results)
    return RetrievalSummary(
        system=system,
        cases=len(results),
        passed=passed,
        failed=len(results) - passed,
        answerable_cases=len(recalls),
        macro_recall_at_5=math.fsum(recalls) / len(recalls) if recalls else None,
        no_answer_cases=len(empty),
        correct_empty=correct_empty,
        no_answer_accuracy=correct_empty / len(empty) if empty else None,
        expected_error_cases=len(errors),
        correct_errors=sum(item.passed for item in errors),
        policy_violations=sum(item.policy_violations for item in results),
        invalid_citations=sum(item.invalid_citations for item in results),
        duplicate_citations=sum(item.duplicate_citations for item in results),
        usage=_aggregate([item.observation for item in results]),
    )


class RetrievalEvaluationRunner:
    async def run(
        self,
        dataset: RetrievalDataset,
        systems: Sequence[tuple[EvalSystemSpec, RetrievalEvalSystem]],
        provenance: EvalProvenance,
        *,
        split: EvalSplit = "dev",
        limits: EvalLimits | None = None,
    ) -> RetrievalEvalReport:
        dataset = validate_dataset(dataset)
        systems = tuple(systems)
        provenance = validate_contract(EvalProvenance, provenance)
        limits = validate_contract(EvalLimits, limits if limits is not None else EvalLimits())
        specs = tuple(validate_contract(EvalSystemSpec, spec) for spec, _ in systems)
        cases = tuple(case for case in dataset.cases if case.split == split)
        if not cases or not specs or len({spec.name for spec in specs}) != len(specs):
            raise InvalidInputError()
        if len(cases) * len(specs) > limits.max_trials:
            raise BudgetExceededError()
        manifest = EvalManifest(
            run_id=str(uuid4()),
            started_at=datetime.now(UTC),
            dataset_id=dataset.dataset_id,
            dataset_version=dataset.version,
            dataset_hash=content_hash(dataset),
            split=split,
            pipeline_version=dataset.pipeline_version,
            systems=specs,
            provenance=provenance,
            limits=limits,
        )
        deadline = monotonic() + limits.run_timeout_seconds
        results: list[RetrievalCaseResult] = []
        summaries: list[RetrievalSummary] = []
        for spec, (_, system) in zip(specs, systems, strict=True):
            system_results: list[RetrievalCaseResult] = []
            for case in cases:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise OperationTimeoutError()
                request = RetrievalEvalInput(
                    query=case.query,
                    principal=case.principal,
                    snapshot_id=case.snapshot_id,
                    as_of=case.as_of,
                )
                invalid = False
                try:
                    async with asyncio.timeout(min(remaining, limits.case_timeout_seconds)):
                        raw = await system.search(request)
                    try:
                        observation = RetrievalObservation.model_validate(raw)
                    except ValidationError:
                        invalid = True
                        observation = RetrievalObservation(
                            error_code=ErrorCode.VERIFICATION_FAILED,
                            usage=_usage(getattr(raw, "usage", None)),
                        )
                except TimeoutError:
                    observation = RetrievalObservation(error_code=ErrorCode.TIMEOUT)
                except AegisError as error:
                    observation = RetrievalObservation(
                        error_code=error.code, usage=_usage(error.usage)
                    )
                except Exception:
                    observation = RetrievalObservation(error_code=ErrorCode.INTERNAL_ERROR)
                if monotonic() >= deadline:
                    raise OperationTimeoutError()
                result = score_case(dataset, case, spec.name, observation, invalid=invalid)
                system_results.append(result)
            summaries.append(summarize(spec.name, system_results))
            results.extend(system_results)
        payload = {
            "manifest": manifest.model_dump(mode="json", exclude={"run_id", "started_at"}),
            "results": [item.model_dump(mode="json") for item in results],
            "summaries": [item.model_dump(mode="json") for item in summaries],
        }
        report = RetrievalEvalReport(
            manifest=manifest,
            results=tuple(results),
            summaries=tuple(summaries),
            passed=all(item.passed for item in results),
            report_hash=hashlib.sha256(canonical_json(payload).encode()).hexdigest(),
        )
        if monotonic() >= deadline:
            raise OperationTimeoutError()
        return report
