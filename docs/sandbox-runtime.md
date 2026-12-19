# P4-03 restricted runtime transport and mock supervisor

P4-04 adds the [wire/frame review](sandbox-wire.md) and
[offline failure/recovery matrix](phase-four-acceptance.md). Current mock peers use
RPC v2 with required runtime generation and framed stage data; v1 is not accepted.
P4-05 separately supplies an [authenticated bridge and local metadata journal design](sandbox-bridge.md).
It is not wired to this mock RPC and does not authenticate a production endpoint.

P4-03 implements a launcher transport port, a bounded supervisor and an in-memory
launcher simulator over HTTPX MockTransport. **No Docker daemon, image, process,
container or submitted code is run.** This is a restricted launcher RPC protocol,
not a Docker Engine wire adapter or operational launcher service. P4-02's Docker
preview and disabled plans remain unchanged.

```powershell
uv run python -m apps.sandbox_runtime_smoke
uv run pytest -q tests/contracts/test_sandbox_runtime_transport.py tests/unit/test_sandbox_supervisor.py tests/integration/test_sandbox_runtime_pipeline.py
```

The smoke reports `backend=mock-launcher`, one mock create/start, confirmed **mock**
cleanup, `daemon_connected=false`, `code_executed=false`, isolation NOT_RUN and zero
executed isolation cases. Its output/statistics come from explicit synthetic scripts.

## Architecture and protocol

[`aegis.core.sandbox_runtime`](../aegis/core/sandbox_runtime.py) defines the lifecycle
port and validated leases, handles, readiness/inspection, input, observations,
collection, ownership, budget/config and terminal result contracts. Domain code
imports no HTTP, Docker, FastAPI or application implementation.

[`SandboxSupervisor`](../aegis/sandbox/supervisor.py) calls the injected port.
[`MockLauncherRuntimeClient`](../apps/adapters/sandbox_runtime.py) implements
`aegis-runtime-mock-v2`: POST JSON to fixed `/v1/runtime/{operation}` RPC endpoints.
Construction requires exactly an explicit `httpx.MockTransport`, a digest-qualified
synthetic image and matching profile/image metadata. There is no configurable URL,
real transport default, Docker socket, environment discovery or execution flag.
The `.invalid` base URL is never resolved because every call uses the injected mock.

[`MockSandboxLauncher`](../apps/adapters/sandbox_mock.py) is a finite synthetic RPC
handler. It regenerates/validates the fixed Docker **preview**, but creates only
in-memory records. Stage validates code/request hashes and approved input bytes,
then discards the body; it never parses or interprets Python. Raw Docker create
options/host paths are not accepted over this protocol. Plans remain marked
design-only/disabled and cannot enable real execution.

```mermaid
flowchart LR
    CLI[apps.sandbox_runtime_smoke: explicit mock composition] --> Supervisor[aegis.sandbox.SandboxSupervisor]
    Supervisor --> Policy[Injected current sandbox policy]
    Supervisor --> Inputs[Core MCPDataResolver: current rights and byte/hash checks]
    Supervisor --> Port[Core SandboxRuntimeTransport]
    Port --> Client[apps MockLauncherRuntimeClient]
    Client --> HTTP[HTTPX MockTransport only]
    HTTP --> Simulator[In-memory mock launcher / scripted samples]
    Simulator --> Preview[Regenerated P4-02 Docker preview: never dispatched]
    Supervisor --> Ledger[Bounded ownership / no replay / quarantine]
```

| Operation | Required result / invariant |
| --- | --- |
| preflight | Synthetic readiness; complete required controls and pinned profile/image digests |
| create | Exactly one attempt; full lease + plan binding; returned scoped opaque handle |
| inspect | Same handle/lease, CREATED state, same profile/image/required controls before staging |
| stage | Same handle acknowledgement; code and resolved JSON are inert, size/hash/request bound |
| start | One attempt after fresh task/ref checks; ambiguous start is never replayed |
| poll | Ordered sequence, RUNNING/EXITED/exit consistency, monotonic cumulative CPU/peaks, bounded output deltas |
| collect | Same handle; checked UTF-8 text artifact metadata, tenant/task, unique IDs/portable paths and quotas |
| signal | Only TERM/KILL on a verified owned handle; acknowledgement is not exit proof |
| remove | Owned non-running resource only; acknowledgement is not cleanup proof |
| reconcile | Seal lease against late create; authoritative mock state/ownership/descendant assertions |

Responses use an exact protocol/request-ID/operation/result envelope and strict models; redirects,
wrong content type, duplicate JSON keys, non-finite values, foreign scope and
oversized replies fail closed. Streams close on success/error/cancellation. Requests
and responses default to at most 6 MiB and 4 MiB (hard ceiling 8 MiB each); each RPC
has an independent default 1-second bound, ceiling 5 seconds. There are no retries.
HTTP/parse failures map to shared safe typed errors without response/private text.

## Authorization and data handling

The application supplies an authenticated Principal, policy, profile and resolver.
The existing pure planner validates request/descriptor scope and profile caps.
Missing resolver, invalid identity/spec/budget or duplicate completed execution ID
fails before resource dispatch. Initial policy denial has zero transport calls.
Mock/server metadata and an ownership token do not implement authentication.

