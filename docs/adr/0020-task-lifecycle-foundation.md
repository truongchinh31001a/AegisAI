# ADR 0020 — Scoped optimistic task lifecycle foundation

Status: Accepted for P7-01 offline metadata subset; full Phase 7/G5 pending.

## Context

The design requires explicit task states, pinned inputs and verifier-gated success,
followed by worker ownership, checkpoints and recovery. P1-06 has a bounded smoke
loop but no reusable repository-backed lifecycle boundary. P6-01 provides a concrete
independent deterministic verifier. No detailed P7-01 task breakdown exists yet.

## Decision

Start Phase 7 with typed lifecycle manifests/keys/events/verdicts/records and core
policy/verifier/repository ports. Add an authorized metadata coordinator and a
bounded ephemeral repository with local atomic expected-revision CAS. Pin the task,
snapshot checksum, prompt/model/config and verifier version; preserve an immutable
event prefix and return detached snapshots.

Allow queued/running/verifying transitions and explicit safe terminals. Success
cannot be requested by a generic command: it requires the injected verifier's
candidate/manifest/principal-bound positive outcome. Missing/failed verification
never stores a candidate. Reauthorize source/task access before commit/release and
reverify saved successful data before later reads. Reserve a terminal-event slot
under bounded history. Leave approval/retry/resume paths unsupported until their
authority and recovery protocols exist.

Keep policy/concrete P6-01 composition in apps. Keep the existing MinimalHarness,
live demos and worker/API paths unchanged. The new coordinator performs metadata
operations and deterministic checks only; it does not dispatch tools/models or
replace existing execution-budget ledgers.

## Consequences

Local revision races cannot both commit; a committed cancel defeats a stale
completion. Both contenders may still run verification, so metadata CAS is not
exactly-once execution or worker ownership. An ambiguous write is not retried,
rolled back or interpreted as absence. In-memory facts survive only within the
retained instance and are not durable checkpoints.

Ports and caller authentication are trusted. Hash/history checks do not prove
authenticity or atomic remote policy-to-storage publication. Full records contain
privileged data; only event payloads are content-free. Durable worker storage,
leases/fencing, recovery, real action budget, approvals/retry/hooks and all full
Phase 7/G5/live/benchmark gates stay pending. Existing local live/Compose evidence
is separate and all eighteen isolation cases remain NOT_RUN. See
[scope and tests](../task-lifecycle.md).
