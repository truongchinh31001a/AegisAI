# P4-06 bridge wire, consumer boundary and recovery review

This review adds a **mock-only wire adapter**, redacted status receipts, an
internal intent recheck and fail-closed local journal recovery. Execution and
dispatch remain disabled. There is no listener, live transport, production
credential verifier, effect consumer, Docker connection or submitted-code runner.
The previous runtime RPC v2 and runner frame v1 remain separate and unchanged.

This is the historical P4-06 review. P4-07 adds a separate
[durable fake consumer/backend reference](sandbox-effects.md); production effects
and real backend fencing remain open. The wire and NO_DISPATCH review are unchanged.

```powershell
uv run pytest -q tests/integration/test_sandbox_bridge_regressions.py
uv run python -m apps.sandbox_bridge_design
```

## Wire contract and authority

[MockBridgeWireClient/Server](../apps/adapters/sandbox_bridge_wire.py) use only an
explicit HTTPX MockTransport. The fixed `bridge.invalid` origin is an in-process
test route; the client cannot select a live transport or discover credentials
from the environment. No network server is started.

Requests are POST `/v1/bridge/{operation}` with JSON UTF-8/identity metadata,
exact `protocol=aegis-bridge-review-v1`, 32-hex `request_id`, `operation` and
`payload`. Query/fragment, extra fields, duplicate/deep/invalid JSON, protocol
downgrades and route/operation mismatch fail closed. One explicit Bearer credential
is required per call; the registered mock auth port supplies service/tenant/scopes.
Caller identity, session, observation, cleanup proof and Docker options are refused.
Neither a syntactically valid plan/lease nor a mock Bearer string is real authority.

| Operation | Payload | Returned state |
| --- | --- | --- |
| prepare_create | plan, lease | CREATE_PENDING |
| prepare_start | lease, expected revision | START_PENDING |
| confirm | lease, expected revision | CREATED, RUNNING or QUARANTINED from injected observer |
| reconcile | lease | CLEANED or QUARANTINED from injected observer |
| status | lease_id | Current owner-scoped metadata; no mutation |

Success envelopes echo protocol/request/operation and contain only a
`BridgeReceipt`: store/lease/runtime IDs, plan checksum, state/revision/writer fence,
seal/cleanup flags and fixed `execution=disabled`, `dispatch=disabled`,
`credential_recovery=not-provided`. They never return a raw lease, token, token
digest, resource ID, identity, code, internal intent or full ownership record.
Credentials and raw tokens appear only in explicit requests requiring them; this
is not a general request-logging redaction system. Production TLS and safe logging
still need implementation.

Errors use fixed shared code/message/retryable values with strict HTTP mapping
(400/403/409/429/503/504/500). Private exception text is not returned. The client
checks correlation, exact envelope, metadata, operation-compatible state and
lease/runtime/plan binding, and closes replies on failure. Request default is
1 MiB (ceiling 2 MiB), reply 32 KiB (ceiling 64 KiB), outer operation deadline
1 second (ceiling 5 seconds). No retries occur, including after retryable errors,
timeouts, cancellation or a reply lost after commit. A synchronous reference port
cannot be forcibly interrupted; the client detects elapsed deadline after it
returns. Production async I/O and hard service deadlines remain open.

## Consumer boundary

`prepare_create`/`prepare_start` persist metadata before returning an internal
disabled intent. Publication now verifies the exact proposed record against the
journal receipt, reloads it under the current fenced session and checks current
identity/policy around read-back. Changed ownership/provenance/resource, post-write
credential/grant loss or takeover cannot publish an intent as a current result.
The committed obligation remains in the journal if publication fails.

Internal `review_intent(credential, intent)` repeats current run authorization,
full lease/token/record binding and exact session/revision read-back. It returns
`VALIDATED_NO_DISPATCH` plus a redacted receipt. It does not write a consumer claim,
consume an intent or provide a dispatch permission. Repeat successful review is
deliberately possible and does not mean an effect can be sent twice. There is no
wire endpoint for review, consume, dispatch, claim, adopt or credential rotation.

