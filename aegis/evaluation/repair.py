"""Verify -> bounded fake repair -> reverify, with one shared invocation deadline."""

import asyncio
from decimal import Context, localcontext
from hashlib import sha256

from pydantic import ValidationError

from aegis.core.contracts import Principal, validate_contract
from aegis.core.dispatch import FakeDispatchResult
from aegis.core.errors import (
    AegisError,
    BudgetExceededError,
    ForbiddenError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.repair import (
    SummaryRepairConfig,
    SummaryRepairPort,
    SummaryRepairRequest,
    SummaryRepairResult,
    SummaryVerifier,
    summary_repairable,
)
from aegis.core.verification import (
    SummaryVerificationReport,
    SummaryVerificationScope,
    verification_digest,
    verification_principal_hash,
)


def _cancelled() -> None:
    task = asyncio.current_task()
    if task is not None and task.cancelling():
        raise asyncio.CancelledError()


class BoundedSummaryRepair:
    def __init__(
        self,
        verifier: SummaryVerifier,
        repair: SummaryRepairPort,
        config: SummaryRepairConfig | None = None,
    ) -> None:
        self._verifier, self._repair = verifier, repair
        self._config = validate_contract(
            SummaryRepairConfig, config if config is not None else SummaryRepairConfig()
        )

    def _text(self, text: str) -> str:
        if not isinstance(text, str):
            raise InvalidInputError()
        if len(text) > self._config.max_candidate_chars:
            raise BudgetExceededError()
        try:
            return sha256(text.encode()).hexdigest()
        except UnicodeError:
            raise InvalidInputError() from None

    @staticmethod
    def _admit_result(raw: object, prior: list[FakeDispatchResult]) -> FakeDispatchResult:
        try:
            result = FakeDispatchResult.model_validate(raw)
        except ValidationError:
            raise VerificationFailedError() from None
        if (
            len(result.attempts) != 1
            or len(result.response.messages) != 1
            or result.response.structured_action is not None
            or result.attempts[0].target.provider != "fake"
            or result.attempts[0].target.residency != "local"
        ):
            raise VerificationFailedError()
        current = result.accounting
        if prior:
            first, previous = prior[0].accounting, prior[-1].accounting
            if (current.ledger_id, current.scope_hash, current.budget) != (
                first.ledger_id,
                first.scope_hash,
                first.budget,
            ) or current.revision <= previous.revision:
                raise VerificationFailedError()
        receipts = tuple(r.attempts[0].reservation for r in (*prior, result))
        with localcontext(Context(prec=50)):
            cost = sum(r.charged.cost_usd for r in receipts)
        if (
            len({r.reservation_id for r in receipts}) != len(receipts)
            or current.charged.calls < len(receipts)
            or current.charged.tokens < sum(r.charged.tokens for r in receipts)
            or current.charged.cost_usd < cost
        ):
            raise VerificationFailedError()
        return result

    async def run(
        self, scope: SummaryVerificationScope, text: str, principal: Principal
    ) -> SummaryRepairResult:
        scope = validate_contract(SummaryVerificationScope, scope)
        principal = validate_contract(Principal, principal)
        self._text(text)
        _cancelled()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._config.timeout_seconds
        reports: list[SummaryVerificationReport] = []
        results: list[FakeDispatchResult] = []

        def remaining() -> None:
            _cancelled()
            if loop.time() >= deadline:
                raise OperationTimeoutError()

        async def verify(candidate: str) -> SummaryVerificationReport:
            remaining()
            try:
                raw = await self._verifier.verify(scope, candidate, principal)
            finally:
                _cancelled()
            remaining()
            try:
                report = SummaryVerificationReport.model_validate(raw)
            except ValidationError:
                raise VerificationFailedError() from None
            if (
                report.scope_hash != verification_digest(scope)
                or report.principal_hash != verification_principal_hash(principal)
                or report.candidate_hash != self._text(candidate)
                or reports
                and (report.reference_hash, report.revision)
                != (reports[0].reference_hash, reports[0].revision)
            ):
                raise VerificationFailedError()
            return report

        try:
            async with asyncio.timeout(self._config.timeout_seconds):
                while True:
                    report = await verify(text)
                    reports.append(report)
                    if report.status == "PASSED":
                        state, reason = "VERIFIED", "REPAIRED" if results else "INITIAL_PASS"
                        break
                    if report.status == "INCOMPLETE":
                        state, reason = "INCOMPLETE", "MISSING_DATA"
                        break
                    if not summary_repairable(report):
                        state, reason = "FAILED", "UNTRUSTED_EVIDENCE"
                        break
                    if report.candidate_hash in {r.candidate_hash for r in reports[:-1]}:
                        state, reason = "FAILED", "REPEATED_OUTPUT"
                        break
                    if len(results) >= self._config.max_repairs:
                        state, reason = "FAILED", "REPAIR_LIMIT"
                        break
                    if "verification:repair" not in principal.scopes:
                        raise ForbiddenError()
                    request = SummaryRepairRequest(scope=scope, candidate=text, report=report)
                    # Recheck the exact failed candidate immediately before exposing
                    # it to the port. Apps checks source authority again at dispatch.
                    if await verify(text) != report:
                        raise VerificationFailedError()
                    remaining()
                    try:
                        raw_result = await self._repair.repair(request, principal)
                    finally:
                        _cancelled()
                    remaining()
                    result = self._admit_result(raw_result, results)
                    results.append(result)
                    text = result.response.messages[0].content
                    self._text(text)
                # Saved check results are never sufficient for release. This also
                # reauthorizes the no-repair and incomplete/failed terminal paths.
                if await verify(text) != report:
                    raise VerificationFailedError()
                remaining()
                result_value = SummaryRepairResult.model_validate(
                    {
                        "config": self._config,
                        "scope": scope,
                        "principal_hash": verification_principal_hash(principal),
                        "state": state,
                        "reason": reason,
                        "reports": reports,
                        "attempts": tuple(r.attempts[0] for r in results),
                        "accounting": results[-1].accounting if results else None,
                        "candidate": text if state == "VERIFIED" else None,
                    }
                )
                remaining()
                return result_value
        except TimeoutError:
            raise OperationTimeoutError() from None
        except AegisError:
            _cancelled()
            raise
        except (ValidationError, ValueError, TypeError, UnicodeError):
            _cancelled()
            raise VerificationFailedError() from None
        except Exception:
            _cancelled()
            raise ProviderUnavailableError() from None
