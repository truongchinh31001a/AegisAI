"""EVAL-01 subset: exact structured claims, missing data and safe local failures."""

import asyncio
from dataclasses import dataclass

import pytest

from aegis.core.contracts import Principal
from aegis.core.errors import (
    BudgetExceededError,
    ForbiddenError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.json import canonical_json
from aegis.core.verification import (
    SummaryVerificationReference,
    SummaryVerificationReport,
    VerificationLimits,
)
from aegis.evaluation.verification import DeterministicSummaryVerifier
from apps.adapters.verification import InMemorySummaryReferenceSource
from apps.verification_smoke import demo_principal, demo_reference


@dataclass
class Case:
    reference: SummaryVerificationReference
    principal: Principal
    source: InMemorySummaryReferenceSource
    verifier: DeterministicSummaryVerifier


def case() -> Case:
    reference, principal = demo_reference(), demo_principal()
    source = InMemorySummaryReferenceSource(reference, principal)
    return Case(reference, principal, source, DeterministicSummaryVerifier(source))


def outcomes(report: SummaryVerificationReport) -> dict[str, str]:
    return {c.name: c.outcome for c in report.checks}


@pytest.mark.asyncio
async def test_exact_oracle_and_zero_complete_summary_are_passes() -> None:
    c = case()
    text = c.reference.expected.model_dump_json()
    first = await c.verifier.verify(c.reference.scope, text, c.principal)
    assert first.status == "PASSED" and set(outcomes(first).values()) == {"PASS"}
    assert await c.verifier.verify(c.reference.scope, text, c.principal) == first
    assert SummaryVerificationReport.model_validate_json(first.model_dump_json()) == first
    empty = c.reference.expected.summary.model_copy(update={"matched_rows": 0, "groups": ()})
    expected = c.reference.expected.model_copy(update={"summary": empty})
    reference = c.reference.model_copy(update={"expected": expected})
    source = InMemorySummaryReferenceSource(reference, c.principal)
    report = await DeterministicSummaryVerifier(source).verify(
        reference.scope, expected.model_dump_json(), c.principal
    )
    assert report.status == "PASSED"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not JSON",
        "[]",
        "```json\n{}\n```",
        '{"summary":null}',
        '{"a":1,"a":2}',
        '{"a":NaN}',
        '{"a":1e9999}',
        "[" * 1200,
    ],
)
@pytest.mark.asyncio
async def test_malformed_output_is_counted_failure_not_repaired(text: str) -> None:
    c = case()
    result = await c.verifier.verify(c.reference.scope, text, c.principal)
    assert result.status == "FAILED"
    assert outcomes(result) == {
        name: "FAIL" if name == "SCHEMA" else "UNKNOWN" for name in outcomes(result)
    }


@pytest.mark.parametrize(
    "field,value",
    [
        ("transaction_count", True),
        ("amount_minor", "60000"),
        ("amount_minor", 60000.0),
        ("amount_minor", None),
        ("amount_minor", -1),
        ("flagged_count", 4),
        ("currency", "GBP"),
    ],
)
@pytest.mark.asyncio
async def test_wrong_numeric_types_and_impossible_claims_fail_schema(
    field: str, value: object
) -> None:
    c = case()
    data = c.reference.expected.model_dump(mode="json")
    data["summary"]["groups"][0][field] = value
    result = await c.verifier.verify(c.reference.scope, canonical_json(data), c.principal)
    assert result.status == "FAILED" and outcomes(result)["SCHEMA"] == "FAIL"