Sandbox authorization revisions are checked around every execution await and
before release. A changed revision rejects even revoke/regrant. Every input ref is
resolved and checked against its original descriptor/canonical UTF-8 size/SHA:
before create, before stage, before start, before cleanup after collection and again
after cleanup before publication. This avoids treating staged/saved input or a
candidate result as continuing authority. The integration tests use the actual P3
synthetic gateway, not a resolver that merely echoes the requested identity.

These are per-use checks, not an atomic multi-resource transaction or automatic
identity refresh. Cleanup uses already registered ownership even after policy
revocation, so denying result access cannot strand an owned resource. No failure,
timeout, denial or unconfirmed cleanup publishes stdout/stderr/artifacts. Actual
artifact filesystem collection/download authorization and redaction remain future.

## Deadlines, quota checks and cancellation

`RuntimeTaskBudget.remaining_seconds` is an explicit application-supplied remaining
time (at most 180 seconds), not a fresh task budget grant. Before any dispatch the
supervisor requires enough time for the full requested execution (at most 30s),
profile kill grace (at most 2s) and cleanup allowance (at most 5s). It fails rather
than extending the outer deadline. There is no integration with task cost/token/
call reservations or the durable worker yet.

One absolute execution deadline covers preflight, input resolution, create,
inspection, staging, start, poll and collection; it is not reset at each RPC.
Successful publication, including cleanup and final permission checks, must still
fit that original deadline. A synchronous elapsed-time check catches late return
when the event loop has been delayed. All bounds remain cooperative asyncio
bounds: injected ports must respect cancellation and must not launch detached I/O.
There is no claim of an OS-enforced wall-clock deadline or process kill here.

Polling is capped (128 default, 1024 ceiling) with a positive interval. Sequence and
cumulative-resource regressions fail verification. Synthetic aggregate CPU, memory
and PID observations are compared with declared limits. stdout/stderr are counted
across polls in UTF-8 bytes; overflow truncates the retained buffer, fails the run
and publishes no output/artifacts. Artifact count/per-item/total-byte limits and
checksums/scopes are checked before publication. These are decisions on mock
observations, not measured cgroups, streaming OS enforcement or safe tar extraction.

Caller cancellation propagates as `asyncio.CancelledError` **after** bounded owned
cleanup. A shielded cleanup task survives repeated caller cancellation, with its
own absolute bound inside remaining outer time. The task is awaited before return;
no cleanup coroutine is deliberately detached. If cleanup times out or cannot be
confirmed, cancellation still propagates and the ownership record remains quarantined.

## Ownership, ambiguity and quarantine

Reserve a local record before create. After preflight, a random lease ID/token binds
the entire plan checksum and required launcher instance; opaque resource IDs are
never accepted independently. Mark create as
attempted **before** awaiting its response. A disconnect/cancel before the response
can still leave a resource; cleanup reconciles by lease rather than retrying create
or guessing a container ID. Foreign/mismatched handles cannot select a cleanup target.

Reconciliation must atomically **seal creation** for the lease. `ABSENT` alone is
insufficient: a resource may not have appeared yet. The mock retains a tombstone,
rejects a late create and asserts `creation_settled=true`. Unknown/unsettled ownership
or a failed barrier quarantines capacity. A future real server must implement this
barrier and durable registration/reconciliation; simply echoing labels is unsafe.

For a running/uncleared owned tree, request TERM, wait within grace, then KILL if
necessary. Check stopped/no-descendant state, remove, then reconcile again.
Only `ABSENT` + `no_descendants=true` + `creation_settled=true` releases the slot.
An ack-only remove/kill, orphan indication, timeout, disconnect or foreign receipt
cannot convert a candidate into success. The result becomes QUARANTINED (or caller
cancellation propagates); unpublished artifacts/output are discarded.

The single-event-loop registry has at most 32 records by default (ceiling 128),
1 concurrent slot (ceiling 8) and 64 metadata events (ceiling 256). Quarantined
records occupy slots; completed IDs stay recorded and cannot replay. There is no
eviction, retry, automatic unquarantine or resume. The mock server also bounds its
scripts, resources/tombstones and event history; bodies/tokens are not retained in
event logs. Ownership metadata needed for cleanup stays private in memory. This is
not durable audit/retention, recovery across restart, secret zeroization or a public
grant/management service. Exhaustion stops further work.

## Offline evidence and remaining gates

P4-03 adds 147 contract/unit/synthetic pipeline cases: lifecycle ordering, malformed
and bounded replies/closed streams, ambiguous create/start, per-stage deadlines and
cancellation, repeated cancellation in cleanup, TERM/KILL escalation, ownership and
late-create fences, ack-only cleanup/orphans, no replay/capacity exhaustion, quotas,
source/grant revocation and publication after cleanup. See [test plan](test-plan.md).

Real launcher authentication, Docker Engine adapter/server, built image/runner,
actual runner stream/framing attachment, inspect/cgroup sampling, host/container isolation,
process-tree killing, safe filesystem artifact extraction, durable ownership/audit/
quarantine recovery and task budget integration remain unimplemented/unreviewed.
The [18-case isolation inventory](../infra/sandbox/isolation-environment.v1.json)
is unchanged: **all NOT_RUN**. FR-05/S05/G3 and E2E-06/AT-06 are NOT ACCEPTED.
Live BNPL/auth/read-only credentials and live Ollama gates remain open.
