# P4-05 authenticated launcher bridge and durable ownership design

P4-05 provides **design contracts, an execution-disabled intent planner, mock
authentication/observation ports and a local SQLite metadata reference**. It does
not provide an operational launcher service, real TLS/JWT verifier, Docker bridge,
effect dispatcher, runner or submitted-code execution. The P4-03/04 mock RPC remains
separate and is not advertised as an authenticated production endpoint.

P4-06 adds a separate [mock wire/consumer-boundary and recovery review](sandbox-bridge-review.md).
The P4-05 evidence below is historical; current publication and uncertain-storage
behavior include the P4-06 checks.
P4-07 adds [durable synthetic admissions/outcomes and fake backend fencing](sandbox-effects.md)
in an explicit new-file journal extension; this does not enable real dispatch.

```powershell
uv run python -m apps.sandbox_bridge_design
uv run pytest -q tests/contracts/test_sandbox_bridge_contracts.py tests/unit/test_sandbox_bridge_design.py tests/integration/test_sandbox_ownership_journal.py
```

The CLI generates ephemeral mock credentials and writes only temporary ownership
metadata. It commits CREATE_PENDING, closes/reopens the journal using its pinned
store ID, claims a newer writer fence, observes QUARANTINED and uses explicitly
synthetic settled-absence proof to record CLEANED. It reports execution disabled,
production_auth NOT_IMPLEMENTED, daemon_connected/code_executed false and isolation
NOT_RUN. This is local persistence/reference evidence, not runtime cleanup proof.

## Boundaries and target authenticated service

Core [bridge contracts](../aegis/core/sandbox_bridge.py) define identity, intent,
ownership record/event/session/observation and authenticator/policy/journal/observer
ports. [AuthenticatedBridgeDesign](../aegis/sandbox/bridge.py) depends only on those
ports; no HTTP, SQLite, TLS, infrastructure or application implementation enters
the domain. Apps supply [mock ports](../apps/adapters/sandbox_bridge_mock.py), the
[SQLite reference](../apps/adapters/sandbox_ownership_sqlite.py) and composition.
No API/worker/runtime wiring or permission to dispatch is added.

```mermaid
flowchart LR
    Demo[Explicit offline composition] --> Bridge[AuthenticatedBridgeDesign]
    Bridge --> Auth[Mandatory service-authentication port]
    Auth --> MockAuth[Opaque credential registry: synthetic only]
    Bridge --> Policy[Current service / tenant / exact approved plan pin]
    Bridge --> Journal[Core ownership journal port]
    Journal --> SQLite[Explicit local SQLite file: metadata / events / fence]
    Bridge --> Observer[Trusted observer port: mock facts only]
    Bridge --> Intent[Committed intent: execution disabled]
    Future[Future authenticated network bridge and effect consumer] -. unimplemented .-> Runtime[Real launcher / daemon]
```

