"""Shared verification boundaries and report-reader consistency."""

from hashlib import sha256

import pytest
from pydantic import ValidationError

from aegis.core.json import canonical_json
from aegis.core.verification import (
    SUMMARY_CHECKS,
    SummaryCandidate,
    SummaryVerificationReference,
    SummaryVerificationReport,
    SummaryVerificationScope,
    VerificationLimits,
    verification_digest,
    verification_principal_hash,
)
from apps.verification_smoke import demo_principal, demo_reference


def report_payload() -> dict:
    reference = demo_reference()
    return {
        "scope_hash": verification_digest(reference.scope),
        "reference_hash": verification_digest(reference),
        "principal_hash": reference.principal_hash,
        "candidate_hash": "a" * 64,
        "revision": 0,
        "verifier_version": "bnpl-summary-verifier-v1",
        "status": "PASSED",
        "checks": [{"name": name, "outcome": "PASS"} for name in SUMMARY_CHECKS],
    }


def seal(payload: dict) -> dict:
    return payload | {"report_hash": sha256(canonical_json(payload).encode()).hexdigest()}


@pytest.mark.parametrize(
    "change",
    [
        {"max_candidate_chars": 0},
        {"max_candidate_chars": True},
        {"max_candidate_chars": 131073},
        {"timeout_seconds": 0},
        {"timeout_seconds": float("nan")},
        {"timeout_seconds": 181},
    ],
)
def test_limits_are_bounded(change: dict) -> None:
    with pytest.raises(ValidationError):
        VerificationLimits.model_validate(change)


@pytest.mark.parametrize("field,value", [("snapshot_id", "S2"), ("group_by", "day")])
def test_scope_requires_exact_supported_query(field: str, value: str) -> None:
    scope = demo_reference().scope.model_dump()
    scope["query"][field] = value
    with pytest.raises(ValidationError):
        SummaryVerificationScope.model_validate(scope)


@pytest.mark.parametrize("field", ["snapshot", "source", "query", "evidence", "duplicate"])
def test_reference_cannot_supply_foreign_or_untracked_gold(field: str) -> None:
    data = demo_reference().model_dump()
    if field == "snapshot":
        data["expected"]["summary"]["provenance"]["snapshot_id"] = "S2"
    elif field == "source":
        data["expected"]["summary"]["provenance"]["data_checksum"] = "0" * 64
    elif field == "query":
        data["expected"]["summary"]["start"] = "2026-08-01T00:00:00Z"
    elif field == "evidence":
        data["expected"]["evidence_refs"] = ()
    else:
        data["expected"]["evidence_refs"] *= 2
    with pytest.raises(ValidationError):
        SummaryVerificationReference.model_validate(data)


@pytest.mark.parametrize("extra", ["verified", "judge_vote", "status", "prose", "artifact"])
def test_candidate_cannot_self_attest_or_add_unchecked_claims(extra: str) -> None:
    with pytest.raises(ValidationError):
        SummaryCandidate.model_validate(demo_reference().expected.model_dump() | {extra: "PASS"})


def test_report_round_trip_and_digest_are_consistent() -> None:
    report = SummaryVerificationReport.model_validate(seal(report_payload()))
    assert SummaryVerificationReport.model_validate_json(report.model_dump_json()) == report
    with pytest.raises(ValidationError):
        SummaryVerificationReport.model_validate(report.model_dump() | {"revision": 1})


@pytest.mark.parametrize("outcome", ["FAIL", "UNKNOWN"])
def test_report_cannot_promote_failed_or_unknown_check_even_with_new_hash(outcome: str) -> None:
    payload = report_payload()
    payload["checks"][2]["outcome"] = outcome
    with pytest.raises(ValidationError):
        SummaryVerificationReport.model_validate(seal(payload))


@pytest.mark.parametrize("change", ["duplicate", "omitted", "reordered", "extra"])
def test_report_requires_all_mandatory_checks_once(change: str) -> None:
    payload = report_payload()
    if change == "duplicate":
        payload["checks"][1] = payload["checks"][0]
    elif change == "omitted":
        payload["checks"].pop()
    elif change == "reordered":
        payload["checks"].reverse()
    else:
        payload["checks"].append({"name": "JUDGE", "outcome": "PASS"})
    with pytest.raises(ValidationError):
        SummaryVerificationReport.model_validate(seal(payload))


@pytest.mark.parametrize("boundary", ["SCHEMA", "COMPLETENESS"])
def test_unchecked_data_cannot_be_reported_as_numeric_pass(boundary: str) -> None:
    payload = report_payload()
    payload["status"] = "INCOMPLETE"
    payload["checks"][SUMMARY_CHECKS.index(boundary)]["outcome"] = "UNKNOWN"
    with pytest.raises(ValidationError):
        SummaryVerificationReport.model_validate(seal(payload))


def test_principal_pin_is_set_canonical_and_changes_with_authority() -> None:
    principal = demo_principal()
    equivalent = principal.model_copy(update={"scopes": tuple(reversed(principal.scopes))})
    assert verification_principal_hash(principal) == verification_principal_hash(equivalent)
    for field, value in (("tenant_id", "B"), ("policy_version", "v2"), ("scopes", ())):
        changed = principal.model_copy(update={field: value})
        assert verification_principal_hash(principal) != verification_principal_hash(changed)
