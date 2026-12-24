# P7-02 — Local durable task metadata repository

P7-02 is the next local breakdown of the design's pinned state/persistence
boundary (S09/FR-09, HAR-05/06 metadata subset). It implements the existing
TaskRepository port with a local SQLite reference adapter in
[`apps/adapters/task_store_sqlite.py`](../apps/adapters/task_store_sqlite.py).
The domain still depends only on core/harness ports. PostgreSQL, workers,
checkpoints and action recovery remain **PENDING**.

```powershell
uv run python -m apps.task_store_smoke
uv run pytest -q tests/integration/test_task_store_sqlite.py tests/contracts/test_task_lifecycle_contracts.py tests/unit/harness/test_task_store.py tests/integration/test_task_lifecycle.py tests/unit/test_architecture.py
```

The smoke uses a temporary local file, commits a synthetic verified success,
closes the repository, explicitly reopens the same store, and freshly verifies
the saved result through TaskLifecycle. It performs zero provider/tool/runtime
calls. The temporary directory is removed after this demonstration; a real
composition must provision a retained, application-owned directory separately.
Existing smoke, worker/API and prior live/Compose evidence are unchanged.

## Provisioning and ownership

Provision a **new** file explicitly with `SQLiteTaskRepository(path, create=True)`.
The parent directory must already exist. Provisioning uses exclusive creation;
an existing or partially provisioned file is never overwritten, repaired or
silently treated as empty. A provisioning failure can leave an unusable file for
operator inspection. No automatic cleanup/recreation is attempted.

Retain `repository.store_id` in trusted application configuration. Reopen with
`SQLiteTaskRepository(path, expected_store_id=trusted_id, limits=original_limits)`.
The caller must supply the original limits (defaults are allowed if originally
used). The stored schema/version, store ID and canonical limits must match
exactly. Reading the ID from an untrusted database and accepting it as authority
defeats the provisioning pin. Missing paths are never auto-created on reopen.

Each operation opens its own connection in `mode=rw`, checks the retained file's
device/inode identity, and owns a short `BEGIN IMMEDIATE` transaction. Every
cooperating process must use the **same retained local file** and trusted pins;
copied/divergent files do not share CAS or capacity. Repository objects cannot
be inherited into another process; explicitly reopen there. `close()` retires
an object and is idempotent; it is not a concurrent cancellation mechanism.

The reference requires DELETE journaling and synchronous EXTRA. SQLite commit
durability depends on the local filesystem/OS honoring its synchronization
contract. Network filesystems, hostile filesystem replacement, power-loss
certification, backup/restore and production database operations are outside
this offline acceptance. File identity/checksums do not authenticate a trusted
database against a coherent privileged rewrite or rollback to an older copy.

## Atomic metadata and bounds

The schema has one pinned metadata row and a task table with a composite
`(tenant_id, user_id, task_id)` primary key. One canonical TaskRecord JSON value
contains the manifest, event history, revision, state, verification and optional
successful result. The row also stores revision and a canonical record checksum.
Updating that whole value atomically avoids a separately committed event/result.

Create rejects duplicates and nonzero initial revisions. CAS compares the old
revision in the transaction and SQL predicate, requires exactly one changed row,
and preserves the exact manifest and event prefix. Shared checks in
[`aegis/harness/task_store.py`](../aegis/harness/task_store.py) keep the existing
in-memory and new durable adapters aligned. Concurrent metadata writers cannot
both commit the same expected revision. Both may already have run verification;
this is not worker ownership or exactly-once action execution.

Every transaction validates exact schema (including absence of extra SQL-defined
objects/triggers), metadata pins and all retained bounded records. Read checks
strict JSON, canonical serialization, checksum, row/key/revision agreement and
TaskRecord's full history/pin/verdict/result invariants. Corruption anywhere in
this small reference store blocks even an unrelated/missing-key read and any
write. Open additionally runs SQLite quick_check. There is no list/queue API,
query by caller-selected owner, event repair or downgrade/migration path.

