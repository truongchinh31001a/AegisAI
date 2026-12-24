"""P6-04 failure review: release boundaries, repair history and retained usage."""

import asyncio
from decimal import Decimal
from hashlib import sha256

import pytest
from pydantic import ValidationError

from aegis.core.contracts import Principal, Usage
from aegis.core.dispatch import DispatchCharge, FakeDispatchResult
from aegis.core.errors import OperationTimeoutError, VerificationFailedError
from aegis.core.json import canonical_json
from aegis.core.repair import SummaryRepairConfig, SummaryRepairRequest, SummaryRepairResult
from aegis.core.summary_evaluation import (
    SummaryEvalInput,
    SummaryEvalObservation,
    SummaryEvalReport,
)
from aegis.core.verification import SummaryVerificationReport
from aegis.evaluation import summary_runner
from aegis.evaluation.summary_runner import SummaryEvaluationRunner
from apps.summary_eval import FixtureSummarySystem, load_inputs, provenance
from apps.summary_repair_smoke import build_demo, measured_completion
from apps.verification_smoke import demo_reference


def good() -> str:
    return demo_reference().expected.model_dump_json()


def wrong(amount: int = 60001) -> str:
    data = demo_reference().expected.model_dump(mode="json")
    data["summary"]["groups"][0]["amount_minor"] = amount
    return canonical_json(data)


def changed_report(
    report: SummaryVerificationReport, **changes: object
) -> SummaryVerificationReport:
    data = report.model_dump(mode="json", exclude={"report_hash"}) | changes
    data["report_hash"] = sha256(canonical_json(data).encode()).hexdigest()
    return SummaryVerificationReport.model_validate(data)


@pytest.mark.parametrize("repaired", [False, True])
@pytest.mark.asyncio
async def test_repair_final_result_decode_cannot_publish_past_shared_deadline(
    monkeypatch: pytest.MonkeyPatch,
    repaired: bool,
) -> None:
    c = build_demo([measured_completion(good())], config=SummaryRepairConfig(timeout_seconds=1.0))
    loop = asyncio.get_running_loop()
    original_time, original_decode = loop.time, SummaryRepairResult.model_validate
    offset = [0.0]

    def decode(cls: type[SummaryRepairResult], value: object) -> SummaryRepairResult:
        result = original_decode(value)
        offset[0] += 2.0  # Deterministic final-validation work, without sleeping.
        return result

    with monkeypatch.context() as patch:
        patch.setattr(loop, "time", lambda: original_time() + offset[0])
        patch.setattr(SummaryRepairResult, "model_validate", classmethod(decode))
        with pytest.raises(OperationTimeoutError):
            await c.loop.run(c.reference.scope, wrong() if repaired else good(), c.principal)
    assert c.ledger.snapshot.charged.calls == int(repaired)
    assert c.ledger.snapshot.pending == 0


@pytest.mark.asyncio
async def test_evaluation_final_external_reader_cannot_publish_after_run_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dataset, config = load_inputs()
    config = config.model_copy(
        update={"limits": config.limits.model_copy(update={"run_timeout_seconds": 1.0})}
    )
    loop = asyncio.get_running_loop()
    original_time, original_reader = loop.time, summary_runner.validate_summary_report
    offset = [0.0]

    def reader(*args: object) -> SummaryEvalReport:
        result = original_reader(*args)
        offset[0] += 2.0
        return result

    with monkeypatch.context() as patch:
        patch.setattr(loop, "time", lambda: original_time() + offset[0])
        patch.setattr(summary_runner, "validate_summary_report", reader)
        with pytest.raises(OperationTimeoutError):
            await SummaryEvaluationRunner().run(
                dataset, config, FixtureSummarySystem(dataset), provenance()
            )


