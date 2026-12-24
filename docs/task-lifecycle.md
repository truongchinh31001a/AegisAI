# P7-01 scoped task lifecycle foundation

P7-02 adds a separate [local durable SQLite metadata adapter](task-store.md)
behind the same repository port. The in-memory behavior and historical P7-01
evidence below are unchanged; worker/checkpoint/action recovery remains pending.

P7-01 is the first local Phase 7 breakdown from S09/FR-09, HAR-01/07/08 and the
design's pinned task/state-machine boundaries. It adds shared lifecycle contracts,
a bounded in-memory repository with optimistic revision checks, and an authorized
metadata coordinator with mandatory completion verification. It does not execute
model/tool/runtime actions, run a worker, or complete the durable harness/G5 gate.

```powershell
uv run python -m apps.task_lifecycle_smoke
uv run pytest -q tests/contracts/test_task_lifecycle_contracts.py tests/unit/harness/test_task_store.py tests/integration/test_task_lifecycle.py tests/unit/test_architecture.py
```

The smoke composes the existing independent P6-01 verifier over the original
synthetic BNPL oracle. It commits QUEUED → RUNNING → VERIFYING → SUCCEEDED and
re-verifies the saved result on read. There are **zero provider/tool/runtime
calls**. Its TaskRequest disables call/token/USD capacity; the lifecycle never
spends it. The existing P1-06 [MinimalHarness](harness.md), local demo/conversations,
Ollama defaults and prior live/Compose acceptance remain unchanged.

## Components and immutable pins

| Component | Responsibility |
| --- | --- |
| [Core contracts](../aegis/core/task_lifecycle.py) | Scoped key, task manifest, limits/command/event/verification/record, legal transition rule and policy/verifier/repository ports |
| [TaskLifecycle](../aegis/harness/task_lifecycle.py) | Owner binding, current authorization, bounded store/verifier awaits, verifier-gated completion and fresh release checks |
| [InMemoryTaskRepository](../aegis/harness/task_store.py) | Bounded detached snapshots, no overwrite/create replay, local RLock-protected CAS and immutable manifest/history prefix |
| [Synthetic apps adapters](../apps/adapters/task_lifecycle.py) | Explicit task grants and actual P6-01 completion/source checks, without production authentication or real execution |
| [Smoke composition](../apps/task_lifecycle_smoke.py) | Register a real local prompt pin and assemble synthetic task/model/source/config metadata, repository, policy and verifier |

The manifest pins the complete TaskRequest (including input, budget and snapshot
ID), snapshot content checksum, prompt ID/version/hash, model provider/name/revision,
config hash and verifier version. Submit snapshots the caller's JSON. Each record
binds tenant/user/task key, manifest hash, revision and contiguous event history.
CAS rejects changed pins/history even if a caller recalculates their hash. Returned
records and verifier inputs are detached copies; nested JSON cannot mutate stored
state by retaining a reference.

Pins are application-resolved assertions, not model/source attestation. The
composition registers its prompt and checks its synthetic source mapping. A real
composition still needs trusted identity, source/model/config resolution and
current policy. Hashes detect inconsistency, not authenticity or coherent hostile
modification of a trusted store.

## Supported metadata state machine

```mermaid
stateDiagram-v2
    [*] --> QUEUED: submit
    QUEUED --> RUNNING: STARTED
    RUNNING --> VERIFYING: VERIFYING
    VERIFYING --> SUCCEEDED: verifier PASSED
    VERIFYING --> PARTIAL: verifier INCOMPLETE
    VERIFYING --> FAILED: verifier FAILED
    RUNNING --> PARTIAL: STOPPED
    VERIFYING --> PARTIAL: STOPPED
    QUEUED --> CANCELLED: explicit cancel
    RUNNING --> CANCELLED: explicit cancel
    VERIFYING --> CANCELLED: explicit cancel
```

Explicit FAILED and BUDGET_EXCEEDED commands also terminate any supported active
state (QUEUED/RUNNING/VERIFYING). Generic FAILED requires a safe non-budget error
code; budget exhaustion has its own event/state. Terminal states cannot restart,
retry, resume, cancel or otherwise transition. WAITING_APPROVAL and RETRY_PENDING
remain reserved vocabulary and are **unsupported** in this foundation.

`advance` cannot request SUCCEEDED or inject a verification ticket. `complete`
requires the expected revision in VERIFYING and calls the configured verifier.
Its internal verdict binds manifest, candidate, acting principal, verifier version
and independent reference/revision. Only PASSED commits the exact candidate.
INCOMPLETE commits PARTIAL without candidate data; deterministic failure commits
FAILED without candidate data. Source denial or verifier infrastructure failure
withholds completion and leaves the previous metadata state intact unless a
repository write had already committed.

The fake completion adapter invokes the actual P6-01 deterministic summary checks;
it does not trust a candidate's `verified` field. The coordinator trusts its injected
verifier and repository ports; it cannot independently establish arbitrary claims
or detect a malicious verifier issuing a dishonest positive verdict.