LifecycleLimits remain unchanged: 128 records, 64 events, 32,768 manifest/result
characters and a five-second lifecycle deadline by default. Terminal records
continue consuming capacity after reopen. Active records reserve a terminal
event slot. Limits are immutable store configuration, not per-call overrides.
The adapter bounds row count and serialized payload length before decoding and
sets SQLite's per-value length limit. These logical limits do not establish a
physical disk quota or production retention/compaction policy.

## Failure, cancellation and release

| Boundary | Behavior / retained facts |
| --- | --- |
| Invalid update, stale revision, duplicate or full store | Reject; healthy instance remains usable; no metadata change |
| Missing/wrong store, schema/pin/record corruption | Safe failure; never fallback to an empty/in-memory replacement |
| Busy/I/O/SQLite error, including failed commit acknowledgement | Safe PROVIDER_UNAVAILABLE, retire instance; no automatic retry |
| Abrupt process exit before COMMIT | SQLite rolls back uncommitted metadata on reopen |
| Exit or lost acknowledgement after COMMIT | New revision can already be retained; explicitly reopen and inspect |
| Deadline/cancellation noticed after synchronous commit | Withhold reply; retained metadata can already have advanced |
| Rights/source revoked after reopen | TaskLifecycle denies release; persisted history remains unchanged |

Stale/missing/duplicate inputs use INVALID_INPUT; logical capacity uses
BUDGET_EXCEEDED. Inconsistent records/schema/pins use VERIFICATION_FAILED;
unreadable/non-SQLite files may produce PROVIDER_UNAVAILABLE. Errors expose fixed
safe messages and omit storage paths, payloads and native exception text.

`wait_ms` is a strict integer in 0–1000, default 100, bounding SQLite busy wait.
SQLite work is synchronous and trusted; there is no hard thread/process or disk
I/O preemption. The existing TaskLifecycle deadline/cancellation checks after
ports still withhold late replies, including a commit that already succeeded.
The adapter does not schedule asyncio work, swallow cancellation or retry writes.
Explicitly reopening and inspecting current facts does not authorize replaying
tools, models or runtime effects after an unknown outcome.

Repositories are internal privileged storage, not public authorization APIs.
TaskLifecycle remains responsible for current task/source authority, verifier
completion and saved-success re-verification. Store reopening reconstructs none
of those authorities. Full persisted records contain task input and verified
result data; only lifecycle event payloads are content-free. Directory permissions,
encryption, retention, source authority persistence and production identity need
their own reviewed implementations.

## Offline evidence and pending gates

Baseline `8e223f8`: 3,769 passed and one existing opt-in image skip. P7-02 adds
**62 integration cases**; with the unchanged lifecycle/core/store/architecture
tests the focused suite has **193 passing cases**. Cases include two independent
processes competing for a revision/capacity, abrupt exit before/after COMMIT,
lost acknowledgement during create/CAS, corrupt content/schema/pins, limits,
foreign tenant/user keys, missing/replaced/closed storage, lock failure, timeout/cancellation
after commit, reopen with current grants and actual independent verifier outcomes.
These are local metadata experiments, not power-loss or runtime isolation tests.

Full local validation: **3,831 passed, 1 skipped**; Ruff lint/format and strict
mypy **158 source files** pass. The existing opt-in built-container test still
requires `STAGING_TEST_IMAGE`. Packaging/smoke evidence is in the [test plan](test-plan.md).
`uv build` and the new SQLite, P7-01 and unchanged P1-06 smokes pass from the
wheel outside the checkout. Packaged code/tests/docs match source. Drawio page
42 and pages01/06 summarize this subset; pages07-41 remain unchanged historical
snapshots. XML IDs/edges/bounds were checked structurally; no visual renderer ran.
See [ADR 0021](adr/0021-local-durable-task-metadata.md) and
[P7-01 lifecycle semantics](task-lifecycle.md).

Full HAR-01–08/S09/FR-09/Phase 7/G5/E2E/AT/BEN acceptance, PostgreSQL/migrations,
worker leases/heartbeat/fencing, execution checkpoints/resume/reconciliation,
real action budgets/tools/models/BNPL, approvals/retries/hooks, artifact publishing,
production identity and durability/distribution remain **PENDING**. The eighteen
sandbox isolation scenarios remain NOT_RUN. Prior local live/Compose acceptance
is separate and is not reset or expanded by this task.
