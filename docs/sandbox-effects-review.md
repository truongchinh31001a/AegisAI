# P4-08 durable fake-effect failure/recovery review

This review hardens the P4-07 **local synthetic effect reference**. No real backend,
Docker connection, submitted code, listener or new wire operation is introduced.
Admission/outcome schemas, capacities, execution-disabled flags and the 18 NOT_RUN
isolation scenarios are unchanged. See [P4-07 semantics](sandbox-effects.md).
P4-09 adds [a separate backend fence/outcome authority](sandbox-independent-backend.md)
for the fake subset. Counts and co-located implementation statements below describe
the historical P4-08 review; real backend and multi-process gates remain open.

```powershell
uv run pytest -q tests/integration/test_sandbox_effect_recovery.py
uv run python -m apps.sandbox_effects_smoke
```

## Reviewed failures and corrections

Baseline `826de9c`: 2,387 tests. Twelve new cases failed on that baseline. Three
more cases reproduced cancellation being replaced by an error during follow-up
review, before its fix. The full P4-08 cohort adds **38 cases**, including those 15
reproductions and 23 additional boundary/recovery assertions. Original P4-07 test
oracles and fixtures were preserved; the new file reuses its explicit local rig.
Local full suite: **2,425 passing tests**, Ruff lint/format and strict mypy
(100 source files) pass. These are offline functional results only.

| Reproduced gap | Current behavior |
| --- | --- |
| Backend swallows cancellation before fake apply | Gate checks pending cancellation on the consumer task; no late fake mutation |
| Backend swallows cancellation after fake apply | Persist the actual fake fact, propagate cancellation, never return successful completion |
| Backend swallows cancel then raises typed/unexpected/timeout error | Pending cancellation takes precedence over error normalization; preserve cancellation and no replay |
| Last synchronous authority/read path exceeds deadline | Recheck elapsed time after the final review; committed fact stays recorded but success is not published |
| Shape-valid completion/recovery returned without committing | Fenced read-back must equal the full returned terminal record; no uncommitted result is published |
| Recovery reply relabels the committed effect ID | Exact read-back rejects the misbound ID, even when owner/effect/state otherwise look valid |
| Older ownership restored alongside newer effect rows | Issued revision must exist in current ownership history; reject before takeover advances the fence |
| Issued state/fence differs from its ownership history entry | Reject cross-history inconsistency, including after prior takeover |
| START fake receipt exists without matching APPLIED CREATE evidence/resource | Validate the dependency when decoding, recovering and taking over, including DISPATCHING/UNKNOWN lost-ack states |

## Publication boundary

[EffectJournal.load_effect](../aegis/core/sandbox_effects.py) is an internal read
port. The [SQLite implementation](../apps/adapters/sandbox_effects_sqlite.py) checks
the current pinned session and exact current owner context, then decodes the
lease/effect record and its bounded evidence. It writes no admission, outcome or
event. This port is not authentication and is never exposed on the bridge wire.
Applications must still obtain authority from the bridge.

The [consumer](../aegis/sandbox/effects.py) now requires exact durable read-back
after completion and recovery, alongside its existing identity/policy/owner checks.
Comparison includes effect ID, consumer, issued session/snapshot, revision, state
and outcome. A valid model returned by a port is insufficient evidence of commit.
Read-back failure, lost read COMMIT acknowledgement, revoke/cancel or takeover
before publication denies the result; the persisted fact remains available to
authorized recovery. No write is replayed to make a response appear successful.

```mermaid
flowchart LR
    Effect[One admitted synthetic attempt] --> Fact[Fake backend receipt commit]
    Fact --> Outcome[Outcome plus event commit]
    Outcome --> Readback[Fenced exact terminal read-back]
    Readback --> Authority[Fresh authority / pending cancel / elapsed deadline]
    Authority --> Result[Publish internal synthetic result]
    Failure[Lost reply / read / rights / epoch] --> Recovery[Original token + current owner cleanup]
    Recovery --> Lookup[Read stored fake evidence; never resend effect]
    Lookup --> Readback
```

