"""EVAL-02: retained gateway reservations, current authority and fake repair only."""

import asyncio
from decimal import Decimal

import pytest
from pydantic import ValidationError

from aegis.core.contracts import Principal, Usage
from aegis.core.dispatch import DispatchBudget
from aegis.core.errors import (
    BudgetExceededError,
    ForbiddenError,
    OperationTimeoutError,
    ProviderUnavailableError,
)
from aegis.core.json import canonical_json, parse_json
from aegis.core.llm import ModelRequest, ModelResponse
from aegis.core.repair import SummaryRepairConfig, SummaryRepairRequest, SummaryRepairResult
from aegis.llm.fake import FakeCompletion
from apps.summary_repair_smoke import build_demo, measured_completion, run_smoke
from apps.verification_smoke import demo_reference


def candidate(*, amount: int = 60001) -> str:
    data = demo_reference().expected.model_dump(mode="json")
    data["summary"]["groups"][0]["amount_minor"] = amount
    return canonical_json(data)


def good() -> str:
    return demo_reference().expected.model_dump_json()


@pytest.mark.asyncio
async def test_repair_reverification_accounting_and_no_oracle_leak() -> None:
    c = build_demo([measured_completion(good())])
    result = await c.loop.run(c.reference.scope, candidate(), c.principal)
    assert result.state == "VERIFIED" and result.reason == "REPAIRED"
    assert [r.status for r in result.reports] == ["FAILED", "PASSED"]
    assert result.candidate == good() and len(result.attempts) == 1
    assert c.ledger.snapshot.charged.calls == 1 and c.ledger.snapshot.charged.tokens == 600
    assert c.ledger.snapshot.charged.cost_usd == Decimal("0.0002")
    assert c.ledger.snapshot.pending == 0
    (request,) = c.provider.requests
    assert [m.role for m in request.messages] == ["developer", "user"]
    payload = parse_json(request.messages[1].content)
    assert payload == {"candidate": candidate(), "checks": ["AMOUNTS"]}
    # Scope/reference objects and independent gold values are never serialized to prompts.
    assert c.reference.model_dump_json() not in request.messages[1].content
    assert "60000" not in request.messages[1].content
    assert "40000" in request.messages[1].content  # Already in candidate, not redacted/relabelled.
    assert SummaryRepairResult.model_validate_json(result.model_dump_json()) == result


@pytest.mark.parametrize(
    "text,reason,state",
    [
        ("good", "INITIAL_PASS", "VERIFIED"),
        ("missing", "MISSING_DATA", "INCOMPLETE"),
        ("evidence", "UNTRUSTED_EVIDENCE", "FAILED"),
        ("snapshot", "UNTRUSTED_EVIDENCE", "FAILED"),
        ("source", "UNTRUSTED_EVIDENCE", "FAILED"),
    ],
)
@pytest.mark.asyncio
async def test_terminal_inputs_make_no_repair_call(text: str, reason: str, state: str) -> None:
    c = build_demo([])
    data = c.reference.expected.model_dump(mode="json")
    if text == "missing":
        data["summary"].update(status="unavailable", missing_fields=["amount_minor"], groups=[])
    elif text == "evidence":
        data["evidence_refs"] = []
    elif text == "snapshot":
        data["summary"]["provenance"]["snapshot_id"] = "other"
    elif text == "source":
        data["summary"]["provenance"]["data_checksum"] = "0" * 64
    result = await c.loop.run(c.reference.scope, canonical_json(data), c.principal)
    assert (result.reason, result.state) == (reason, state)
    assert result.accounting is None and not c.provider.requests
    assert c.ledger.snapshot.charged.calls == 0
    assert result.candidate is None if state != "VERIFIED" else result.candidate is not None


@pytest.mark.parametrize("repairs", [0, 1, 2, 4])
@pytest.mark.asyncio
async def test_repair_limit_counts_actual_calls_and_never_publishes_failed_candidates(
    repairs: int,
) -> None:
    script = [measured_completion(candidate(amount=60002 + n)) for n in range(repairs)]
    c = build_demo(script, config=SummaryRepairConfig(max_repairs=repairs))
    result = await c.loop.run(c.reference.scope, candidate(), c.principal)
    assert result.state == "FAILED" and result.reason == "REPAIR_LIMIT"
    assert result.candidate is None and len(result.reports) == repairs + 1
    assert len(c.provider.requests) == repairs and c.ledger.snapshot.charged.calls == repairs


@pytest.mark.asyncio
async def test_repeated_output_stops_early_and_keeps_incurred_charge() -> None:
    c = build_demo([measured_completion(candidate()), measured_completion(good())])
    result = await c.loop.run(c.reference.scope, candidate(), c.principal)
    assert result.reason == "REPEATED_OUTPUT" and result.state == "FAILED"
    assert len(c.provider.requests) == 1 and c.ledger.snapshot.charged.calls == 1
    assert result.candidate is None


