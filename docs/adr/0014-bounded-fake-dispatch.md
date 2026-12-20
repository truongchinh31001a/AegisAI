# ADR 0014 — Local reservation and bounded synthetic dispatch/fallback

Status: Accepted for P5-03 fake-only foundation; real/distributed gates pending.

## Context

P5-02 selects metadata but neither reserves nor dispatches. GAT-06 requires budget
before every attempt, current permission and no forbidden/unbounded fallback. Real
provider price/token bounds, shared durable task state and source auth are pending.

## Decision

Keep routing estimates separate from trusted synthetic per-call reservation bounds.
Add explicit task scope/caps, reservation states, fake binding/result and dispatch
policy in core; implement a bounded local ledger and dispatcher in gateway. Apps
provides only a single-attempt wrapper around FakeLLMProvider and explicit smoke.
Do not alter the real Ollama/default LLM composition or P1-06 harness ledger.

Require routing:dispatch plus allow_fake_dispatch (default false), in addition to
current routing/target/data permissions. Bind actual input messages/output settings;
select only remaining affordable fake bindings. Atomically reserve under the live
ledger revision before call entry, then recheck authority/binding/time/cancellation.
Never refund accepted work. Settle known usage; retain unknown bounds and unknown
measurements. Invalid/over-bound reports block future ledger use and successful
publication, including other in-flight callers sharing the scoped task.

Permit only explicit transient timeout/unavailable fallback, with a fresh route,
new reservation and target not already tried; default two attempts, at most four.
Use a shared task deadline, per-attempt timeout plus post-call time/expiry checks.
Propagate cancellation and account late/failed/revoked completions before withholding
their output. Reject hidden retry traces. Keep errors/history free of bodies and
secrets. A structured response action remains an unexecuted proposal.

## Consequences

Cooperating local calls cannot double-spend held budget; stale reservations fail
conservatively. Charged capacity is distinct from nullable reported usage. Ledger
scope and 128-slot history remain in memory; caller owns global task lifecycle.
This does not establish durable cancellation, distributed reservations/recovery,
exactly-once calls or an atomic policy-to-provider transaction.

Single-attempt fake-port declarations and input/token/data classification bounds
remain trusted application assumptions. They do not attest real endpoints,
measure real prices, guarantee real usage or sandbox noncooperative code. All
real provider/auth/runtime and measured G4 acceptance remains pending. See
[design, accounting and recovery limits](../fake-dispatch.md).