Run-only credentials can still complete their authorized fake operation without
cleanup scope. Recovery still needs current same-owner cleanup scope plus the
original matching token; rotated cleanup-only credentials may settle old facts
after takeover and run-grant revocation. No token is reconstructed, ownership
unsealed or resource adopted. APPLIED remains a synthetic fact, not permission to
dispatch or evidence of a real process. ABORTED only closes the local fake admission.

## Cancellation and deadlines

The consumer observes `Task.cancelling()` at authorization/mutation and final
publication, and before normalizing backend errors. Thus a port that catches
CancelledError while leaving cancellation pending cannot silently turn the call
into success or a provider/timeout failure. Repeated cancel still propagates;
best-effort accounting remains bound to the full original admission. An already
applied fake receipt is retained even when the caller receives cancellation.

This is a cooperative same-task guard, not containment of arbitrary Python code
that clears task state, skips the required gate or executes outside the ports.
Production cancellation/fencing must be enforced at the independently controlled
backend. Tests use scripted async ports, never a runner or submitted code.

The existing 1-second default/5-second ceiling and SQLite 0.1-second busy timeout
are unchanged. A synchronous reference call cannot be interrupted by the async
timer, but elapsed time is checked before releasing a result after the last sync
review. Tests advance the consumer's clock without sleeps for that boundary;
the P4-07 real outer-deadline test remains in the suite. These checks do not accept
OS execution deadlines, termination signals or process cleanup.

## History, restore and recovery matrix

Decoding now ties each issued ownership snapshot to its exact historical revision,
state and writer fence, with immutable origin/resource binding. A START receipt
also requires the corresponding APPLIED CREATE and the same resource. These checks
run during normal reads and inside takeover validation before the ownership fence
is advanced. Missing CREATE evidence is allowed for an unperformed/denied START,
which can still close ABORTED; it is refused when a START fake receipt exists.

| Recovery window | Additional offline evidence |
| --- | --- |
| START ADMITTED / DISPATCHING / fake receipt / outcome committed | Pinned reopen keeps CREATE fact, settles START as APPLIED or ABORTED and never repeats either effect |
| Lost begin commit acknowledgement | Persisted dispatch marker remains; poisoned connection requires explicit pinned reopen, then no-fact closure |
| Lost recovery commit acknowledgement | APPLIED/ABORTED survives reopen; repeated recovery returns the same terminal record |
| Lost read-back commit acknowledgement | Deny publication and retire connection; retained APPLIED is recovered without another fake apply |
| Revoke/cancel/storage failure/takeover during read-back | Deny result and retain the committed terminal record |
| Partially mismatched restore / dependency history | Reject before takeover; no automatic reset, repair, adoption or replay |

This detects the tested partial-restore inconsistencies. It is not detection of a
coherent rollback of the entire database, malicious rewriting of all authority,
authenticated backup restore or tamper-proof audit. Actual filesystem/process/
power-loss behavior and independent backend evidence still require separate work.

## Acceptance limits

Only the reviewed offline reference is accepted for continued development. The
runtime RPC v2, inert runner frame, receipt-only bridge wire, profile and all 18
isolation scenarios remain unchanged; runtime cases stay NOT_RUN. Full Phase 4,
FR-05/S05/G3 and E2E-06/AT-06 remain NOT ACCEPTED. Production auth/listener,
independent backend fencing/outcome lookup, real runner/cleanup/artifacts, vault/
adoption/restore and end-to-end supervisor restart are not supplied. No distributed
exactly-once, benchmark, coverage or remote CI result is inferred. Live BNPL/schema/
auth/SELECT-only credentials and live Ollama gates remain open.

See [test plan](test-plan.md), [Phase 4 matrix](phase-four-acceptance.md) and
[ADR 0008](adr/0008-durable-effect-recovery-review.md).
