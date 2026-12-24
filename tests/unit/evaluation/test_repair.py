"""Repair orchestration failures: fresh checks, bounded ports and no unsafe release."""

import asyncio
from hashlib import sha256
from time import sleep

import pytest

from aegis.core.contracts import Principal
from aegis.core.dispatch import FakeDispatchResult
from aegis.core.errors import (
    BudgetExceededError,
    ForbiddenError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.json import canonical_json
from aegis.core.llm import ModelMessage
from aegis.core.repair import SummaryRepairConfig, SummaryRepairRequest
from aegis.core.verification import SummaryVerificationReport, SummaryVerificationScope
from apps.summary_repair_smoke import build_demo, measured_completion
from apps.verification_smoke import demo_reference


def good() -> str:
    return demo_reference().expected.model_dump_json()


def changed_report(
    report: SummaryVerificationReport, **fields: object
) -> SummaryVerificationReport:
    payload = report.model_dump(mode="json", exclude={"report_hash"}) | fields
    payload["report_hash"] = sha256(canonical_json(payload).encode()).hexdigest()
    return SummaryVerificationReport.model_validate(payload)


@pytest.mark.parametrize(
    "text,error",
    [
        (None, InvalidInputError),
        ("\ud800", InvalidInputError),
        ("x" * 32769, BudgetExceededError),
    ],
)
@pytest.mark.asyncio
async def test_bad_initial_input_does_not_resolve_or_dispatch(
    monkeypatch: pytest.MonkeyPatch, text: str, error: type[Exception]
) -> None:
    c = build_demo([])

    async def unexpected(*args: object) -> SummaryVerificationReport:
        pytest.fail("invalid input must not reach verifier")

    monkeypatch.setattr(c.verifier, "verify", unexpected)
    with pytest.raises(error):
        await c.loop.run(c.reference.scope, text, c.principal)
    assert not c.provider.requests


@pytest.mark.parametrize("field", ["scope_hash", "principal_hash", "candidate_hash", "report_hash"])
@pytest.mark.asyncio
async def test_foreign_or_malformed_verifier_report_cannot_trigger_repair(
    monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    c = build_demo([])
    original = c.verifier.verify

    async def verify(*args: object) -> SummaryVerificationReport:
        result = await original(*args)
        if field == "report_hash":
            return result.model_copy(update={field: "0" * 64})
        return changed_report(result, **{field: "0" * 64})

    monkeypatch.setattr(c.verifier, "verify", verify)
    with pytest.raises(VerificationFailedError):
        await c.loop.run(c.reference.scope, "invalid-output", c.principal)
    assert not c.provider.requests


@pytest.mark.parametrize("field", ["reference_hash", "revision"])
@pytest.mark.parametrize("at", [2, 4, 5])
@pytest.mark.asyncio
async def test_reference_drift_before_repair_after_repair_or_final_release_is_rejected(
    monkeypatch: pytest.MonkeyPatch, field: str, at: int
) -> None:
    c = build_demo([measured_completion(good())])
    original, count = c.verifier.verify, 0

    async def verify(*args: object) -> SummaryVerificationReport:
        nonlocal count
        count += 1
        report = await original(*args)
        if count >= at:
            return changed_report(report, **{field: "0" * 64 if field == "reference_hash" else 1})
        return report

    monkeypatch.setattr(c.verifier, "verify", verify)
    with pytest.raises(VerificationFailedError):
        await c.loop.run(c.reference.scope, "invalid-output", c.principal)
    assert len(c.provider.requests) == (0 if at == 2 else 1)
    assert c.ledger.snapshot.pending == 0


@pytest.mark.parametrize("at", [1, 2, 4, 5])
@pytest.mark.parametrize("error", [ForbiddenError, RuntimeError])
@pytest.mark.asyncio
async def test_failing_checks_cannot_mask_requested_cancellation(
    monkeypatch: pytest.MonkeyPatch, at: int, error: type[Exception]
) -> None:
    c = build_demo([measured_completion(good())])
    original, count = c.verifier.verify, 0

    async def verify(*args: object) -> SummaryVerificationReport:
        nonlocal count
        count += 1
        if count == at:
            task = asyncio.current_task()
            assert task is not None
            task.cancel()
            raise error()
        return await original(*args)

    monkeypatch.setattr(c.verifier, "verify", verify)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.create_task(c.loop.run(c.reference.scope, "invalid-output", c.principal))
    assert len(c.provider.requests) == (0 if at <= 2 else 1)
    assert c.ledger.snapshot.pending == 0


@pytest.mark.asyncio
async def test_repair_port_cancellation_throw_does_not_mask_cancel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c = build_demo([])

    async def repair(*args: object) -> FakeDispatchResult:
        task = asyncio.current_task()
        assert task is not None
        task.cancel()
        raise RuntimeError("private-canary")

    monkeypatch.setattr(c.adapter, "repair", repair)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.create_task(c.loop.run(c.reference.scope, "invalid-output", c.principal))


@pytest.mark.parametrize("suppressed", [False, True])
@pytest.mark.asyncio
async def test_shared_deadline_bounds_verifier_and_cancel_suppressing_port(
    monkeypatch: pytest.MonkeyPatch, suppressed: bool
) -> None:
    c = build_demo([], config=SummaryRepairConfig(timeout_seconds=0.02))
    original = c.verifier.verify

    async def slow(
        scope: SummaryVerificationScope, text: str, principal: Principal
    ) -> SummaryVerificationReport:
        if suppressed:
            try:
                await asyncio.sleep(1)
            except asyncio.CancelledError:
                pass
        else:
            sleep(0.04)
        return await original(scope, text, principal)

    monkeypatch.setattr(c.verifier, "verify", slow)
    with pytest.raises(OperationTimeoutError):
        await c.loop.run(c.reference.scope, "invalid-output", c.principal)
    assert not c.provider.requests


@pytest.mark.asyncio
async def test_late_repair_reply_is_not_published_and_usage_stays_charged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c = build_demo([measured_completion(good())], config=SummaryRepairConfig(timeout_seconds=0.1))
    original = c.adapter.repair

    async def late(request: SummaryRepairRequest, principal: Principal) -> FakeDispatchResult:
        result = await original(request, principal)
        sleep(0.15)
        return result

    monkeypatch.setattr(c.adapter, "repair", late)
    with pytest.raises(OperationTimeoutError):
        await c.loop.run(c.reference.scope, "invalid-output", c.principal)
    assert c.ledger.snapshot.charged.calls == 1 and c.ledger.snapshot.pending == 0


@pytest.mark.parametrize("shape", ["multi_message", "multi_attempt", "malformed"])
@pytest.mark.asyncio
async def test_bad_fake_port_envelopes_cannot_be_promoted(
    monkeypatch: pytest.MonkeyPatch, shape: str
) -> None:
    c = build_demo([measured_completion(good())])
    original = c.adapter.repair

    async def repair(*args: object) -> FakeDispatchResult:
        result = await original(*args)
        if shape == "malformed":
            return result.model_copy(update={"execution": "real"})
        if shape == "multi_message":
            return result.model_copy(
                update={
                    "response": result.response.model_copy(
                        update={
                            "messages": (
                                *result.response.messages,
                                ModelMessage(role="assistant", content="extra"),
                            ),
                        }
                    )
                }
            )
        return result.model_copy(update={"attempts": result.attempts * 2})

    monkeypatch.setattr(c.adapter, "repair", repair)
    with pytest.raises(VerificationFailedError):
        await c.loop.run(c.reference.scope, "invalid-output", c.principal)
    assert c.ledger.snapshot.charged.calls == 1


@pytest.mark.asyncio
async def test_source_revoked_at_final_success_check_withholds_repaired_candidate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c = build_demo([measured_completion(good())])
    original, count = c.verifier.verify, 0

    async def verify(*args: object) -> SummaryVerificationReport:
        nonlocal count
        count += 1
        if count == 5:
            c.source.revoke()
        return await original(*args)

    monkeypatch.setattr(c.verifier, "verify", verify)
    with pytest.raises(ForbiddenError):
        await c.loop.run(c.reference.scope, "invalid-output", c.principal)
    assert len(c.provider.requests) == 1 and c.ledger.snapshot.charged.tokens == 600


@pytest.mark.asyncio
async def test_oversized_repaired_candidate_is_accounted_but_never_published() -> None:
    c = build_demo(
        [measured_completion(good())], config=SummaryRepairConfig(max_candidate_chars=20)
    )
    with pytest.raises(BudgetExceededError):
        await c.loop.run(c.reference.scope, "invalid-output", c.principal)
    assert len(c.provider.requests) == 1 and c.ledger.snapshot.charged.tokens == 600


@pytest.mark.asyncio
async def test_unknown_port_failure_is_safe_without_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    c = build_demo([])

    async def unavailable(*args: object) -> FakeDispatchResult:
        raise RuntimeError("private-canary")

    monkeypatch.setattr(c.adapter, "repair", unavailable)
    with pytest.raises(ProviderUnavailableError) as exc:
        await c.loop.run(c.reference.scope, "invalid-output", c.principal)
    assert "canary" not in str(exc.value)