@pytest.mark.parametrize(
    "change,failed_check",
    [
        ("amount", "AMOUNTS"),
        ("flag_count", "FLAGGED"),
        ("flag_amount", "FLAGGED"),
        ("rows", "ROWS"),
        ("currency", "CURRENCIES"),
        ("snapshot", "SCOPE"),
        ("date", "SCOPE"),
        ("tenant", "SCOPE"),
        ("data_pin", "PROVENANCE"),
        ("manifest_pin", "PROVENANCE"),
        ("model", "PROVENANCE"),
        ("evidence_checksum", "EVIDENCE"),
        ("missing_evidence", "EVIDENCE"),
    ],
)
@pytest.mark.asyncio
async def test_plausible_but_wrong_claims_fail_independent_checks(
    change: str, failed_check: str
) -> None:
    c = case()
    data = c.reference.expected.model_dump(mode="json")
    summary, group = data["summary"], data["summary"]["groups"][0]
    if change == "amount":
        group["amount_minor"] += 1
    elif change == "flag_count":
        group["flagged_count"] = 1
    elif change == "flag_amount":
        group["flagged_amount_minor"] += 1
    elif change == "rows":
        group["transaction_count"] = summary["matched_rows"] = 4
    elif change == "currency":
        group["group"] = group["currency"] = "EUR"
    elif change == "snapshot":
        summary["provenance"]["snapshot_id"] = "S2"
    elif change == "tenant":
        summary["provenance"]["tenant_id"] = "B"
    elif change == "date":
        summary["start"] = "2026-08-01T00:00:00Z"
    elif change in {"data_pin", "manifest_pin"}:
        summary["provenance"]["data_checksum" if change == "data_pin" else "manifest_checksum"] = (
            "0" * 64
        )
    elif change == "model":
        summary["provenance"]["model_versions"] = ["unknown-model"]
    elif change == "evidence_checksum":
        data["evidence_refs"][0]["checksum"] = "0" * 64
    else:
        data["evidence_refs"] = []
    report = await c.verifier.verify(c.reference.scope, canonical_json(data), c.principal)
    assert report.status == "FAILED" and outcomes(report)[failed_check] == "FAIL"
    assert outcomes(report)["SCHEMA"] == "PASS"


@pytest.mark.parametrize("missing", ["candidate", "reference", "both"])
@pytest.mark.asyncio
async def test_missing_data_stays_unknown_never_zero_or_verified(missing: str) -> None:
    c = case()
    unavailable = c.reference.expected.model_copy(
        update={
            "summary": c.reference.expected.summary.model_copy(
                update={
                    "status": "unavailable",
                    "groups": (),
                    "missing_fields": ("amount_minor",),
                }
            )
        }
    )
    reference = (
        c.reference.model_copy(update={"expected": unavailable})
        if missing != "candidate"
        else c.reference
    )
    candidate = unavailable if missing != "reference" else c.reference.expected
    source = InMemorySummaryReferenceSource(reference, c.principal)
    report = await DeterministicSummaryVerifier(source).verify(
        reference.scope, candidate.model_dump_json(), c.principal
    )
    assert report.status == "INCOMPLETE"
    assert all(
        outcomes(report)[name] == "UNKNOWN"
        for name in ("COMPLETENESS", "ROWS", "CURRENCIES", "AMOUNTS", "FLAGGED")
    )


@pytest.mark.parametrize("phase", ["resolve", "first_check", "final_check"])
@pytest.mark.parametrize("error", [ForbiddenError, RuntimeError])
@pytest.mark.asyncio
async def test_source_failure_is_safe_and_never_a_pass(
    monkeypatch: pytest.MonkeyPatch, phase: str, error: type[Exception]
) -> None:
    c = case()
    count = 0
    if phase == "resolve":

        async def resolve(*args: object) -> SummaryVerificationReference:
            raise error("private canary") if error is RuntimeError else error()

        monkeypatch.setattr(c.source, "resolve", resolve)
    else:

        def check(*args: object) -> None:
            nonlocal count
            count += 1
            if count == (2 if phase == "final_check" else 1):
                raise error("private canary") if error is RuntimeError else error()

        monkeypatch.setattr(c.source, "check", check)
    expected = ProviderUnavailableError if error is RuntimeError else ForbiddenError
    with pytest.raises(expected) as exc:
        await c.verifier.verify(
            c.reference.scope, c.reference.expected.model_dump_json(), c.principal
        )
    assert "canary" not in str(exc.value)


