"""Bounded deterministic summary checks against an independent authorized oracle."""

import asyncio
from hashlib import sha256

from pydantic import ValidationError

from aegis.core.contracts import Principal, validate_contract
from aegis.core.errors import (
    AegisError,
    BudgetExceededError,
    ForbiddenError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.json import canonical_json, parse_json
from aegis.core.verification import (
    SUMMARY_CHECKS,
    CheckOutcome,
    SummaryCandidate,
    SummaryReferenceSource,
    SummaryVerificationReference,
    SummaryVerificationReport,
    SummaryVerificationScope,
    VerificationCheck,
    VerificationLimits,
    verification_digest,
    verification_principal_hash,
    verification_status,
)


def _cancelled() -> None:
    task = asyncio.current_task()
    if task is not None and task.cancelling():
        raise asyncio.CancelledError()


def _score(
    candidate: SummaryCandidate | None, reference: SummaryVerificationReference
) -> tuple[VerificationCheck, ...]:
    outcomes: list[CheckOutcome] = ["UNKNOWN"] * len(SUMMARY_CHECKS)
    outcomes[0] = "FAIL"
    if candidate is not None:
        actual, gold = candidate.summary, reference.expected.summary
        scope = reference.scope
        complete = actual.status == gold.status == "complete"
        a = {g.currency: g for g in actual.groups}
        b = {g.currency: g for g in gold.groups}

        def matched(condition: bool) -> CheckOutcome:
            return "PASS" if condition else "FAIL"

        outcomes = [
            "PASS",
            matched(
                (
                    actual.provenance.tenant_id,
                    actual.provenance.snapshot_id,
                    actual.start,
                    actual.end,
                    actual.group_by,
                )
                == (
                    scope.provenance.tenant_id,
                    scope.query.snapshot_id,
                    scope.query.start,
                    scope.query.end,
                    scope.query.group_by,
                )
            ),
            matched(actual.provenance == scope.provenance),
            matched(set(candidate.evidence_refs) == set(reference.expected.evidence_refs)),
            "PASS" if complete else "UNKNOWN",
            matched(
                actual.matched_rows == gold.matched_rows
                and {k: g.transaction_count for k, g in a.items()}
                == {k: g.transaction_count for k, g in b.items()}
            )
            if complete
            else "UNKNOWN",
            matched(a.keys() == b.keys()) if complete else "UNKNOWN",
            matched(
                {k: g.amount_minor for k, g in a.items()}
                == {k: g.amount_minor for k, g in b.items()}
            )
            if complete
            else "UNKNOWN",
            matched(
                {k: (g.flagged_count, g.flagged_amount_minor) for k, g in a.items()}
                == {k: (g.flagged_count, g.flagged_amount_minor) for k, g in b.items()}
            )
            if complete
            else "UNKNOWN",
        ]
    return tuple(
        VerificationCheck(name=name, outcome=outcome)
        for name, outcome in zip(SUMMARY_CHECKS, outcomes, strict=True)
    )


class DeterministicSummaryVerifier:
    def __init__(
        self, source: SummaryReferenceSource, limits: VerificationLimits | None = None
    ) -> None:
        self._source = source
        self._limits = validate_contract(
            VerificationLimits, limits if limits is not None else VerificationLimits()
        )

    def _fresh(self, reference: SummaryVerificationReference, principal: Principal) -> None:
        try:
            self._source.check(reference, principal)
        except AegisError:
            raise
        except Exception:
            raise ProviderUnavailableError() from None
        finally:
            _cancelled()

    async def verify(
        self, scope: SummaryVerificationScope, text: str, principal: Principal
    ) -> SummaryVerificationReport:
        scope = validate_contract(SummaryVerificationScope, scope)
        principal = validate_contract(Principal, principal)
        _cancelled()
        if (
            principal.tenant_id != scope.provenance.tenant_id
            or "verification:read" not in principal.scopes
        ):
            raise ForbiddenError()
        if not isinstance(text, str):
            raise InvalidInputError()
        if len(text) > self._limits.max_candidate_chars:
            raise BudgetExceededError()
        try:
            candidate_hash = sha256(text.encode()).hexdigest()
        except UnicodeError:
            raise InvalidInputError() from None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._limits.timeout_seconds
        try:
            async with asyncio.timeout(self._limits.timeout_seconds) as timer:
                try:
                    raw = await self._source.resolve(scope, principal)
                except AegisError:
                    raise
                except TimeoutError:
                    raise OperationTimeoutError() from None
                except Exception:
                    raise ProviderUnavailableError() from None
                finally:
                    _cancelled()
                if timer.expired() or loop.time() >= deadline:
                    raise OperationTimeoutError()
                try:
                    reference = SummaryVerificationReference.model_validate(raw)
                except ValidationError:
                    raise VerificationFailedError() from None
                if (
                    reference.scope != scope
                    or reference.principal_hash != verification_principal_hash(principal)
                ):
                    raise VerificationFailedError()
                self._fresh(reference, principal)
                try:
                    candidate = SummaryCandidate.model_validate(parse_json(text))
                except (ValueError, TypeError, RecursionError):
                    candidate = None
                checks = _score(candidate, reference)
                payload = {
                    "verifier_version": "bnpl-summary-verifier-v1",
                    "scope_hash": verification_digest(scope),
                    "principal_hash": verification_principal_hash(principal),
                    "reference_hash": verification_digest(reference),
                    "candidate_hash": candidate_hash,
                    "revision": reference.revision,
                    "status": verification_status(checks),
                    "checks": [check.model_dump() for check in checks],
                }
                payload["report_hash"] = sha256(canonical_json(payload).encode()).hexdigest()
                report = SummaryVerificationReport.model_validate(payload)
                self._fresh(reference, principal)
                if timer.expired() or loop.time() >= deadline:
                    raise OperationTimeoutError()
                _cancelled()
                return report
        except TimeoutError:
            raise OperationTimeoutError() from None
