# ADR 0010 — Independent backend publication and contradiction-safe recovery

Status: Accepted for P4-10 offline review; real runtime/multi-process gates remain open.

## Context

P4-09 separates backend authority from the ownership journal. Review reproduced
post-COMMIT stale replies, activation with corrupted evidence, missing backend
authority being recreated from terminal journal metadata and misbound ack/lookup
contexts. A committed fact and permission to publish it are separate decisions.

## Decision

Read back backend replies after commit, verify the native fence after the final
read COMMIT and recheck current caller authority. Verify bootstrap fences before
release and validate all backend evidence before activation. Preserve committed
facts if publication is denied; no automatic retry or rollback inference.

Look up the backend before recovery close. Known terminal journal records require
the same terminal backend fact; UNKNOWN/pending/conflicting evidence must not be
rewritten or recreated. Keep close/tombstone recovery for matching pending work.
Enforce the terminal restriction inside backend close as well, so direct port calls
cannot bypass consumer routing or turn journal assertions into backend authority.
Bind acknowledgement and lookup to complete owner/lease/provenance context before
mutations or publication.

Keep schemas, capacities, wire operations and disabled execution unchanged. All
backend checks remain independent of the ownership journal. Concrete persistence
stays in apps and consumer validation/orchestration stays in aegis.

## Consequences

The tested commit/reply and contradiction windows fail closed while valid pending
and terminal recovery remain compatible. These checks do not provide atomic auth/
two-store publication, multi-process coordinator leases, hostile storage/rollback
resistance, real backend controls, runtime execution or actual crash/isolation proof.
See [review, evidence and recovery decisions](../sandbox-independent-recovery.md).
