# ADR 0005 — Authenticated bridge and persistent ownership intent design

Status: Accepted for P4-05 design/reference tests; production authentication,
durable runtime effects and isolation acceptance remain open.

## Context

P4-04 rejects missing generation/correlation and quarantines lost in-memory
ownership, but has no authenticated bridge or durable recovery authority. P4-05
authorizes their design/tests without connecting a daemon or executing submitted code.

## Decision

Use mandatory service-authenticator, current policy, ownership-journal and trusted
observer ports. Keep concrete storage/authentication out of `aegis`. Target verified
mTLS/workload identity and established short-lived-token verification for production;
implement only an explicit synthetic credential registry now. Identity headers,
plans, role claims and lease tokens cannot authenticate or choose a tenant.

Separate run and owner cleanup authority. Bind approved plan metadata and service/
tenant identity into immutable ownership. Persist create/start intent plus event
before any future effect; returned intents remain execution-disabled. Require
scoped settled observations to confirm known state or cleanup, recheck authority
after callbacks, and seal before reconciliation. No caller-provided cleanup proof.

Provide an explicit-file SQLite metadata reference using transactional revision CAS,
pinned store identity, monotonic writer fencing and atomic events. New trusted
bootstrap claims quarantine unresolved records and fence old writers. Do not
silently recreate missing authority, evict execution records or expand stored caps.
Persist token digests and immutable pins, never code, datasets or raw credentials.

There is no effect dispatcher. A real bridge must recheck/enforce fences at the
backend and implement write/remote-effect ambiguity, idempotency and authorized
reconciliation. A database transaction alone cannot guarantee exactly-once runtime
effects, stop an old process or recover missing authority/credentials.

## Consequences

Auth/ownership state transitions, local reopen and rollback are reviewable offline.
Real TLS/JWT/IAM, daemon protocol, process/power-loss/storage faults, secret vault,
distributed ownership, production audit and simultaneous runtime restart remain
unimplemented/unrun. The existing mock runtime wire and isolation profile remain
unchanged; no production endpoint or execution flag is added.

See [design, state machine and evidence](../sandbox-bridge.md).
