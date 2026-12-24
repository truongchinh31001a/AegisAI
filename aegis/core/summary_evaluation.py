"""Public synthetic verifier-conformance datasets and internally checked reports."""

from decimal import Context, Decimal, localcontext
from hashlib import sha256
from typing import Annotated, Literal, Protocol, Self

from pydantic import AwareDatetime, Field, StrictBool, model_validator

from aegis.core.contracts import SHA256, Contract, Identifier, NonNegativeInt, Principal, Usage
from aegis.core.errors import ErrorCode
from aegis.core.evaluation import EvalLimits, EvalProvenance, EvalSplit
from aegis.core.json import canonical_json
from aegis.core.verification import (
    SUMMARY_CHECKS,
    SummaryVerificationReference,
    SummaryVerificationReport,
    SummaryVerificationScope,
    VerificationCheck,
    VerificationStatus,
    verification_digest,
    verification_status,
)


class SummaryEvalInput(Contract):
    """No case ID, split, family, gold checks or expected error enters the system."""

    scope: SummaryVerificationScope
    principal: Principal
    candidate: Annotated[str, Field(strict=True, max_length=131072, repr=False)]


class SummaryEvalOracle(Contract):
    status: VerificationStatus | None = None
    checks: Annotated[tuple[VerificationCheck, ...], Field(max_length=9)] = ()
    error_code: Literal[ErrorCode.FORBIDDEN] | None = None

    @model_validator(mode="after")
    def explicit_expected_outcome(self) -> Self:
        if self.error_code is not None:
            if self.status is not None or self.checks:
                raise ValueError("Denied cases cannot expect report data")
        elif (
            self.status is None
            or tuple(c.name for c in self.checks) != SUMMARY_CHECKS
            or verification_status(self.checks) != self.status
        ):
            raise ValueError("Report cases require every independent expected check")
        if self.checks and (
            self.checks[0].outcome != "PASS"
            and any(c.outcome != "UNKNOWN" for c in self.checks[1:])
            or self.checks[4].outcome != "PASS"
            and any(c.outcome != "UNKNOWN" for c in self.checks[5:])
        ):
            raise ValueError("Oracle cannot check claims unavailable from schema or source")
        return self


class SummaryEvalAuthority(Contract):
    reference_id: Identifier
    principal: Principal
    reference: SummaryVerificationReference = Field(repr=False)


class SummaryEvalCase(Contract):
    case_id: Identifier
    family: Identifier
    split: EvalSplit
    reference_id: Identifier
    input: SummaryEvalInput = Field(repr=False)
    oracle: SummaryEvalOracle = Field(repr=False)


class SummaryEvalDataset(Contract):
    schema_version: Literal["summary-conformance-dataset-v1"] = "summary-conformance-dataset-v1"
    dataset_id: Identifier
    version: Identifier
    synthetic: Literal[True] = True
    visibility: Literal["public-conformance"] = "public-conformance"
    references: Annotated[
        tuple[SummaryEvalAuthority, ...], Field(min_length=1, max_length=32, repr=False)
    ]
    cases: Annotated[tuple[SummaryEvalCase, ...], Field(min_length=1, max_length=256, repr=False)]


class SummaryEvalConfig(Contract):
    schema_version: Literal["summary-conformance-config-v1"] = "summary-conformance-config-v1"
    dataset_hash: SHA256
    system_version: Identifier
    limits: EvalLimits = Field(default_factory=EvalLimits)


class SummaryEvalObservation(Contract):
    report: SummaryVerificationReport | None = None
    error_code: ErrorCode | None = None
    usage: Usage = Field(default_factory=Usage)

    @model_validator(mode="after")
    def report_or_failure(self) -> Self:
        if (self.report is None) == (self.error_code is None):
            raise ValueError("Exactly one report or error is required")
        return self


class SummaryEvalSystem(Protocol):
    async def evaluate(self, request: SummaryEvalInput) -> SummaryEvalObservation: ...


class SummaryEvalPin(Contract):
    case_id: Identifier
    input_hash: SHA256
    oracle_hash: SHA256
    scope_hash: SHA256
    principal_hash: SHA256
    candidate_hash: SHA256
    reference_hash: SHA256
    revision: NonNegativeInt


class SummaryEvalManifest(Contract):
    schema_version: Literal["summary-conformance-report-v1"] = "summary-conformance-report-v1"
    run_id: Identifier
    started_at: AwareDatetime
    dataset_id: Identifier
    dataset_version: Identifier
    dataset_hash: SHA256
    config_hash: SHA256
    split: EvalSplit
    system_version: Identifier
    provenance: EvalProvenance
    limits: EvalLimits
    cases: Annotated[tuple[SummaryEvalPin, ...], Field(min_length=1, max_length=256)]


type SummaryEvalFailure = Literal[
    "INVALID_OBSERVATION",
    "FOREIGN_REPORT",
    "UNEXPECTED_ERROR",
    "ERROR_MISMATCH",
    "STATUS_MISMATCH",
    "CHECK_MISMATCH",
]