@pytest.mark.parametrize("path", ["initial_pass", "repaired", "evaluation"])
@pytest.mark.asyncio
async def test_final_decode_requested_cancel_is_checked_before_caller_can_publish(
    monkeypatch: pytest.MonkeyPatch,
    path: str,
) -> None:
    released: list[object] = []

    def cancel() -> None:
        task = asyncio.current_task()
        assert task is not None
        task.cancel()

    if path == "evaluation":
        dataset, config = load_inputs()
        original = summary_runner.validate_summary_report

        def reader(*args: object) -> SummaryEvalReport:
            result = original(*args)
            cancel()
            return result

        monkeypatch.setattr(summary_runner, "validate_summary_report", reader)

        async def work() -> None:
            released.append(
                await SummaryEvaluationRunner().run(
                    dataset, config, FixtureSummarySystem(dataset), provenance()
                )
            )
    else:
        c = build_demo([measured_completion(good())])
        original_decode = SummaryRepairResult.model_validate

        def decode(cls: type[SummaryRepairResult], value: object) -> SummaryRepairResult:
            result = original_decode(value)
            cancel()
            return result

        monkeypatch.setattr(SummaryRepairResult, "model_validate", classmethod(decode))

        async def work() -> None:
            released.append(
                await c.loop.run(
                    c.reference.scope, wrong() if path == "repaired" else good(), c.principal
                )
            )

    with pytest.raises(asyncio.CancelledError):
        await asyncio.create_task(work())
    assert released == []


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("failed_check", ["SCOPE", "PROVENANCE", "EVIDENCE"])
@pytest.mark.asyncio
async def test_saved_repair_result_cannot_continue_after_untrusted_evidence(
    index: int,
    failed_check: str,
) -> None:
    c = build_demo([measured_completion(wrong()), measured_completion(good())])
    result = await c.loop.run(c.reference.scope, "invalid-output", c.principal)
    reports = list(result.reports)
    checks = [
        {"name": check.name, "outcome": "FAIL" if check.name == failed_check else "PASS"}
        for check in reports[index].checks
    ]
    reports[index] = changed_report(reports[index], status="FAILED", checks=checks)
    with pytest.raises(ValidationError):
        SummaryRepairResult.model_validate(result.model_dump() | {"reports": reports})


@pytest.mark.asyncio
async def test_saved_history_cannot_repair_past_a_repeated_failed_candidate() -> None:
    c = build_demo([measured_completion(wrong()), measured_completion(good())])
    result = await c.loop.run(c.reference.scope, "invalid-output", c.principal)
    reports = list(result.reports)
    reports[1] = changed_report(reports[1], candidate_hash=reports[0].candidate_hash)
    with pytest.raises(ValidationError):
        SummaryRepairResult.model_validate(result.model_dump() | {"reports": reports})


@pytest.mark.parametrize(
    "mutation",
    [
        "receipt_alias",
        "scope",
        "budget",
        "revision",
        "provider",
        "residency",
        "calls",
        "tokens",
        "cost_usd",
    ],
)
@pytest.mark.asyncio
async def test_inconsistent_second_receipt_stops_before_another_fake_call(
    monkeypatch: pytest.MonkeyPatch,
    mutation: str,
) -> None:
    c = build_demo(
        [
            measured_completion(wrong(60002)),
            measured_completion(wrong(60003)),
            measured_completion(good()),
        ],
        config=SummaryRepairConfig(max_repairs=3),
    )
    original = c.adapter.repair
    results: list[FakeDispatchResult] = []

    async def repair(request: SummaryRepairRequest, principal: Principal) -> FakeDispatchResult:
        result = await original(request, principal)
        if len(results) == 1:
            payload = result.model_dump()
            receipt = payload["attempts"][0]["reservation"]
            if mutation == "receipt_alias":
                receipt["reservation_id"] = results[0].attempts[0].reservation.reservation_id
            elif mutation == "scope":
                receipt["scope_hash"] = payload["accounting"]["scope_hash"] = "0" * 64
            elif mutation == "budget":
                payload["accounting"]["budget"]["max_calls"] = 63
            elif mutation == "revision":
                payload["accounting"]["revision"] = results[0].accounting.revision
            elif mutation in {"provider", "residency"}:
                payload["attempts"][0]["target"][mutation] = (
                    "ollama" if mutation == "provider" else "cloud"
                )
            else:
                payload["accounting"]["charged"][mutation] = receipt["charged"][mutation]
            result = FakeDispatchResult.model_validate(payload)
        results.append(result)
        return result

    monkeypatch.setattr(c.adapter, "repair", repair)
    with pytest.raises(VerificationFailedError):
        await c.loop.run(c.reference.scope, wrong(), c.principal)
    assert len(c.provider.requests) == 2
    assert c.ledger.snapshot.charged.calls == 2 and c.ledger.snapshot.pending == 0


@pytest.mark.parametrize("kind", ["dict", "model"])
@pytest.mark.parametrize("measurement", ["known", "partial"])
@pytest.mark.asyncio
async def test_malformed_evaluation_output_retains_independently_valid_usage(
    kind: str,
    measurement: str,
) -> None:
    dataset, config = load_inputs()
    measured = Usage(
        llm_calls=1,
        tool_calls=0,
        input_tokens=2,
        output_tokens=3 if measurement == "known" else None,
        total_tokens=5 if measurement == "known" else None,
        cost_usd=Decimal("0.0001"),
    )

    class Malformed:
        async def evaluate(self, request: SummaryEvalInput) -> SummaryEvalObservation:
            if kind == "dict":
                return {"report": "broken", "usage": measured.model_dump()}
            return SummaryEvalObservation.model_construct(
                report=None, error_code=None, usage=measured
            )

    report = await SummaryEvaluationRunner().run(dataset, config, Malformed(), provenance())
    assert not report.passed and report.metrics.failed == 16
    assert all(
        row.invalid_observation and row.observation.usage == measured for row in report.results
    )
    assert report.metrics.usage.llm_calls == 16
    assert report.metrics.usage.cost_usd == Decimal("0.0016")