The production design requires a verified workload/service identity at the bridge
front door, derived from a validated mTLS peer or short-lived token through an
established verifier. Validate the intended issuer/audience and validity interval,
bind the service to approved tenants/actions, and check authorization at each
operation. Do not trust forwarded identity headers, client Principal/scopes, a plan
hash or an ownership token as authentication. These requirements follow the
[OWASP REST security guidance](https://cheatsheetseries.owasp.org/cheatsheets/REST_Security_Cheat_Sheet.html);
certificate/issuer trust, key rotation, revocation, clock discipline and actual
front-door isolation still require implementation and deployment tests.

The real front door must select/verify the pinned backend generation and mint or
validate registered lease authority itself. This internal reference takes a lease
from trusted composition; it does not make caller-selected runtime/resource IDs
or a syntactically valid lease authoritative for a real backend.

The reference instead requires `BridgeAuthenticator` for every caller action.
`MockBridgeAuthenticator` maps only application-supplied opaque random credentials
to registered synthetic identities; it parses no JWT or client claims. Identity
contracts explicitly use synthetic evidence/issuer/audience and cannot claim real
mTLS verification. Constructors themselves do not authenticate. No secret is
hardcoded or loaded from the developer's environment.

`not_before <= trusted_server_now < expires_at` is checked with an application-owned
aware clock. `launcher:run` needs an exact approved `(service, tenant, plan checksum)`
grant under current policy version. The plan binds task/user/execution/snapshot and
request/profile pins, but production task authority and fresh source-ref checks
remain mandatory when an actual bridge is connected. There is no Admin bypass.

`launcher:cleanup` is separate, requires a currently authenticated service/tenant
matching the registered owner and a matching lease/token digest. Revoking a run
grant cannot enable start; a still-valid owner cleanup grant can reconcile its
existing obligation. Expired/revoked cleanup credentials cannot do so. Credential
rotation for the same authorized service is supported in the mock registry;
cross-service/tenant adoption is not. Observer callbacks are followed by fresh
identity/policy checks and revision/fence CAS before publishing a new state.

## Persistent ownership and write-before-effect intent

| Metadata | Meaning |
| --- | --- |
| Pinned store ID | Identifies the journal authority; reopen must explicitly supply it |
| Session fence | Monotonic journal writer generation, checked inside each transaction |
| Ownership | Service/tenant/user/task/execution/snapshot, lease/runtime instance and immutable plan/profile/request pins |
| Token digest | SHA-256 of the random ownership token; raw token and service credential are never persisted |
| Resource ID | Initially unknown; bound from a scoped trusted mock observation and never retargeted |
| Revision/state/seal | CAS revision, pending/known/quarantined/clean state and permanent command seal |
| Events | Bounded metadata transitions committed with each record update; not a tamper-proof production audit |

The journal has a unique tenant/execution key and lease ID. Records are not evicted;
completed executions cannot be reserved again under a new lease. Identity and
provenance are immutable, revisions advance exactly once per update, and a known
resource ID cannot change. Rows/default capacity are 32 (ceiling 128); events default
to 512 (ceiling 4096). Exhaustion fails closed rather than dropping evidence. A full
journal can also block cleanup-state recording; production capacity/retention and
operator recovery remain a separate gate.

| API/state step | Preconditions and result |
| --- | --- |
| prepare_create | Authenticate/authorize approved plan, bind lease, atomically insert CREATE_PENDING plus event, then return a disabled CREATE intent |
| confirm create | Same owner/revision/current run authority; observer must match store session, lease, runtime generation, plan, revision and settled CREATED resource |
| prepare_start | CREATED only, fresh run authority and expected revision; commit START_PENDING plus event before returning a disabled START intent |
| confirm start | Same checks and bound resource, settled RUNNING mock observation; unknown/mismatched facts quarantine |
| reconcile | Current owner cleanup authority; commit SEALED before observing; only matching ABSENT + creation_settled + no_descendants can record CLEANED |
| claim after restart/takeover | Atomically advance journal fence and quarantine every unresolved record with an event; all previous writers become stale |

SEALED/QUARANTINED records cannot prepare run effects or unseal; CLEANED is terminal.
No ack from a caller is accepted as observation. The observer is injected by the
application, defaults to UNKNOWN, and cannot be selected by request data. Invalid,
stale, foreign or unavailable proof remains unresolved/quarantined. Revocation
during observation cannot publish a clean/confirmed state. If persistence fails,
no intent is returned. A failed COMMIT acknowledgement may still mean metadata
committed: P4-06 retires the connection and requires explicit pinned reopen/status
inspection rather than assuming rollback or replaying an effect.

Intents carry the exact committed record/session/lease binding and always say
`execution=disabled`. They are not long-lived execution capabilities. A future
effect consumer must recheck the current fence, revision, authorization and source
rights immediately before dispatch, and the backend must enforce that fence.
Database commit cannot be atomic with Docker/remote effects: ambiguous create/start
outcomes require scoped reconciliation, never automatic replay or an exactly-once
claim. This task adds no effect consumer or backend action.

## SQLite reference and reopen behavior

The [Python sqlite3 interface](https://docs.python.org/3.12/library/sqlite3.html)
provides the local implementation; SQL is fixed and data uses bound parameters.
The store uses explicit `BEGIN IMMEDIATE`, rollback journal DELETE, foreign keys
and verified `synchronous=EXTRA`. Record changes, transition events and takeover
fence updates commit together. Tests exercise rollback via SQLite failures, not a
fake dictionary that discards writes on close.

Creation is explicit and exclusive. Missing/corrupt/wrong-version/wrong-store data
is never silently recreated; reopen requires a retained expected store ID and must
preserve persisted limits. Unsupported journal mode is refused rather than migrated
or silently switched. Closed/failed storage returns safe typed errors. Canonical
record checksums and indexed-field/store-ID validation detect the tested corruption
cases; they are not signatures or protection against an actor able to rewrite the
database and its authority metadata.

SQLite's [atomic commit description](https://www.sqlite.org/atomiccommit.html) and
[synchronous semantics](https://www.sqlite.org/pragma.html#pragma_synchronous)
depend on filesystem, locking and flush behavior. Current evidence covers normal
local reopen, CAS/fence interleavings, bounded capacity and injected transaction
errors. Power loss, fsync faults, network filesystems, disk-full/restore behavior,
process-kill crash recovery and distributed/production storage are **NOT RUN**.
The synchronous adapter is a reference; production async service I/O is not wired.

Only metadata is stored: no code, approved input bodies, service credentials or raw
ownership token. The holder must still present its original lease/token for mutation
through this reference API. P4-06 adds owner-only redacted status without that token.
Losing the secret requires a separately authorized recovery/vault
design; this implementation does not reconstruct it, adopt resources or grant a
new worker cross-owner authority. Backups, file ACLs, encryption/key management,
external store-ID pinning and authenticated recovery controls are not implemented.
Repr hiding is not a general log/JSON redaction system; internal intents/leases must
not be exposed as public diagnostics.

## Scope accepted for continued development

P4-05 adds 109 offline contract/unit/local-journal cases, including service/scope/
expiry/tenant/policy denial, credential rotation, fresh cleanup authority, observer
binding, late callback fencing, no replay, reopening all pending crash windows,
atomic audit failure/rollback, stale CAS, corrupt/missing foreign storage and no
credential/code persistence. See [test plan](test-plan.md).

Real mTLS/JWT/workload authentication, a listener/daemon bridge, durable backend
fences, command dispatch, actual resource observation/removal, recovery of lost
credentials or authority, production audit/retention and end-to-end supervisor/
launcher restart are **NOT IMPLEMENTED/NOT ACCEPTED**. The original 18 isolation
scenarios remain NOT_RUN, full Phase 4/FR-05/S05/G3 and E2E-06/AT-06 stay open, and
live BNPL/auth/read-only credential and Ollama gates are unchanged.
