# ADR 0021 — Pinned local durable task metadata

Status: Accepted for P7-02 local offline metadata subset; production/worker/G5 pending.

## Context

P7-01 defines pinned records, authorization/verifier boundaries and a repository
port, but facts disappear with its in-memory instance. The design requires durable
task state before worker ownership, checkpointing and action recovery. No detailed
P7-02 breakdown existed; this task implements the next bounded persistence layer.

## Decision

Implement a local SQLite reference in apps, preserving the core repository port
and TaskLifecycle. Production PostgreSQL remains planned. Persist one complete
record/history/result per scoped composite key and update it with transactional
expected-revision CAS. Reuse logical bounds and immutable-prefix checks with the
in-memory adapter. Store exact schema/version/limits and a provisioning ID;
explicitly provision/reopen without automatic recreation, migration or repair.

Serialize reads and writes with short BEGIN IMMEDIATE transactions on the same
local file. Use DELETE/EXTRA journaling/synchronization, validate all bounded rows
and metadata, and reject corruption. This favors a small auditable reference over
read concurrency or a scalable production queue. Lost storage acknowledgements
retire the handle; require explicit pinned reopen and fact inspection, never
automatic replay. Keep current source/task checks and result re-verification in
the lifecycle rather than confusing persisted facts with current authority.

## Consequences

Metadata survives object/process exit, and cooperating processes cannot both
commit one revision or overfill the retained store. Before/after-COMMIT process
exits and injected lost acknowledgements are tested locally. These tests do not
certify power-loss durability or exactly-once execution. Checksums and file IDs
are consistency pins, not authenticity proofs against a privileged store rewrite.

Operations use synchronous bounded-size SQLite work and bounded busy wait;
filesystem latency is not hard-preemptible. A lifecycle timeout/cancellation or
revoked release after commit may leave a durable fact without a delivered reply.
Full records contain privileged data and need protected storage. No worker,
lease, checkpoint, retry/resume, real side effect, new API or production migration
is added. Full Phase 7/G5/live/benchmark gates stay pending; previous live/Compose
evidence and eighteen NOT_RUN isolation cases stay separate. See
[scope, failure rules and tests](../task-store.md).