@pytest.mark.parametrize("phase", ["resolve", "first_check", "final_check"])
@pytest.mark.parametrize("error", [ForbiddenError, RuntimeError])
@pytest.mark.asyncio
async def test_requested_cancellation_wins_even_if_source_throws(
    monkeypatch: pytest.MonkeyPatch, phase: str, error: type[Exception]
) -> None:
    c = case()

    def cancel() -> None:
        task = asyncio.current_task()
        assert task is not None
        task.cancel()
        raise error()

    async def resolve(*args: object) -> SummaryVerificationReference:
        cancel()
        return c.reference

    count = 0

    def check(*args: object) -> None:
        nonlocal count
        count += 1
        if count == (2 if phase == "final_check" else 1):
            cancel()

    monkeypatch.setattr(
        c.source,
        "resolve" if phase == "resolve" else "check",
        resolve if phase == "resolve" else check,
    )
    with pytest.raises(asyncio.CancelledError):
        await asyncio.create_task(
            c.verifier.verify(
                c.reference.scope, c.reference.expected.model_dump_json(), c.principal
            )
        )


@pytest.mark.parametrize("late", [False, True])
@pytest.mark.asyncio
async def test_reference_timeout_and_cancel_suppressing_late_reply_are_rejected(
    monkeypatch: pytest.MonkeyPatch, late: bool
) -> None:
    c = case()

    async def resolve(*args: object) -> SummaryVerificationReference:
        try:
            await asyncio.sleep(1)
        except asyncio.CancelledError:
            if not late:
                raise
        return c.reference

    monkeypatch.setattr(c.source, "resolve", resolve)
    verifier = DeterministicSummaryVerifier(c.source, VerificationLimits(timeout_seconds=0.01))
    with pytest.raises(OperationTimeoutError):
        await verifier.verify(
            c.reference.scope, c.reference.expected.model_dump_json(), c.principal
        )


@pytest.mark.parametrize("change", ["principal", "scope", "malformed"])
@pytest.mark.asyncio
async def test_wrong_reference_binding_cannot_be_used(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    c = case()

    async def resolve(*args: object) -> SummaryVerificationReference:
        if change == "principal":
            return c.reference.model_copy(update={"principal_hash": "0" * 64})
        if change == "scope":
            return c.reference.model_copy(
                update={"scope": c.reference.scope.model_copy(update={"task_id": "different-task"})}
            )
        return c.reference.model_copy(update={"revision": -1})

    monkeypatch.setattr(c.source, "resolve", resolve)
    with pytest.raises(VerificationFailedError):
        await c.verifier.verify(
            c.reference.scope, c.reference.expected.model_dump_json(), c.principal
        )


@pytest.mark.asyncio
async def test_input_limit_and_invalid_text_have_no_source_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c = case()

    async def unexpected(*args: object) -> SummaryVerificationReference:
        pytest.fail("source must not be read")

    monkeypatch.setattr(c.source, "resolve", unexpected)
    verifier = DeterministicSummaryVerifier(c.source, VerificationLimits(max_candidate_chars=2))
    with pytest.raises(BudgetExceededError):
        await verifier.verify(c.reference.scope, "aaa", c.principal)
    for text in (None, "\ud800"):
        with pytest.raises(InvalidInputError):
            await verifier.verify(c.reference.scope, text, c.principal)


@pytest.mark.asyncio
async def test_canary_output_is_absent_from_report() -> None:
    c = case()
    result = await c.verifier.verify(c.reference.scope, '{"secret":"private-canary"}', c.principal)
    assert result.status == "FAILED"
    assert "private-canary" not in result.model_dump_json()


@pytest.mark.parametrize(
    "field",
    [
        "tenant_id",
        "snapshot_id",
        "schema_version",
        "manifest_version",
        "data_checksum",
        "manifest_checksum",
        "model_versions",
    ],
)
@pytest.mark.asyncio
async def test_missing_provenance_never_inherits_trusted_pins(field: str) -> None:
    c = case()
    data = c.reference.expected.model_dump(mode="json")
    del data["summary"]["provenance"][field]
    report = await c.verifier.verify(c.reference.scope, canonical_json(data), c.principal)
    assert report.status == "FAILED"