## Authorization, reads and races

Keys are derived from the validated current principal. Submit rejects foreign
owner/tenant binding before storage. Current policy is checked before reads,
before writes and before reply release. The synthetic policy requires the exact
configured owner/task and current policy version, Analyst membership and explicit
`task:submit/read/advance/cancel/complete` scopes as applicable. Non-submit
operations also require task:read. Admin alone is not an override. Principals in
these apps are synthetic, not an authentication service.

Successful completion checks source authority before CAS and before returning.
Reading a saved success runs the verifier again over the saved candidate and
requires the same verdict/pins, then checks current source/task access before
release. Saved success does not grant future data access. Revocation withholds
the result; it does not rewrite an already committed historical event.

Every update supplies an expected revision; at most one update of the same
revision commits in the retained local store. A cancel committed while completion
awaits verification defeats that completion's stale CAS. Two concurrent completions
may both perform verification, but only one may commit. This is **metadata CAS**,
not worker ownership, distributed fencing or exactly-once action execution.

## Bounds, cancellation and uncertain writes

Default limits: 128 retained records (ceiling 1,024), 64 events, 32,768 manifest
characters, 32,768 candidate characters, and a five-second operation deadline
(ceiling 180 seconds). Candidate/manifest ceilings are 131,072 characters. History
limits reserve one event for terminal cancellation; a two-event store permits
submit/cancel and prevents starting work that would consume that final slot.
Records are not evicted or deleted to accept a duplicate task ID; terminal records
still consume capacity for the lifetime of this store instance.

One deadline covers the metadata/verifier operation. Remaining time and pending
cancellation are checked after awaits, validation and immediately before reply
release, including no-yield/cancel-suppressing late ports. Synchronous ports must
remain trusted and bounded; there is no hard thread/process preemption.

TaskRequest execution budgets are pinned metadata, not reservations enforced by
this coordinator. No action is dispatched here. Integrating actual action budget,
retry, hooks, checkpoints and worker execution remains later work.

Cancelling an API coroutine propagates CancelledError and withholds its reply;
it is distinct from the explicit CANCELLED state command. Before a write, state
can remain VERIFYING. After a repository commit, metadata may already have advanced
even if response delivery, policy or source checking fails. The coordinator never
automatically retries or assumes rollback/absence. A retained caller may perform
an authorized fresh read to inspect current metadata; no durable recovery or safe
real-side-effect replay is claimed.

Stale/missing/duplicate revisions use safe INVALID_INPUT; corrupt or mismatched
records/verdicts use VERIFICATION_FAILED. Capacity uses BUDGET_EXCEEDED, operation
expiry uses TIMEOUT, policy denial uses FORBIDDEN, and unknown port errors map to
safe PROVIDER_UNAVAILABLE. No exception text is copied into events.

## Data exposure and remaining gates

Event payloads contain only sequence, previous/current state, kind, actor hash and
safe error code. They omit prompt, task input, candidate, source content and raw
exceptions. A full authorized TaskRecord still serializes its manifest/task input
and, on success, verified result. It is an internal privileged snapshot, **not**
a redacted public API/log DTO. The repository itself is a trusted internal port
and must not be exposed as a way to bypass policy/verifier gating.

Baseline `325ef72`: 3,651 passing tests and one existing opt-in image skip. P7-01
adds **118 cases** (59 contracts, 12 repository unit, 47 integration). Including
thirteen architecture checks, the focused suite has **131 passing cases**. Tests
cover transition/terminal rules, pin/history tampering, two-thread CAS, snapshots,
verifier outcomes, current grants/revoke, concurrent completion/cancel, uncertain
writes, actual cancellation, timeout, malformed data and safe errors.

Full local validation: **3,769 passed, 1 skipped**; Ruff lint/format and strict
mypy **156 source files** pass. The existing opt-in built-container test needs
`STAGING_TEST_IMAGE` and remains skipped. `uv build` and lifecycle smoke from the
wheel outside the checkout pass, with revision 3 and no model/tool/runtime calls.
The old P1-06 wheel smoke still succeeds with sum 5, two fake LLM calls and one
fake tool call. Package source/test/docs match the checkout; diagram validation
checks XML IDs/edges/bounds structurally and preserves historical pages 07–40.
No visual renderer, benchmark or real acceptance is implied.

Production identity/authorization, durable PostgreSQL/worker storage, lease/
heartbeat/fencing, checkpoints, resume/recovery, retry/approval/hook execution,
artifact publication, real action budget integration, real model/tools/BNPL and
full S09/FR-09/Phase 7/G5/E2E/AT/BEN acceptance remain **PENDING**. The full Phase 6
gates remain open. Prior local live/Compose evidence stays separate and all eighteen
sandbox isolation scenarios remain NOT_RUN. This composition opens no model/daemon
connection and executes no submitted code. See [ADR 0020](adr/0020-task-lifecycle-foundation.md).
