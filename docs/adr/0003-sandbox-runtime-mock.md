# ADR 0003 — Restricted mock runtime transport and ownership supervision

Status: Accepted for the P4-03 offline foundation; real runtime/isolation gates open.

## Context

P4-02 defines a restricted launcher between the control plane and Docker. P4-03
authorizes transport/supervisor implementation and mock lifecycle tests, with no
daemon connection or submitted code execution. Ambiguous create/start and cancelled
cleanup must not lead to replay, unsafe resource deletion or false success.

## Decision

Put lifecycle contracts in core and orchestration in `aegis.sandbox`. Implement a
restricted RPC adapter only in `apps`, requiring explicit HTTPX MockTransport with
no live endpoint/default/environment fallback. Do not expose raw Docker options.
An in-memory server regenerates the existing Docker preview but never dispatches
it. Evidence types explicitly say synthetic-mock; disabled design plans stay disabled.

Bind plan, random lease/token and resource identity. Reserve before create and mark
the attempt before await. Reconcile ambiguous outcomes by lease without retry.
Reconciliation seals the lease against late create; absence without a settled
creation barrier cannot release capacity. Only confirmed absent/no-descendant state
after removal is clean. Otherwise quarantine the record and slot, including when
cancellation propagates. Foreign handles/labels alone cannot grant cleanup rights.

Use one absolute execution deadline and reserve grace/cleanup inside the outer
remaining task time. Await bounded shielded cleanup through repeated cancellation;
never detach it. Recheck policy/refs at use and after cleanup before publication.
Quota/output/candidate failures publish no data. Keep bounded records with no replay
or eviction; ownership/audit persistence and unquarantine need a later design.

## Consequences

Lifecycle races and fail-closed behavior are reproducible offline. Tests demonstrate
behavior of the actual supervisor/client against synthetic RPC and P3 data refs.
They do not demonstrate real process/container cleanup, cgroup enforcement, isolation,
authentication or durable crash recovery. A production bridge must implement the
same ownership/barrier guarantees with real evidence before live acceptance.

See [runtime semantics and open gates](../sandbox-runtime.md).
