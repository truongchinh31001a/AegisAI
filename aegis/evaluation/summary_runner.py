"""Bounded conformance evaluation; expected labels never enter the system input."""

import asyncio
from datetime import UTC, datetime
from hashlib import sha256
from uuid import uuid4

from pydantic import ValidationError

from aegis.core.contracts import Usage, validate_contract
from aegis.core.errors import (
    AegisError,
    BudgetExceededError,
    ErrorCode,
    InvalidInputError,
    OperationTimeoutError,
    VerificationFailedError,
)
from aegis.core.evaluation import EvalProvenance, EvalSplit
from aegis.core.json import canonical_json
from aegis.core.summary_evaluation import (
    SummaryEvalConfig,
    SummaryEvalDataset,
    SummaryEvalManifest,
    SummaryEvalObservation,
    SummaryEvalPin,
    SummaryEvalReport,
    SummaryEvalRow,
    SummaryEvalSystem,
    summary_eval_failures,
    summary_eval_metrics,
)
from aegis.core.verification import verification_digest, verification_principal_hash
from aegis.evaluation.summary_datasets import validate_summary_dataset


def _cancelled() -> None:
    task = asyncio.current_task()
    if task is not None and task.cancelling():
        raise asyncio.CancelledError()


def _usage(value: object) -> Usage:
    try:
        return Usage.model_validate(value)
    except ValidationError:
        return Usage()


def summary_case_pins(dataset: SummaryEvalDataset, split: EvalSplit) -> tuple[SummaryEvalPin, ...]:
    references = {a.reference_id: a.reference for a in dataset.references}
    return tuple(
        SummaryEvalPin(
            case_id=case.case_id,
            input_hash=verification_digest(case.input),
            oracle_hash=verification_digest(case.oracle),
            scope_hash=verification_digest(case.input.scope),
            principal_hash=verification_principal_hash(case.input.principal),
            candidate_hash=sha256(case.input.candidate.encode()).hexdigest(),
            reference_hash=verification_digest(references[case.reference_id]),
            revision=references[case.reference_id].revision,
        )
        for case in dataset.cases
        if case.split == split
    )


def validate_summary_report(
    value: object,
    dataset: SummaryEvalDataset,
    config: SummaryEvalConfig,
) -> SummaryEvalReport:
    """Check a saved report against the external pinned dataset/config, not itself."""
    dataset = validate_summary_dataset(dataset)
    config = validate_contract(SummaryEvalConfig, config)
    try:
        report = SummaryEvalReport.model_validate(value)
    except ValidationError:
        raise VerificationFailedError() from None
    manifest = report.manifest
    if (
        verification_digest(dataset) != config.dataset_hash
        or (
            manifest.dataset_id,
            manifest.dataset_version,
            manifest.dataset_hash,
            manifest.config_hash,
            manifest.system_version,
            manifest.limits,
        )
        != (
            dataset.dataset_id,
            dataset.version,
            config.dataset_hash,
            verification_digest(config),
            config.system_version,
            config.limits,
        )
        or manifest.cases != summary_case_pins(dataset, manifest.split)
    ):
        raise VerificationFailedError()
    return report


class SummaryEvaluationRunner:
    async def run(
        self,
        dataset: SummaryEvalDataset,
        config: SummaryEvalConfig,
        system: SummaryEvalSystem,
        provenance: EvalProvenance,
        *,
        split: EvalSplit = "dev",
    ) -> SummaryEvalReport:
        _cancelled()
        dataset = validate_summary_dataset(dataset)
        config = validate_contract(SummaryEvalConfig, config)
        provenance = validate_contract(EvalProvenance, provenance)
        if verification_digest(dataset) != config.dataset_hash:
            raise VerificationFailedError()
        cases = tuple(c for c in dataset.cases if c.split == split)
        if not cases:
            raise InvalidInputError()
        if len(cases) > config.limits.max_trials:
            raise BudgetExceededError()
        pins = summary_case_pins(dataset, split)
        manifest = SummaryEvalManifest(
            run_id=uuid4().hex,
            started_at=datetime.now(UTC),
            dataset_id=dataset.dataset_id,
            dataset_version=dataset.version,
            dataset_hash=config.dataset_hash,
            config_hash=verification_digest(config),
            split=split,
            system_version=config.system_version,
            provenance=provenance,
            limits=config.limits,
            cases=pins,
        )
        loop = asyncio.get_running_loop()
        deadline = loop.time() + config.limits.run_timeout_seconds
        rows: list[SummaryEvalRow] = []
        for case, pin in zip(cases, pins, strict=True):
            _cancelled()
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise OperationTimeoutError()
            duration = min(remaining, config.limits.case_timeout_seconds)
            case_deadline = loop.time() + duration
            invalid = False
            timer = asyncio.timeout(duration)
            try:
                async with timer:
                    try:
                        raw = await system.evaluate(case.input.model_copy(deep=True))
                    finally:
                        _cancelled()
                try:
                    observation = SummaryEvalObservation.model_validate(raw)
                except ValidationError:
                    invalid = True
                    measured = (
                        raw.usage
                        if isinstance(raw, SummaryEvalObservation)
                        else (raw.get("usage") if isinstance(raw, dict) else None)
                    )
                    observation = SummaryEvalObservation(
                        error_code=ErrorCode.VERIFICATION_FAILED,
                        usage=_usage(measured),
                    )
            except TimeoutError:
                observation = SummaryEvalObservation(error_code=ErrorCode.TIMEOUT)
            except AegisError as error:
                observation = SummaryEvalObservation(
                    error_code=error.code, usage=_usage(error.usage)
                )
            except Exception:
                observation = SummaryEvalObservation(error_code=ErrorCode.INTERNAL_ERROR)
            finally:
                _cancelled()
            if loop.time() >= deadline:
                # An aborted run has no completed report; never omit remaining
                # cases and claim success from the completed prefix.
                raise OperationTimeoutError()
            if timer.expired() or loop.time() >= case_deadline:
                invalid = False
                observation = SummaryEvalObservation(
                    error_code=ErrorCode.TIMEOUT, usage=observation.usage
                )
            failures = summary_eval_failures(pin, case.oracle, observation, invalid)
            rows.append(
                SummaryEvalRow(
                    case_id=case.case_id,
                    oracle=case.oracle,
                    observation=observation,
                    invalid_observation=invalid,
                    failures=failures,
                    passed=not failures,
                )
            )
        results = tuple(rows)
        payload = {
            "manifest": manifest.model_dump(mode="json"),
            "results": [row.model_dump(mode="json") for row in results],
            "metrics": summary_eval_metrics(results).model_dump(mode="json"),
            "passed": all(row.passed for row in results),
        }
        digest_payload = payload | {
            "manifest": manifest.model_dump(mode="json", exclude={"run_id", "started_at"})
        }
        payload["report_hash"] = sha256(canonical_json(digest_payload).encode()).hexdigest()
        _cancelled()
        if loop.time() >= deadline:
            raise OperationTimeoutError()
        try:
            report = validate_summary_report(payload, dataset, config)
        finally:
            _cancelled()
        if loop.time() >= deadline:
            raise OperationTimeoutError()
        return report
