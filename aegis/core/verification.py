"""Point-in-time structured summary verification, not a task success credential."""

from hashlib import sha256
from typing import Annotated, Literal, Protocol, Self

from pydantic import Field, model_validator

from aegis.core.bnpl import BNPLProvenance, BNPLSummaryArgs, BNPLSummaryResult
from aegis.core.contracts import SHA256, Contract, Evidence, Identifier, NonNegativeInt, Principal
from aegis.core.json import canonical_json

type VerificationCheckName = Literal[
    "SCHEMA",
    "SCOPE",
    "PROVENANCE",
    "EVIDENCE",
    "COMPLETENESS",
    "ROWS",
    "CURRENCIES",
    "AMOUNTS",
    "FLAGGED",
]
type CheckOutcome = Literal["PASS", "FAIL", "UNKNOWN"]
type VerificationStatus = Literal["PASSED", "FAILED", "INCOMPLETE"]

SUMMARY_CHECKS: tuple[VerificationCheckName, ...] = (
    "SCHEMA",
    "SCOPE",
    "PROVENANCE",
    "EVIDENCE",
    "COMPLETENESS",
    "ROWS",
    "CURRENCIES",
    "AMOUNTS",
    "FLAGGED",
)


def verification_digest(value: Contract) -> str:
    return sha256(canonical_json(value.model_dump(mode="json")).encode()).hexdigest()


def verification_principal_hash(principal: Principal) -> str:
    payload = principal.model_dump(mode="json")
    payload["roles"] = sorted(set(principal.roles))
    payload["scopes"] = sorted(set(principal.scopes))
    return sha256(canonical_json(payload).encode()).hexdigest()


class VerificationLimits(Contract):
    max_candidate_chars: Annotated[int, Field(strict=True, ge=1, le=131072)] = 32768
    timeout_seconds: Annotated[float, Field(strict=True, gt=0, le=180)] = 5.0


class SummaryVerificationScope(Contract):
    task_id: Identifier
    provenance: BNPLProvenance
    query: BNPLSummaryArgs

    @model_validator(mode="after")
    def supported_scope(self) -> Self:
        if (
            self.query.snapshot_id != self.provenance.snapshot_id
            or self.query.group_by != "currency"
        ):
            raise ValueError("This verifier requires a pinned per-currency snapshot query")
        if self.provenance.model_versions != tuple(sorted(set(self.provenance.model_versions))):
            raise ValueError("Model pins must be canonical and unique")
        return self


class SummaryCandidate(Contract):
    """Only structured claims; no prose, judge vote or claimed verification status."""

    summary: BNPLSummaryResult = Field(repr=False)
    evidence_refs: Annotated[tuple[Evidence, ...], Field(max_length=16)] = ()

    @model_validator(mode="after")
    def unique_evidence(self) -> Self:
        # Existing MCP DTOs have version defaults. A verification claim must
        # explicitly carry every provenance field instead of inheriting them.
        if not set(BNPLProvenance.model_fields) <= self.summary.provenance.model_fields_set:
            raise ValueError("Claims must explicitly supply every provenance pin")
        if len({ref.id for ref in self.evidence_refs}) != len(self.evidence_refs):
            raise ValueError("Evidence IDs must be unique")
        return self


class SummaryVerificationReference(Contract):
    """Trusted independent oracle resolved without seeing the candidate."""

    scope: SummaryVerificationScope
    principal_hash: SHA256
    revision: NonNegativeInt
    oracle_version: Identifier
    expected: SummaryCandidate = Field(repr=False)

    @model_validator(mode="after")
    def bound_oracle(self) -> Self:
        summary, scope = self.expected.summary, self.scope
        if (
            summary.provenance != scope.provenance
            or (summary.start, summary.end, summary.group_by)
            != (scope.query.start, scope.query.end, scope.query.group_by)
            or not self.expected.evidence_refs
        ):
            raise ValueError("Oracle must bind the exact source/query and include evidence")
        return self


class VerificationCheck(Contract):
    name: VerificationCheckName
    outcome: CheckOutcome


def verification_status(checks: tuple[VerificationCheck, ...]) -> VerificationStatus:
    if any(check.outcome == "FAIL" for check in checks):
        return "FAILED"
    if any(check.outcome == "UNKNOWN" for check in checks):
        return "INCOMPLETE"
    return "PASSED"


class SummaryVerificationReport(Contract):
    verifier_version: Literal["bnpl-summary-verifier-v1"] = "bnpl-summary-verifier-v1"
    scope_hash: SHA256
    principal_hash: SHA256
    reference_hash: SHA256
    candidate_hash: SHA256
    revision: NonNegativeInt
    status: VerificationStatus
    checks: Annotated[tuple[VerificationCheck, ...], Field(min_length=9, max_length=9)]
    report_hash: SHA256

    @model_validator(mode="after")
    def consistent_report(self) -> Self:
        if tuple(check.name for check in self.checks) != SUMMARY_CHECKS:
            raise ValueError("Every mandatory check must occur once in canonical order")
        if self.status != verification_status(self.checks):
            raise ValueError("Failure or unknown checks cannot be promoted to passed")
        if self.checks[0].outcome != "PASS" and any(
            check.outcome != "UNKNOWN" for check in self.checks[1:]
        ):
            raise ValueError("Invalid schema cannot supply checked claims")
        if self.checks[4].outcome != "PASS" and any(
            check.outcome != "UNKNOWN" for check in self.checks[5:]
        ):
            raise ValueError("Incomplete source data cannot supply numeric checks")
        expected = sha256(
            canonical_json(self.model_dump(mode="json", exclude={"report_hash"})).encode()
        ).hexdigest()
        if self.report_hash != expected:
            raise ValueError("Report hash differs from its payload")
        return self


class SummaryReferenceSource(Protocol):
    async def resolve(
        self, scope: SummaryVerificationScope, principal: Principal
    ) -> SummaryVerificationReference: ...

    def check(self, reference: SummaryVerificationReference, principal: Principal) -> None:
        """Reauthorize current identity/source pins and reject changed revisions."""
        ...