@pytest.mark.asyncio
async def test_malformed_then_wrong_then_correct_candidates_are_all_reverified() -> None:
    c = build_demo([measured_completion(candidate()), measured_completion(good())])
    result = await c.loop.run(c.reference.scope, "malformed-output", c.principal)
    assert result.state == "VERIFIED" and len(result.attempts) == 2
    assert [r.status for r in result.reports] == ["FAILED", "FAILED", "PASSED"]
    assert result.accounting is not None and result.accounting.charged.calls == 2


@pytest.mark.parametrize(
    "budget",
    [
        DispatchBudget(max_calls=0, max_tokens=16384, max_cost_usd=Decimal(".012")),
        DispatchBudget(max_calls=4, max_tokens=4095, max_cost_usd=Decimal(".012")),
        DispatchBudget(max_calls=4, max_tokens=16384, max_cost_usd=Decimal(".0029")),
    ],
)
@pytest.mark.asyncio
async def test_capacity_must_be_reserved_before_repair_provider(budget: DispatchBudget) -> None:
    c = build_demo([measured_completion(good())], budget=budget)
    with pytest.raises(BudgetExceededError):
        await c.loop.run(c.reference.scope, candidate(), c.principal)
    assert not c.provider.requests and c.ledger.snapshot.charged.calls == 0


@pytest.mark.asyncio
async def test_shared_task_budget_survives_repeated_loop_invocations() -> None:
    c = build_demo(
        [measured_completion(good())] * 2,
        budget=DispatchBudget(max_calls=1, max_tokens=4096, max_cost_usd=Decimal(".003")),
    )
    await c.loop.run(c.reference.scope, candidate(), c.principal)
    with pytest.raises(BudgetExceededError):
        await c.loop.run(c.reference.scope, candidate(), c.principal)
    assert len(c.provider.requests) == 1 and c.ledger.snapshot.charged.calls == 1


@pytest.mark.parametrize("error", [ProviderUnavailableError, ForbiddenError])
@pytest.mark.asyncio
async def test_provider_failure_is_not_retried_and_remains_charged(error: type[Exception]) -> None:
    failure = (
        ProviderUnavailableError(retryable=True)
        if error is ProviderUnavailableError
        else ForbiddenError()
    )
    c = build_demo([failure, measured_completion(good())])
    with pytest.raises(error):
        await c.loop.run(c.reference.scope, candidate(), c.principal)
    assert len(c.provider.requests) == 1 and c.ledger.snapshot.pending == 0
    assert c.ledger.snapshot.charged.tokens == 4096
    assert c.ledger.snapshot.charged.cost_usd == Decimal(".003")
    assert c.ledger.snapshot.usage.total_tokens is None


@pytest.mark.parametrize("measurement", ["unknown", "overrun"])
@pytest.mark.asyncio
async def test_unknown_or_overrun_usage_is_not_discarded(measurement: str) -> None:
    usage = (
        None
        if measurement == "unknown"
        else Usage(llm_calls=1, tool_calls=0, total_tokens=4097, cost_usd=Decimal(".004"))
    )
    c = build_demo([FakeCompletion(text=good(), usage=usage)])
    if measurement == "overrun":
        with pytest.raises(BudgetExceededError):
            await c.loop.run(c.reference.scope, candidate(), c.principal)
        assert c.ledger.snapshot.blocked is not None
        assert c.ledger.snapshot.charged.tokens == 4097
    else:
        result = await c.loop.run(c.reference.scope, candidate(), c.principal)
        assert result.state == "VERIFIED" and c.ledger.snapshot.charged.tokens == 4096
        assert c.ledger.snapshot.usage.total_tokens is None
    assert len(c.provider.requests) == 1 and c.ledger.snapshot.pending == 0


@pytest.mark.parametrize("at", [1, 2])
@pytest.mark.asyncio
async def test_revoke_at_pre_dispatch_checks_never_calls_provider(
    monkeypatch: pytest.MonkeyPatch, at: int
) -> None:
    c = build_demo([measured_completion(good())])
    original = c.adapter._policy.check_dispatch
    count = 0

    def check(*args: object) -> None:
        nonlocal count
        count += 1
        if count == at:
            c.source.revoke()
        original(*args)

    monkeypatch.setattr(c.adapter._policy, "check_dispatch", check)
    with pytest.raises(ForbiddenError):
        await c.loop.run(c.reference.scope, candidate(), c.principal)
    assert not c.provider.requests and c.ledger.snapshot.pending == 0
    assert c.ledger.snapshot.charged.calls == 0


