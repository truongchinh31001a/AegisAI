# ADR 0011 — Local interprocess bootstrap coordination for the fake backend

Status: Accepted for the P4-11 local synthetic reference; production gates remain open.

## Context

P4-09/10 serialize backend quiesce→ownership claim→backend activate only within one
process. Separate processes can interleave these cross-file steps. Backend fencing
remains necessary but cannot make that sequence atomic. The selected P4-11 scope
is an interprocess coordinator without real runtime execution.

## Decision

Use a third explicitly provisioned/pinned local SQLite file C. Hold one
`BEGIN IMMEDIATE` writer transaction across B→A→B, checking the retained transaction
and immutable pins at step boundaries; release using ROLLBACK before publishing
the composition. Wait for acquisition is bounded; no retries, TTL or lock theft.
Process exit releases local OS locking; recovery always performs a new complete
backend-first bootstrap. C stores only its own ID/version and A/B pins.

Keep the implementation and concrete composition in apps. A/B expose read-only
identity properties; domain contracts, backend/journal schemas and wire stay
unchanged. Explicit `coordinator=` selects this path; a failed coordinator never
falls back to the legacy single-process lock. The old path remains for existing
single-process offline callers. The smoke uses the coordinated path.

Require all local participants to share the same retained C file/pins and to open
their own handles. Refuse inherited process handles/reentrant holds; retire
ambiguous acquisition/release connections. Lost release acknowledgement suppresses
the response, not committed A/B facts. Preserve cancellation and keep fresh backend
service authorization independent of this bootstrap mutex.

## Consequences

Local competing processes cannot enter the cooperating bootstrap sequence together.
Fixed trusted metadata helpers test contention, paused bootstrap and normal/abrupt
helper exit without daemon calls or submitted sandbox code. No claim is made for
other hosts/filesystems, real sandbox cleanup, process-tree isolation or power loss.

This is a mutex, not a production leader/TTL lease or a cross-store transaction.
Mixing files or bypassing the optional coordinator invalidates serialization;
provisioning/retention is an application responsibility. Distributed coordination,
hostile file replacement/rollback resistance, production auth and real backend/
runtime acceptance remain separate gates. See [design and recovery matrix](../sandbox-coordinator.md).
