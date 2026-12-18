# Sandbox foundation P4-01

P4-02 separately adds a [launcher/profile and isolation-environment design](sandbox-launcher.md).
It has no runtime transport; this fake's execution behavior is unchanged.
P4-03 separately adds a [mock runtime transport and supervisor](sandbox-runtime.md).
This scripted fake remains unchanged; no real code execution is implemented.

P4-01 implements **contracts and a bounded scripted fake**, not Python execution.
`ExecutionSpec.code` is opaque UTF-8 text: it is never parsed, compiled, evaluated,
executed, sent to a subprocess or written to disk. Results come only from trusted
application-supplied fixtures. Even syntactically invalid Python receives the same
scripted result. The smoke's `6` is fixture data, not a calculated answer.

```powershell
uv run python -m apps.sandbox_smoke
uv run pytest -q tests/contracts/test_sandbox_contracts.py tests/unit/test_sandbox.py tests/integration/test_sandbox_smoke.py
```

No server, model, database, Docker, network or credentials are needed. The CLI runs
trusted application code to demonstrate the fake; it never runs the submitted code.

## Ports and composition

[`aegis.core.sandbox`](../aegis/core/sandbox.py) defines `ExecutionSpec`,
`SandboxLimits`, `ExecutionArtifact`, `ExecutionResult`, `SandboxAuthorization`,
`SandboxPolicy` and `SandboxExecutor`. The async port is
`run(spec, approved_input_refs, principal) -> ExecutionResult`. Applications supply
an authenticated `Principal`; internal constructors do not establish identity.
Core depends only on shared contracts/Pydantic/stdlib, with no web or runtime SDK.

[`FakeSandboxExecutor`](../aegis/sandbox/fake.py) consumes one `FakeExecution` per
dispatch. [`apps.sandbox_smoke`](../apps/sandbox_smoke.py) is an explicit composition
root. No API, worker, RUN_CODE harness action, task budget, retries, resume,
production policy engine or durable execution state is connected.

Current approved inputs are at most 16 **MCP JSON data-ref descriptors**, through
the existing core `MCPDataResolver` port. The fake imports no gateway/storage
implementation. This reuses P3's point-of-use authorization without adding arbitrary
URLs, filesystem paths, raw blobs or new bearer capabilities. RAG/artifact inputs
and an actual runtime materialization/mount protocol remain future work.

```mermaid
flowchart LR
    App[Explicit offline composition] --> Fake[Bounded FakeSandboxExecutor]
    Fake --> Policy[Injected SandboxPolicy: task / tenant / snapshot / revision]
    Fake --> Resolver[Injected core MCPDataResolver]
    Resolver --> Gateway[Authorized synthetic gateway in integration tests]
    Fake --> Script[Trusted finite fixtures / simulated resource observations]
    Fake --> Result[Scoped in-memory result / checksummed text artifacts]
    Future[Future harness / worker] -. unwired .-> Fake
```

## Authorization and input integrity

`FakeSandboxPolicy` denies by default. Both Analyst and Admin need `sandbox:run`
and an exact tenant/user/task/snapshot grant; Viewer is denied. Principal, spec and
current configured policy versions must match. Admin has no cross-tenant bypass.
Its maximum 256 grants and `replace_grants` hook are trusted local configuration,
not a public grant-management API or proof of production authentication.

Before body access, ref tenant/snapshot/policy must match the execution. Duplicate
IDs and a missing resolver are invalid configuration/input. Declared aggregate
input bytes and code bytes are checked before resolution or dispatch. Every ref is
resolved using the current principal; returned metadata, canonical UTF-8 JSON byte
length and SHA-256 must match. There is no saved-body cache or automatic tool replay.

Sandbox authorization is fenced before/after resolver awaits, after scripted delay
and before return. Revocation followed by regrant still changes its revision and
rejects an in-flight run. All input refs are resolved again before publication so
current original MCP grants are checked, including changes during the fake delay.
These are per-use checks, not an atomic cross-resource policy transaction. The
composition root remains responsible for fresh identity and a cancellation-aware,
bounded resolver. Previously returned results confer no future artifact access.

## Limits and outcomes

| Limit | Default | Hard ceiling / behavior |
| --- | --- | --- |
| Deadline | 30 seconds | Positive, at most 30; one cooperative asyncio deadline covers resolution, fake delay and final checks |
| Code / total input | 16 KiB / 1 MiB | 64 KiB / 4 MiB; UTF-8 bytes, before dispatch |
| stdout / stderr | 16 KiB each | 64 KiB each; trim at UTF-8 boundaries; overflow fails with reason, never succeeds |
| Artifacts | 4, 256 KiB each, 1 MiB total | 16, 1 MiB each, 4 MiB total; fake text fixtures also have a 65,536-character cap |
| CPU / RAM / PIDs | 10 CPU seconds / 256 MiB / 4 | Declared maxima 30 seconds / 512 MiB / 16; **synthetic observations only** |
| Concurrent runs | 1 | Maximum 8, fail fast with `BUDGET_EXCEEDED`; no queue |
| Script / events | 32 steps / 32 events | Maximum 128 each; script text/path bytes default 1 MiB, ceiling 8 MiB; oldest events evicted |