@pytest.mark.asyncio
async def test_revoke_after_accepted_call_withholds_result_without_refund(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c = build_demo([measured_completion(good())])
    original = c.provider.generate

    async def revoke(request: ModelRequest) -> ModelResponse:
        result = await original(request)
        c.source.revoke()
        return result

    monkeypatch.setattr(c.provider, "generate", revoke)
    with pytest.raises(ForbiddenError):
        await c.loop.run(c.reference.scope, candidate(), c.principal)
    assert c.ledger.snapshot.charged.calls == 1 and c.ledger.snapshot.pending == 0
    assert c.ledger.snapshot.charged.tokens == 600


@pytest.mark.parametrize("cancel", [False, True])
@pytest.mark.asyncio
async def test_deadline_or_caller_cancel_settles_accepted_call(
    monkeypatch: pytest.MonkeyPatch, cancel: bool
) -> None:
    c = build_demo([measured_completion(good())], config=SummaryRepairConfig(timeout_seconds=0.1))
    entered = asyncio.Event()

    async def blocked(request: ModelRequest) -> ModelResponse:
        entered.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    monkeypatch.setattr(c.provider, "generate", blocked)
    task = asyncio.create_task(c.loop.run(c.reference.scope, candidate(), c.principal))
    await entered.wait()
    if cancel:
        task.cancel()
    with pytest.raises(asyncio.CancelledError if cancel else OperationTimeoutError):
        await task
    assert c.ledger.snapshot.charged.calls == 1 and c.ledger.snapshot.pending == 0
    assert c.ledger.snapshot.charged.tokens == 4096


@pytest.mark.parametrize("scope", ["verification:repair", "routing:dispatch", "routing:select"])
@pytest.mark.asyncio
async def test_explicit_repair_and_dispatch_permissions_are_required(scope: str) -> None:
    c = build_demo([measured_completion(good())])
    principal = Principal.model_validate(
        c.principal.model_dump() | {"scopes": tuple(s for s in c.principal.scopes if s != scope)}
    )
    with pytest.raises(ForbiddenError):
        await c.loop.run(c.reference.scope, candidate(), principal)
    assert not c.provider.requests


@pytest.mark.asyncio
async def test_direct_adapter_rechecks_report_and_rejects_stale_reference() -> None:
    c = build_demo([measured_completion(good())])
    report = await c.verifier.verify(c.reference.scope, candidate(), c.principal)
    request = SummaryRepairRequest(scope=c.reference.scope, candidate=candidate(), report=report)
    c.source.revoke()
    with pytest.raises(ForbiddenError):
        await c.adapter.repair(request, c.principal)
    assert not c.provider.requests


@pytest.mark.asyncio
async def test_result_rejects_promoted_unverified_text_and_undercharged_receipts() -> None:
    c = build_demo([measured_completion(good())])
    result = await c.loop.run(c.reference.scope, candidate(), c.principal)
    for field, value in (
        ("candidate", candidate()),
        ("state", "FAILED"),
        ("reports", result.reports[1:]),
        ("accounting", None),
    ):
        with pytest.raises(ValidationError):
            SummaryRepairResult.model_validate(result.model_dump() | {field: value})
    snapshot = result.accounting.model_dump()
    for field in ("tokens", "cost_usd", "calls"):
        changed = snapshot | {"charged": snapshot["charged"] | {field: 0}}
        with pytest.raises(ValidationError):
            SummaryRepairResult.model_validate(result.model_dump() | {"accounting": changed})


@pytest.mark.asyncio
async def test_smoke_accepts_only_fake_subset() -> None:
    result = await run_smoke()
    assert result["state"] == "VERIFIED" and result["checks"] == ["FAILED", "PASSED"]
    assert result["repair_calls"] == 1 and result["pending_reservations"] == 0
    assert result["real_repair_provider"] == result["full_G5"] == "PENDING"


@pytest.mark.parametrize("change", ["alias", "ledger", "limit", "snapshot"])
@pytest.mark.asyncio
async def test_two_repair_result_requires_distinct_receipts_and_same_retained_ledger(
    change: str,
) -> None:
    c = build_demo([measured_completion(candidate(amount=60002)), measured_completion(good())])
    result = await c.loop.run(c.reference.scope, candidate(), c.principal)
    payload = result.model_dump()
    if change in {"alias", "ledger"}:
        payload["attempts"][1]["reservation"][
            "reservation_id" if change == "alias" else "ledger_id"
        ] = (
            payload["attempts"][0]["reservation"]["reservation_id"]
            if change == "alias"
            else "0" * 32
        )
    elif change == "limit":
        payload["config"]["max_repairs"] = 1
    else:
        payload["reports"][0]["revision"] = 1
    with pytest.raises(ValidationError):
        SummaryRepairResult.model_validate(payload)


@pytest.mark.parametrize("at", [1, 2])
@pytest.mark.parametrize("error", [ForbiddenError, RuntimeError])
@pytest.mark.asyncio
async def test_source_cancel_throw_at_dispatch_does_not_call_provider(
    monkeypatch: pytest.MonkeyPatch, at: int, error: type[Exception]
) -> None:
    c = build_demo([measured_completion(good())])
    original, count = c.adapter._policy.check_dispatch, 0

    def dispatch_check(*args: object) -> None:
        nonlocal count
        count += 1
        if count == at:

            def check(*args: object) -> None:
                task = asyncio.current_task()
                assert task is not None
                task.cancel()
                raise error()

            monkeypatch.setattr(c.source, "check", check)
        original(*args)

    monkeypatch.setattr(c.adapter._policy, "check_dispatch", dispatch_check)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.create_task(c.loop.run(c.reference.scope, candidate(), c.principal))
    assert not c.provider.requests and c.ledger.snapshot.charged.calls == 0
    assert c.ledger.snapshot.pending == 0
