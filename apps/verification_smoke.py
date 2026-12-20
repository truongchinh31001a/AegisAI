"""Independent fixed oracle versus synthetic MCP summary; no model or real BNPL."""

import asyncio
from hashlib import sha256
from importlib.resources import files
from pathlib import Path

from pydantic import JsonValue

from aegis.core.bnpl import BNPLProvenance, BNPLSummaryArgs, BNPLSummaryResult
from aegis.core.contracts import Evidence, EvidenceSourceType, Principal
from aegis.core.errors import ForbiddenError, VerificationFailedError
from aegis.core.json import canonical_json, parse_json
from aegis.core.verification import (
    SummaryCandidate,
    SummaryVerificationReference,
    SummaryVerificationScope,
    verification_principal_hash,
)
from aegis.evaluation.verification import DeterministicSummaryVerifier
from aegis.mcp.bnpl import prepare_bnpl_snapshot
from apps.adapters.verification import InMemorySummaryReferenceSource
from apps.bnpl_smoke import (
    QUERY_END,
    QUERY_START,
    bnpl_call,
    bnpl_principal,
    build_demo,
    load_bnpl_fixture,
)

ORACLE_SHA256 = "5f1b74e0fe21b212d66b9b841876f1b6fdb76e2d88e15241ba0852167b2dc3a8"


def demo_principal() -> Principal:
    p = bnpl_principal()
    return Principal.model_validate(p.model_dump() | {"scopes": (*p.scopes, "verification:read")})


def summary_evidence(provenance: BNPLProvenance) -> tuple[Evidence, ...]:
    return (
        Evidence(
            id="bnpl-snapshot",
            source_type=EvidenceSourceType.DATASET,
            source_ref=f"bnpl-synthetic/{provenance.tenant_id}/{provenance.snapshot_id}",
            version=provenance.manifest_version,
            checksum=provenance.data_checksum,
        ),
    )


def demo_reference(*, tenant: str = "A", snapshot: str = "S1") -> SummaryVerificationReference:
    resource = files("aegis.evaluation").joinpath("data/oracles/bnpl_v1.json")
    payload = (
        resource.read_bytes()
        if resource.is_file()
        else (Path(__file__).resolve().parents[1] / "fixtures/bnpl/oracles_v1.json").read_bytes()
    )
    if len(payload) > 32768 or sha256(payload).hexdigest() != ORACLE_SHA256:
        raise VerificationFailedError()
    oracle = parse_json(payload.decode("utf-8"))
    if not isinstance(oracle, dict) or oracle.get("version") != "bnpl-oracles-v1":
        raise VerificationFailedError()
    row = oracle.get(f"{tenant}_{snapshot}")
    if not isinstance(row, dict):
        raise VerificationFailedError()
    source = next(
        s
        for s in load_bnpl_fixture().snapshots
        if (s.tenant_id, s.snapshot_id) == (tenant, snapshot)
    )
    manifest = prepare_bnpl_snapshot(source).manifest
    provenance = BNPLProvenance.model_validate(
        manifest.model_dump(include=set(BNPLProvenance.model_fields))
    )
    query = BNPLSummaryArgs(
        snapshot_id=snapshot, start=QUERY_START, end=QUERY_END, group_by="currency"
    )
    summary = BNPLSummaryResult.model_validate(
        {
            "provenance": provenance,
            "start": query.start,
            "end": query.end,
            "status": "complete",
            "group_by": "currency",
            "matched_rows": row["matched_rows"],
            "groups": row["groups"],
        }
    )
    principal = demo_principal()
    if tenant != principal.tenant_id:
        principal = Principal.model_validate(
            principal.model_dump() | {"tenant_id": tenant, "user_id": f"synthetic-{tenant}-analyst"}
        )
    return SummaryVerificationReference(
        scope=SummaryVerificationScope(
            task_id="synthetic-summary", provenance=provenance, query=query
        ),
        principal_hash=verification_principal_hash(principal),
        revision=0,
        oracle_version="bnpl-oracles-v1",
        expected=SummaryCandidate(summary=summary, evidence_refs=summary_evidence(provenance)),
    )


async def run_smoke() -> dict[str, JsonValue]:
    principal, reference, demo = demo_principal(), demo_reference(), build_demo()
    source = InMemorySummaryReferenceSource(reference, principal)
    verifier = DeterministicSummaryVerifier(source)
    reply = await demo.gateway.invoke(
        bnpl_call("get_risk_summary", start=QUERY_START, end=QUERY_END, group_by="currency"),
        principal,
    )
    actual = BNPLSummaryResult.model_validate(reply.data)
    candidate = SummaryCandidate(summary=actual, evidence_refs=summary_evidence(actual.provenance))
    valid = await verifier.verify(reference.scope, candidate.model_dump_json(), principal)
    wrong_group = actual.groups[0].model_copy(update={"amount_minor": 60001})
    wrong = candidate.model_copy(
        update={"summary": actual.model_copy(update={"groups": (wrong_group,)})}
    )
    failed = await verifier.verify(reference.scope, wrong.model_dump_json(), principal)
    unavailable = actual.model_copy(
        update={
            "status": "unavailable",
            "groups": (),
            "missing_fields": ("amount_minor",),
        }
    )
    incomplete = await verifier.verify(
        reference.scope,
        candidate.model_copy(update={"summary": unavailable}).model_dump_json(),
        principal,
    )
    source.revoke()
    denied = False
    try:
        await verifier.verify(reference.scope, candidate.model_dump_json(), principal)
    except ForbiddenError:
        denied = True
    return {
        "mode": "offline-independent-summary-verification",
        "valid": valid.status,
        "wrong_amount": failed.status,
        "missing_data": incomplete.status,
        "revoked_denied": denied,
        "checks": len(valid.checks),
        "provider_calls": 0,
        "real_bnpl": "PENDING",
        "production_auth": "PENDING",
        "semantic_verification": "PENDING",
        "repair_loop": "NOT_IMPLEMENTED",
        "held_out_120_case_benchmark": "PENDING",
        "G3_G4_G5": "PENDING",
    }


def main() -> None:
    print(canonical_json(asyncio.run(run_smoke())))


if __name__ == "__main__":
    main()