```mermaid
flowchart LR
    Caller[Explicit test caller] --> Wire[Mock HTTP wire / per-call credential]
    Wire --> Bridge[Current auth + exact plan / owner policy]
    Bridge --> Journal[Atomic local record + event / fenced session]
    Journal --> Readback[Exact receipt and current authority read-back]
    Readback --> Receipt[Redacted disabled receipt]
    Internal[Internal saved intent] --> Review[Fresh internal review: no dispatch]
    Review --> Bridge
    Future[Future durable consumer + backend fence] -. NOT IMPLEMENTED .-> Effects[Real effects]
```

A future effect consumer needs an atomic durable admission/claim design, backend
fencing and ambiguous-effect reconciliation. Authority can change after a local
review; the review is not atomic with any future remote action. This task provides
no exactly-once guarantee, backend fencing or end-to-end supervisor integration.

## Recovery decisions

| Failure | Current reference behavior | Remaining gate |
| --- | --- | --- |
| Service credential missing/revoked/expired | Deny before journal access; old intent/receipt cannot authenticate | Workload reauthentication / approved credential provisioning |
| Fresh same-owner cleanup credential, raw ownership token lost | `status` may read redacted metadata using lease ID; it cannot mutate, restore a token or dispatch | Vault/authorized secret recovery; no adoption bypass |
| Foreign service/tenant or stale policy | Deny status and mutation | Production identity and policy deployment |
| Reply lost, response budget exceeded or auth lost after write | No automatic resend; pending metadata may already exist; inspect with current owner authority | Durable request-outcome protocol for a real service |
| Busy lock / injected SQLITE_FULL / event failure | Safe typed failure, confirmed rollback where possible, no returned intent | Real filesystem quota/exhaustion and operational recovery |
| COMMIT acknowledgement uncertain or ROLLBACK fails | Retire connection; every later operation fails; explicit pinned reopen required | Process/power-loss/fsync and production storage testing |
| Pinned reopen and trusted takeover | Validate all rows including terminal ones, atomically fence old session and quarantine unresolved records | Real backend epoch enforcement and scoped orphan observation |
| Missing/corrupt/foreign store, inconsistent audit/FK/root metadata | Fail closed; never silently recreate/reset or claim clean | Authorized restore and external store-ID pin retention |
| No valid settled absence proof | Keep QUARANTINED/sealed | Real resource and descendant observation |

`status` is intentionally a read-only owner diagnostic when the original raw token
is unavailable. Run grants are not needed for owner cleanup diagnostics, but fresh
cleanup scope, current policy and matching service/tenant remain mandatory. No token
is reconstructed from its digest or returned to a replacement worker. Mutating
cleanup still requires the original registered lease/token. Losing both service
credential and token supplies no recovery authority.

The [SQLite reference](../apps/adapters/sandbox_ownership_sqlite.py) validates audit
count/revision/lease/latest-state/fence coherence and immutable root store/capacity
pins, plus foreign-key consistency. Takeover checks terminal rows rather than
trusting their state index. Audit validation is bounded by persisted caps. These
checks detect the tested inconsistencies; an actor who rewrites the database and
authority metadata can still forge local data. This is not a tamper-proof audit.

## Evidence and acceptance limits

Baseline `ea41ecc`: 2,219 tests. P4-06 adds **80 regression cases**: 12 failed on
the P4-05 baseline; two further orphan/root inconsistencies were reproduced before
their respective fixes. The rest cover the new wire, receipt, review and diagnostic
behavior. Tests use mock transport, synthetic identity/observation, real temporary
SQLite metadata files and injected failures. They do not exhaust the host disk,
kill processes, interrupt power, run submitted code or contact a daemon.

The 18 isolation scenarios/profile remain byte-for-byte unchanged and NOT_RUN.
Production auth/listener, durable effect consumer/backend fencing, vault/adoption,
actual disk/restore/crash recovery, runner/image, filesystem artifacts and full
runtime restart remain NOT IMPLEMENTED/NOT ACCEPTED. Full Phase 4/FR-05/S05/G3 and
E2E-06/AT-06 remain open. Live BNPL/auth/read-only credentials and Ollama gates are
unchanged. See [test plan](test-plan.md), [acceptance matrix](phase-four-acceptance.md)
and [ADR 0006](adr/0006-bridge-wire-recovery-review.md).