def summary_eval_failures(
    pin: SummaryEvalPin,
    oracle: SummaryEvalOracle,
    observation: SummaryEvalObservation,
    invalid: bool,
) -> tuple[SummaryEvalFailure, ...]:
    failures: list[SummaryEvalFailure] = []
    if invalid:
        failures.append("INVALID_OBSERVATION")
    report = observation.report
    if report is not None and (
        (
            report.scope_hash,
            report.principal_hash,
            report.candidate_hash,
            report.reference_hash,
            report.revision,
        )
        != (
            pin.scope_hash,
            pin.principal_hash,
            pin.candidate_hash,
            pin.reference_hash,
            pin.revision,
        )
    ):
        failures.append("FOREIGN_REPORT")
    if oracle.error_code is not None:
        if observation.error_code != oracle.error_code:
            failures.append("ERROR_MISMATCH")
    elif report is None:
        failures.append("UNEXPECTED_ERROR")
    else:
        if report.status != oracle.status:
            failures.append("STATUS_MISMATCH")
        if report.checks != oracle.checks:
            failures.append("CHECK_MISMATCH")
    return tuple(failures)


class SummaryEvalRow(Contract):
    case_id: Identifier
    oracle: SummaryEvalOracle
    observation: SummaryEvalObservation
    invalid_observation: StrictBool = False
    failures: tuple[SummaryEvalFailure, ...]
    passed: StrictBool


type SummaryRate = Annotated[float, Field(strict=True, ge=0, le=1)]


class SummaryEvalMetrics(Contract):
    cases: NonNegativeInt
    passed: NonNegativeInt
    failed: NonNegativeInt
    report_cases: NonNegativeInt
    correct_reports: NonNegativeInt
    report_accuracy: SummaryRate | None
    denied_cases: NonNegativeInt
    correct_denials: NonNegativeInt
    denial_accuracy: SummaryRate | None
    false_acceptances: NonNegativeInt
    unknown_usage_cases: NonNegativeInt
    usage: Usage


def summary_eval_metrics(rows: tuple[SummaryEvalRow, ...]) -> SummaryEvalMetrics:
    reports = tuple(r for r in rows if r.oracle.error_code is None)
    denials = tuple(r for r in rows if r.oracle.error_code is not None)
    correct_reports = sum(r.passed for r in reports)
    correct_denials = sum(r.passed for r in denials)
    measured: dict[str, object] = {}
    with localcontext(Context(prec=50)):
        for name in Usage.model_fields:
            values = [getattr(r.observation.usage, name) for r in rows]
            measured[name] = (
                None
                if not rows or any(v is None for v in values)
                else sum(values, start=Decimal(0) if name == "cost_usd" else 0)
            )
    return SummaryEvalMetrics(
        cases=len(rows),
        passed=sum(r.passed for r in rows),
        failed=sum(not r.passed for r in rows),
        report_cases=len(reports),
        correct_reports=correct_reports,
        report_accuracy=correct_reports / len(reports) if reports else None,
        denied_cases=len(denials),
        correct_denials=correct_denials,
        denial_accuracy=correct_denials / len(denials) if denials else None,
        false_acceptances=sum(
            r.observation.report is not None
            and r.observation.report.status == "PASSED"
            and (r.oracle.status != "PASSED" or bool(r.failures))
            for r in rows
        ),
        unknown_usage_cases=sum(
            any(getattr(r.observation.usage, name) is None for name in Usage.model_fields)
            for r in rows
        ),
        usage=Usage.model_validate(measured),
    )


class SummaryEvalReport(Contract):
    manifest: SummaryEvalManifest
    results: Annotated[tuple[SummaryEvalRow, ...], Field(min_length=1, max_length=256)]
    metrics: SummaryEvalMetrics
    passed: StrictBool
    report_hash: SHA256

    @model_validator(mode="after")
    def checked_report(self) -> Self:
        ids = [pin.case_id for pin in self.manifest.cases]
        if (
            len(set(ids)) != len(ids)
            or [row.case_id for row in self.results] != ids
            or len(ids) > self.manifest.limits.max_trials
        ):
            raise ValueError("Every planned case must appear once in exact manifest order")
        for pin, row in zip(self.manifest.cases, self.results, strict=True):
            expected = summary_eval_failures(
                pin, row.oracle, row.observation, row.invalid_observation
            )
            if (
                verification_digest(row.oracle) != pin.oracle_hash
                or row.failures != expected
                or row.passed != (not expected)
                or row.invalid_observation
                and row.observation.error_code != ErrorCode.VERIFICATION_FAILED
            ):
                raise ValueError("Row oracle, mandatory failures and verdict must agree")
        if self.metrics != summary_eval_metrics(self.results) or self.passed != all(
            row.passed for row in self.results
        ):
            raise ValueError("Metrics and run verdict must retain every failed case")
        payload = self.model_dump(mode="json", exclude={"report_hash"})
        payload["manifest"].pop("run_id")
        payload["manifest"].pop("started_at")
        if sha256(canonical_json(payload).encode()).hexdigest() != self.report_hash:
            raise ValueError("Report hash differs from recorded evidence")
        return self
