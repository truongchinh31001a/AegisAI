"""Independent fixture oracle versus the actual read-only synthetic MCP path."""

import asyncio
from hashlib import sha256
from pathlib import Path
from time import sleep

import pytest

from aegis.core.bnpl import BNPLSummaryResult
from aegis.core.contracts import Principal, Role
from aegis.core.errors import ForbiddenError, OperationTimeoutError, VerificationFailedError
from aegis.core.json import canonical_json
from aegis.core.verification import (
    SummaryCandidate,
    SummaryVerificationReference,
    VerificationLimits,
)
from aegis.evaluation.verification import DeterministicSummaryVerifier
from apps.adapters.verification import InMemorySummaryReferenceSource
from apps.bnpl_smoke import QUERY_END, QUERY_START, bnpl_call, build_demo
from apps.verification_smoke import (
    ORACLE_SHA256,
    demo_principal,
    demo_reference,
    run_smoke,
    summary_evidence,
)


@pytest.mark.parametrize("tenant,snapshot", [("A", "S1"), ("A", "S2"), ("B", "S1")])
@pytest.mark.asyncio
async def test_actual_scoped_summary_matches_independent_fixed_oracle(
    tenant: str, snapshot: str
) -> None:
    principal = demo_principal().model_copy(
        update={
            "tenant_id": tenant,
            "user_id": f"synthetic-{tenant}-analyst",
        }
    )
    reference = demo_reference(tenant=tenant, snapshot=snapshot)
    source = InMemorySummaryReferenceSource(reference, principal)
    demo = build_demo()
    observed = await demo.gateway.invoke(
        bnpl_call(
            "get_risk_summary",
            snapshot=snapshot,
            start=QUERY_START,
            end=QUERY_END,
            group_by="currency",
        ),
        principal,
    )
    actual = BNPLSummaryResult.model_validate(observed.data)
    candidate = SummaryCandidate(summary=actual, evidence_refs=summary_evidence(actual.provenance))
    if snapshot == "S2":
        assert {g.currency for g in actual.groups} == {"EUR", "USD"}
        # Ordering is not evidence of correctness; compare independent per-currency values.
        candidate = candidate.model_copy(
            update={"summary": actual.model_copy(update={"groups": tuple(reversed(actual.groups))})}
        )
    report = await DeterministicSummaryVerifier(source).verify(
        reference.scope, candidate.model_dump_json(), principal
    )
    assert report.status == "PASSED" and len(report.checks) == 9


@pytest.mark.parametrize("change", ["tenant", "user", "viewer", "scope", "policy", "admin"])
@pytest.mark.asyncio
async def test_synthetic_reference_denies_ungranted_identity_even_for_admin(change: str) -> None:
    principal, reference = demo_principal(), demo_reference()
    source = InMemorySummaryReferenceSource(reference, principal)
    updates: dict[str, object] = {
        "tenant": {"tenant_id": "B"},
        "user": {"user_id": "other"},
        "viewer": {"roles": (Role.VIEWER,)},
        "scope": {"scopes": ()},
        "policy": {"policy_version": "new-version"},
        "admin": {"roles": (Role.ADMIN,)},
    }[change]
    other = Principal.model_validate(principal.model_dump() | updates)
    with pytest.raises(ForbiddenError):
        await DeterministicSummaryVerifier(source).verify(
            reference.scope, reference.expected.model_dump_json(), other
        )


@pytest.mark.parametrize("phase", ["before", "after_resolve", "before_release"])
@pytest.mark.asyncio
async def test_revocation_withholds_even_an_otherwise_correct_report(
    monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    principal, reference = demo_principal(), demo_reference()
    source = InMemorySummaryReferenceSource(reference, principal)
    if phase == "before":
        source.revoke()
    elif phase == "after_resolve":
        resolve = source.resolve

        async def revoked(*args: object) -> SummaryVerificationReference:
            result = await resolve(*args)
            source.revoke()
            return result

        monkeypatch.setattr(source, "resolve", revoked)
    else:
        check, count = source.check, 0

        def revoked_check(*args: object) -> None:
            nonlocal count
            count += 1
            if count == 2:
                source.revoke()
            check(*args)

        monkeypatch.setattr(source, "check", revoked_check)
    with pytest.raises(ForbiddenError):
        await DeterministicSummaryVerifier(source).verify(
            reference.scope, reference.expected.model_dump_json(), principal
        )


@pytest.mark.asyncio
async def test_no_yield_source_cannot_publish_after_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    principal, reference = demo_principal(), demo_reference()
    source = InMemorySummaryReferenceSource(reference, principal)

    async def delayed(*args: object) -> SummaryVerificationReference:
        sleep(0.03)  # Simulates a trusted port returning late without yielding.
        return reference

    monkeypatch.setattr(source, "resolve", delayed)
    verifier = DeterministicSummaryVerifier(source, VerificationLimits(timeout_seconds=0.01))
    with pytest.raises(OperationTimeoutError):
        await verifier.verify(reference.scope, reference.expected.model_dump_json(), principal)


@pytest.mark.asyncio
async def test_actual_cancellation_propagates_to_reference_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    principal, reference = demo_principal(), demo_reference()
    source = InMemorySummaryReferenceSource(reference, principal)
    entered, cancelled = asyncio.Event(), asyncio.Event()

    async def blocked(*args: object) -> SummaryVerificationReference:
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
        return reference

    monkeypatch.setattr(source, "resolve", blocked)
    task = asyncio.create_task(
        DeterministicSummaryVerifier(source).verify(
            reference.scope, reference.expected.model_dump_json(), principal
        )
    )
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancelled.is_set()


@pytest.mark.asyncio
async def test_summary_producer_cannot_override_deterministic_failure_with_judge_vote() -> None:
    principal, reference = demo_principal(), demo_reference()
    source = InMemorySummaryReferenceSource(reference, principal)
    data = reference.expected.model_dump(mode="json")
    data["summary"]["groups"][0]["amount_minor"] = 99999
    data["judge_vote"] = "PASS"
    report = await DeterministicSummaryVerifier(source).verify(
        reference.scope, canonical_json(data), principal
    )
    assert report.status == "FAILED" and report.checks[0].outcome == "FAIL"


def test_oracle_fixture_is_original_pin_and_missing_case_is_not_synthesized() -> None:
    path = Path(__file__).resolve().parents[2] / "fixtures/bnpl/oracles_v1.json"
    assert sha256(path.read_bytes()).hexdigest() == ORACLE_SHA256
    with pytest.raises(VerificationFailedError):
        demo_reference(snapshot="S3")


@pytest.mark.asyncio
async def test_smoke_reports_only_implemented_subset_and_pending_real_gates() -> None:
    report = await run_smoke()
    assert report["valid"] == "PASSED" and report["wrong_amount"] == "FAILED"
    assert report["missing_data"] == "INCOMPLETE" and report["revoked_denied"] is True
    assert report["provider_calls"] == 0 and report["checks"] == 9
    for key in (
        "real_bnpl",
        "production_auth",
        "semantic_verification",
        "held_out_120_case_benchmark",
        "G3_G4_G5",
    ):
        assert report[key] == "PENDING"
