"""Bounded fake summary repair: attempts and reports, never a task success credential."""

from decimal import Context, localcontext
from hashlib import sha256
from typing import Annotated, Literal, Protocol, Self

from pydantic import Field, model_validator

from aegis.core.contracts import Contract, Principal
from aegis.core.dispatch import DispatchBudgetSnapshot, FakeDispatchResult, RoutedAttempt
from aegis.core.verification import (
    SummaryVerificationReport,
    SummaryVerificationScope,
    verification_digest,
    verification_principal_hash,
)

type RepairText = Annotated[str, Field(strict=True, max_length=131072)]


class SummaryRepairConfig(Contract):
    max_repairs: Annotated[int, Field(strict=True, ge=0, le=4)] = 2
    max_candidate_chars: Annotated[int, Field(strict=True, ge=1, le=131072)] = 32768
    timeout_seconds: Annotated[float, Field(strict=True, gt=0, le=180)] = 20.0


def summary_repairable(report: SummaryVerificationReport) -> bool:
    """Only failed schema/numeric claims may advance to another repair call."""
    return report.status == "FAILED" and (
        report.checks[0].outcome != "PASS"
        or all(check.outcome == "PASS" for check in report.checks[1:4])
    )


class SummaryRepairRequest(Contract):
    scope: SummaryVerificationScope
    candidate: RepairText = Field(repr=False)
    report: SummaryVerificationReport

    @model_validator(mode="after")
    def failed_candidate(self) -> Self:
        if (
            not summary_repairable(self.report)
            or self.report.scope_hash != verification_digest(self.scope)
            or self.report.candidate_hash != sha256(self.candidate.encode()).hexdigest()
        ):
            raise ValueError("Repair requires a failed report bound to this exact candidate/scope")
        return self


class SummaryRepairPort(Protocol):
    async def repair(
        self, request: SummaryRepairRequest, principal: Principal
    ) -> FakeDispatchResult:
        """One fake call through retained task budget and current source/dispatch policy."""
        ...


class SummaryVerifier(Protocol):
    async def verify(
        self, scope: SummaryVerificationScope, text: str, principal: Principal
    ) -> SummaryVerificationReport: ...


class SummaryRepairResult(Contract):
    execution: Literal["fake-only"] = "fake-only"
    config: SummaryRepairConfig
    scope: SummaryVerificationScope
    principal_hash: Annotated[str, Field(strict=True, pattern=r"^[0-9a-f]{64}$")]
    state: Literal["VERIFIED", "INCOMPLETE", "FAILED"]
    reason: Literal[
        "INITIAL_PASS",
        "REPAIRED",
        "MISSING_DATA",
        "REPAIR_LIMIT",
        "REPEATED_OUTPUT",
        "UNTRUSTED_EVIDENCE",
    ]
    reports: Annotated[tuple[SummaryVerificationReport, ...], Field(min_length=1, max_length=5)]
    attempts: Annotated[tuple[RoutedAttempt, ...], Field(max_length=4)] = ()
    accounting: DispatchBudgetSnapshot | None = None
    candidate: RepairText | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def bounded_history(self) -> Self:
        first, last = self.reports[0], self.reports[-1]
        if (
            len(self.reports) != len(self.attempts) + 1
            or len(self.attempts) > self.config.max_repairs
            or any(not summary_repairable(report) for report in self.reports[:-1])
            or len({report.candidate_hash for report in self.reports[:-1]}) != len(self.reports) - 1
            or any(
                (r.scope_hash, r.principal_hash, r.reference_hash, r.revision)
                != (
                    verification_digest(self.scope),
                    self.principal_hash,
                    first.reference_hash,
                    first.revision,
                )
                for r in self.reports
            )
        ):
            raise ValueError("Repair history must keep scope, identity and reference fixed")
        if self.state == "VERIFIED":
            if (
                last.status != "PASSED"
                or self.candidate is None
                or len(self.candidate) > self.config.max_candidate_chars
                or sha256(self.candidate.encode()).hexdigest() != last.candidate_hash
                or self.reason != ("REPAIRED" if self.attempts else "INITIAL_PASS")
            ):
                raise ValueError("Only a freshly passed candidate can be returned")
        elif self.candidate is not None:
            raise ValueError("Unverified candidate data cannot be published")
        elif self.state == "INCOMPLETE":
            if last.status != "INCOMPLETE" or self.reason != "MISSING_DATA":
                raise ValueError("Incomplete results require explicit unknown data")
        elif last.status != "FAILED" or self.reason not in {
            "REPAIR_LIMIT",
            "REPEATED_OUTPUT",
            "UNTRUSTED_EVIDENCE",
        }:
            raise ValueError("Failed results require a bounded stopping reason")
        if self.reason == "UNTRUSTED_EVIDENCE" and not (
            last.checks[0].outcome == "PASS" and any(c.outcome != "PASS" for c in last.checks[1:4])
        ):
            raise ValueError("Untrusted evidence requires failed binding checks")
        if self.reason == "REPAIR_LIMIT" and len(self.attempts) != self.config.max_repairs:
            raise ValueError("Repair limit must actually be exhausted")
        if self.reason == "REPEATED_OUTPUT" and last.candidate_hash not in {
            r.candidate_hash for r in self.reports[:-1]
        }:
            raise ValueError("Repeated output requires an earlier identical candidate")
        if not self.attempts:
            if self.accounting is not None:
                raise ValueError("No repair call means no dispatch accounting snapshot")
            return self
        snapshot = self.accounting
        if snapshot is None:
            raise ValueError("Repair calls require retained task accounting")
        with localcontext(Context(prec=50)):
            cost = sum(a.reservation.charged.cost_usd for a in self.attempts)
        if (
            len({a.reservation.reservation_id for a in self.attempts}) != len(self.attempts)
            or any(
                a.number != 1
                or a.error_code is not None
                or a.reservation.ledger_id != snapshot.ledger_id
                or a.reservation.scope_hash != snapshot.scope_hash
                or a.target.provider != "fake"
                or a.target.residency != "local"
                for a in self.attempts
            )
            or snapshot.blocked is not None
            or snapshot.charged.calls < len(self.attempts)
            or snapshot.charged.tokens < sum(a.reservation.charged.tokens for a in self.attempts)
            or snapshot.charged.cost_usd < cost
            or snapshot.charged.calls > snapshot.budget.max_calls
            or snapshot.charged.tokens > snapshot.budget.max_tokens
            or snapshot.charged.cost_usd > snapshot.budget.max_cost_usd
        ):
            raise ValueError("Distinct single-call receipts must fit the retained task ledger")
        return self


def check_repair_identity(request: SummaryRepairRequest, principal: Principal) -> bool:
    return (
        principal.tenant_id == request.scope.provenance.tenant_id
        and "verification:repair" in principal.scopes
        and request.report.principal_hash == verification_principal_hash(principal)
    )