Script delay is at most 60 seconds and always subject to the execution deadline.
Checks include exact quota boundaries and aggregate artifact size. CPU/RAM/PID
values are explicitly named `simulated_*`; they are never reported as measured
usage, cost or benchmarks. No OS quota, process tree kill or kill grace is implemented.
One executor instance belongs to one event loop; it is not a cross-thread service.

| Outcome | Result / exception |
| --- | --- |
| Scripted success | `SUCCEEDED/COMPLETED`, exit 0, bounded output and artifacts |
| Scripted nonzero exit | `FAILED/NONZERO_EXIT`, synthetic exit 1, safe `INTERNAL_ERROR`, no artifacts |
| Scripted or unexpected executor failure | `FAILED/EXECUTOR_ERROR`, no claimed exit code, no exception details/artifacts |
| Deadline | `TIMED_OUT/DEADLINE`, `TIMEOUT`, no exit/output/artifacts |
| Quota | `LIMIT_EXCEEDED`, specific `*_LIMIT`, `BUDGET_EXCEEDED`, no artifacts or claimed exit code |
| Cancellation | Propagate `asyncio.CancelledError`; record `CANCELLED`, release slot, no result/retry |
| Invalid, denied, corrupt or unavailable input | Safe shared typed exceptions; no partial result; exhausted script raises `PROVIDER_UNAVAILABLE` |

Shared typed resolver errors propagate unchanged (including `OperationTimeoutError`);
an actual asyncio deadline or raw `TimeoutError` becomes the timeout result above.
No failure refunds a consumed script step or silently consumes another. Errors
before dispatch leave the script untouched. Each acquired slot is released in a
synchronous `finally`, including cancellation during initial/final resolution.
A resolver that blocks the event loop cannot be preempted by asyncio; the fake also
checks elapsed time before returning, but does not claim a hard OS wall-clock bound.

## Artifacts, provenance and cleanup

Fake artifacts are in-memory UTF-8 text with checked byte size/checksum and shared
`Artifact` tenant/task metadata. Logical relative names reject traversal, absolute
paths, drive/UNC/backslash syntax, empty segments, reserved Windows names and
case-insensitive collisions. No file or symlink is created, followed or resolved.
The result's request checksum binds the full spec (including code/limits) and input
descriptors. Hashes are integrity/provenance metadata, not signatures or authority.

Failed, timed-out, quota-exceeded and cancelled runs publish no artifacts. Only
bounded stdout/stderr may accompany a scripted failure/quota result; they are
explicit data, excluded from repr, and are **not** a secret/PII-redaction mechanism.
The bounded event ledger contains execution ID/outcome/error code only. It is
ephemeral test instrumentation, not a durable audit trail or task state store.

Cleanup currently means releasing in-memory run capacity and discarding unpublished
local values. There are no owned containers, processes, temp files or persistent
inputs to clean up; Python memory is not securely zeroized. Returned text artifacts
are not registered, downloadable or durable. Real cleanup/retention, artifact
publication authorization and path/symlink isolation require the real runtime.

## Test-plan mapping and open gates

| Case | P4-01 evidence | Remaining acceptance |
| --- | --- | --- |
| SBX-01 | Scoped result, byte/hash/provenance contracts; independent scripted output | Actual Python calculation, runtime workspace and verifier |
| SBX-02 | Async fake delay times out; no artifact/slot leak | Infinite loop, forks, kill grace and no orphan on real runtime: **NOT RUN** |
| SBX-03 | Code/input/output/artifact caps, truncation, simulated CPU/RAM/PID decisions | Actual cgroups/resource exhaustion/host stability: **NOT RUN** |
| SBX-04 | Network requested in spec is rejected; code stays inert | Network/secrets/rootfs/socket/non-root/caps/seccomp/mount tests: **NOT RUN** |
| SBX-05 | Portable logical name validation; current ref rights/integrity checks | Actual symlink/mount/filesystem escape probes: **NOT RUN** |
| SBX-06 | Success/failure/timeout/cancel release fake capacity, no failed artifacts | Real process/container/temp cleanup and retention: **NOT RUN** |

Full FR-05/S05/G3 and E2E-06/AT-06 are **NOT ACCEPTED**. Real launcher/isolation,
authentication, production policy/audit, task budget/approval, runtime credentials,
durability and artifact-download authorization are unimplemented/unreviewed.
Live BNPL/auth/read-only credential gates remain open as documented in the
[Phase 3 matrix](phase-three-acceptance.md). Live Ollama remains deferred.