@pytest.mark.parametrize("measurement", ["zero", "cost_unknown", "unknown", "invalid"])
@pytest.mark.asyncio
async def test_malformed_output_usage_controls_do_not_invent_or_discard_measurements(
    measurement: str,
) -> None:
    dataset, config = load_inputs()
    zero = Usage(
        llm_calls=0,
        tool_calls=0,
        input_tokens=0,
        output_tokens=0,
        total_tokens=0,
        cost_usd=Decimal(0),
    )
    partial = Usage(
        llm_calls=1, tool_calls=0, input_tokens=2, output_tokens=3, total_tokens=5, cost_usd=None
    )
    payload = {
        "zero": zero.model_dump(),
        "cost_unknown": partial.model_dump(),
        "unknown": {},
        "invalid": {"cost_usd": "NaN"},
    }[measurement]

    class Malformed:
        async def evaluate(self, request: SummaryEvalInput) -> SummaryEvalObservation:
            return {"report": "broken", "usage": payload}

    report = await SummaryEvaluationRunner().run(dataset, config, Malformed(), provenance())
    assert report.metrics.failed == 16 and not report.passed
    if measurement == "zero":
        assert report.metrics.usage == zero and report.metrics.unknown_usage_cases == 0
    elif measurement == "cost_unknown":
        assert report.metrics.usage.llm_calls == 16 and report.metrics.usage.total_tokens == 80
        assert report.metrics.usage.cost_usd is None
    else:
        assert report.metrics.usage == Usage() and report.metrics.unknown_usage_cases == 16


@pytest.mark.asyncio
async def test_shared_task_refund_of_other_work_does_not_look_like_budget_identity_drift(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c = build_demo([measured_completion(wrong(60002)), measured_completion(good())])
    other = c.ledger.dispatched(
        c.ledger.reserve(
            "background",
            "0" * 64,
            DispatchCharge(calls=1, tokens=4096, cost_usd=Decimal(".003")),
            expected_revision=c.ledger.snapshot.revision,
        )
    )
    original = c.adapter.repair
    snapshots = []

    async def repair(request: SummaryRepairRequest, principal: Principal) -> FakeDispatchResult:
        result = await original(request, principal)
        snapshots.append(result.accounting)
        if len(snapshots) == 1:
            c.ledger.settle(
                other,
                Usage(
                    llm_calls=1,
                    tool_calls=0,
                    input_tokens=0,
                    output_tokens=0,
                    total_tokens=0,
                    cost_usd=Decimal(0),
                ),
            )
        return result

    monkeypatch.setattr(c.adapter, "repair", repair)
    result = await c.loop.run(c.reference.scope, wrong(), c.principal)
    assert result.state == "VERIFIED" and len(result.attempts) == 2
    assert snapshots[1].charged.tokens < snapshots[0].charged.tokens
    assert snapshots[1].charged.cost_usd < snapshots[0].charged.cost_usd
    assert result.accounting is not None and result.accounting.charged.calls == 3
    assert c.ledger.snapshot.pending == 0


@pytest.mark.parametrize("path", ["initial_pass", "repaired", "evaluation"])
@pytest.mark.asyncio
async def test_final_decode_error_cannot_mask_pending_cancel(
    monkeypatch: pytest.MonkeyPatch,
    path: str,
) -> None:
    def cancel_error() -> None:
        task = asyncio.current_task()
        assert task is not None
        task.cancel()
        raise RuntimeError("private-final-reader")

    if path == "evaluation":
        dataset, config = load_inputs()

        def reader(*args: object) -> SummaryEvalReport:
            cancel_error()
            raise AssertionError("unreachable")

        monkeypatch.setattr(summary_runner, "validate_summary_report", reader)
        operation = SummaryEvaluationRunner().run(
            dataset, config, FixtureSummarySystem(dataset), provenance()
        )
    else:
        c = build_demo([measured_completion(good())])

        def decode(cls: type[SummaryRepairResult], value: object) -> SummaryRepairResult:
            cancel_error()
            raise AssertionError("unreachable")

        monkeypatch.setattr(SummaryRepairResult, "model_validate", classmethod(decode))
        operation = c.loop.run(
            c.reference.scope, wrong() if path == "repaired" else good(), c.principal
        )
    with pytest.raises(asyncio.CancelledError):
        await asyncio.create_task(operation)
