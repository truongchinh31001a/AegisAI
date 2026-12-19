# P4-02 launcher/profile and isolation test design

P4-03 implements the [restricted transport/supervisor subset through mocks](sandbox-runtime.md).
This page retains the P4-02 design; its real-runtime requirements remain open.
P4-04 reviews [wire and inert framing](sandbox-wire.md); actual stdin/process delivery
and real isolation remain unimplemented/unrun.

This delivers a **design-only planner, Docker configuration preview and versioned
test-environment bundle**. It does not deliver a real SandboxExecutor, container
runner, Docker client, daemon/socket connection, image build/pull or executable
isolation tests. Submitted code remains inert. The P4-01 fake is unchanged.

```powershell
uv run python -m apps.sandbox_design
uv run pytest -q tests/contracts/test_sandbox_launcher_contracts.py tests/unit/test_sandbox_planning.py tests/integration/test_sandbox_design_bundle.py
```

The CLI reports `execution=disabled`, `runtime=NOT_IMPLEMENTED`, `isolation=NOT_RUN`,
18 **planned** cases and zero executed isolation cases. The checked-in image is null;
no invented image digest is presented as an available image. Tests use clearly
synthetic `.invalid` image references and mock metadata; nothing is pulled.

## Boundaries and interface

[`aegis.core.sandbox_launcher`](../aegis/core/sandbox_launcher.py) defines
`SandboxLaunchProfile`, `SandboxLaunchScope`, `SandboxLaunchPlan` and the synchronous
`SandboxLaunchPlanner.plan(spec, refs, principal)` port. No transport/SDK imports
enter core. [`SandboxPlanner`](../aegis/sandbox/planning.py) checks trusted local
policy, input-descriptor scope and declared budgets, then returns metadata and hashes.
Code/input bodies are neither retained in the plan nor resolved, staged or mounted.

[`apps.adapters.sandbox_docker`](../apps/adapters/sandbox_docker.py) translates that
intent into a **fresh review-only** Docker Engine API 1.47 body, using a configured
digest-qualified image and synthetic mock image metadata. It accepts no arbitrary
Docker options, endpoints, environment, host paths, shell command or transport.
Missing image raises safe `PROVIDER_UNAVAILABLE`; mismatched image/profile, image
volumes or environment outside the exact allowlist raise `VERIFICATION_FAILED`.
API version/platform are explicit preview metadata; a future client must select
that API revision and the `linux/amd64` create query, not negotiate silently.

A plan and its policy revision are **not** an execution capability or proof of
current MCP access. Planning checks ref tenant/snapshot/policy but performs no body
read or integrity verification. A future launcher must authenticate its caller,
re-authorize task/refs and verify materialized bytes immediately before use and
publication. Raw create bodies must never become a public launcher input. A
caller-mutated preview cannot be dispatched: this code has no dispatch method.

```mermaid
flowchart LR
    Root[Explicit offline composition] --> Planner[aegis.sandbox.SandboxPlanner]
    Planner --> Policy[Injected scoped policy]
    Planner --> Plan[Disabled metadata-only launch plan / request and profile hashes]
    Profile[Versioned profile: image unset] --> Render[apps Docker preview renderer]
    Plan --> Render
    Mock[Mock image metadata: no extra env / volumes] --> Render
    Render --> Preview[Review JSON only: no daemon call]
    Bundle[Isolation environment and 18 scenario designs] --> Report[NOT_RUN / zero executions]
    Future[Future restricted launcher] -. NOT IMPLEMENTED .-> Runtime[Dedicated isolated runtime]
```

See [ADR 0002](adr/0002-sandbox-launcher.md) for the design decisions.

## Versioned starting profile

[`infra/sandbox/profile.v1.json`](../infra/sandbox/profile.v1.json) is validated by
the same models used by the planner. Core profile checks reject undeclared options;
hashes bind normalized values rather than platform line endings. No defaults are
inferred from the developer's environment or Docker configuration.

| Concern | Planned configuration / responsibility |
| --- | --- |
| Identity | Explicit non-root UID/GID 10001:10001; container user does not authenticate a tenant |
| Root and capabilities | Read-only root; drop ALL capabilities; no privileged mode; no-new-privileges |
| Network | NetworkDisabled + none; no published ports; loopback is not an external-network guarantee |
| Namespaces | Private PID default, IPC and cgroup namespaces; no host PID/UTS/userns override |
| Mounts/devices | No bind mounts, volumes-from, devices or GPU requests; reject image-declared volumes |
| Scratch | `/workspace` 8 MiB and `/tmp` 8 MiB tmpfs, nosuid/nodev/noexec, mode 0700, explicit UID/GID; shm 1 MiB |
| Memory | Default 256 MiB hard memory; MemorySwap equals memory to request no swap; OOM killer stays enabled |
| CPU/PIDs | 500 millicpu rate; 10 whole CPU seconds per-process RLIMIT; 4 PIDs including init/runner/children |
| Files/logs | nofile 64, core dumps 0; no persistent daemon log; attached output must be drained with independent byte caps |
| Input/output | P4-01 byte/count caps retained; stdin framing and runner-side bounded I/O are future work |
| Lifetime | Execution deadline at most 30 seconds, then at most 2 seconds terminate grace, at most 5 seconds cleanup/reconciliation |
| Restart/remove | No restart/retry; explicit remove after evidence collection, not AutoRemove; cleanup must be confirmed |

These are planned settings, not observed enforcement. Docker's [resource-constraint
semantics](https://docs.docker.com/engine/containers/resource_constraints/) distinguish
CPU rate, memory and swap controls. Per-process RLIMIT_CPU is not aggregate task
CPU accounting; a future launcher must also monitor the owned cgroup's CPU usage.
It must fail closed when controllers, swap limits or rootless resource delegation
are unavailable. The profile requires whole CPU seconds and at least 64 MiB memory;
unsupported smaller/fractional requests are rejected, never rounded up. The fake
continues to support its existing synthetic limits.

The renderer leaves seccomp at the runtime default and never supplies an
unconfined override. [Docker's default seccomp policy](https://docs.docker.com/engine/security/seccomp/)
is a starting restriction; future preflight must record the active filter and pin
its effective revision. Setting a field or inheriting a default is not proof that
seccomp, namespaces, cgroups or no-new-privileges actually work.

Image metadata matters: an empty request `Env`/`Volumes` alone does not establish a
clean image. The future image/runner must be built, reviewed and inspected; inherited
environment must match the exact allowlist, volumes must be absent, healthchecks
disabled, and the runner entrypoint must exist. No image/runner exists in this task.
The renderer overrides entrypoint/Cmd, explicitly supplies benign environment and
disables healthchecks. Secrets, proxy settings and cloud/DB credentials are forbidden.
The [pinned API reference](https://docs.docker.com/reference/api/engine/version/v1.47/)
defines the preview field names, not runtime acceptance.

## Proposed restricted launcher lifecycle — unimplemented

1. Authenticate the control-plane caller; reserve a concurrency slot and remaining
   task budget. Fresh policy and input-ref authorization are mandatory. Reserve
   termination/cleanup time inside the task's remaining deadline; never extend it.
2. Verify pinned Engine/kernel/runtime/image and required effective isolation
   settings. Require rootless user namespaces, delegated cgroup v2 controllers,
   active seccomp and a disposable isolated VM. Do not fall back to privileged mode.
3. Create only the fixed profile. Persist an application-owned container-ID/nonce
   association and inspect actual settings before start. A plan hash/label alone
   is not sufficient ownership or permission. Do not retry ambiguous create calls.
4. Recheck rights and stream a bounded framed code/approved-JSON input envelope
   to a fixed runner over stdin. No host paths, Docker socket or secrets enter it.
   The framing protocol, runner and staging implementation remain future work.
5. Start once; supervise output, cgroup CPU/RAM/PIDs and an external monotonic
   deadline. The 30-second budget includes creation, input delivery, execution and
   collection; it is never reset per stage. Artifact/output quotas need supervisor
   enforcement; Docker create options alone do not enforce them.
6. On timeout/cancel/failure, suppress artifacts, terminate the owned process tree,
   allow up to 2 seconds grace and hard-kill as needed. Cancellation must not abandon
   create/start ambiguity or interrupt bounded cleanup; do not replay execution.
7. Collect bounded evidence and only regular, authorized workspace artifacts with
   race-safe no-follow/path checks. Recheck policy/refs before publication. Confirm
   container removal and no owned descendant/cgroup resources within 5 seconds.
8. If cleanup cannot be confirmed, quarantine the slot/resources and fail closed;
   record a durable reconciliation obligation. Never report clean completion or
   reuse capacity based only on an API acknowledgement. Recovery/retention are not
   implemented by this design bundle.

At P4-02 only planning/configuration invariants were tested. P4-03 now exercises
create/start/timeout/cancellation/cleanup via a restricted HTTP mock; none of these
transitions has been verified on a real daemon, process tree or container.

## Isolation test environment and evidence

[`isolation-environment.v1.json`](../infra/sandbox/isolation-environment.v1.json)
declares a **dedicated disposable Linux VM**, a rootless Engine with delegated
cgroup v2 CPU/memory/PID/swap controllers, synthetic identities/data and local
canaries. No developer-home shares, production credentials or public network are
permitted. Only a future restricted launcher receives daemon access; API/worker
and untrusted containers never receive its socket. Rootless deployment itself has
[platform and resource prerequisites](https://docs.docker.com/engine/security/rootless/)
that must be observed. Windows/WSL/Desktop presence alone does not meet this target.

The 18 scenarios cover SBX-01–06 and E2E-06: calculation, loop, children, CPU/memory/
PID/output/artifact exhaustion, network/file/secret/socket/rootfs canaries, traversal/
symlink and revoked refs, exception, cancellation at each lifecycle stage, ambiguous
cleanup/restart and task timeout. They are declarative scenario names with required
observations, **not executable payloads, pytest isolation cases or measured evidence**.

Future evidence must pin code/profile/image/Engine/kernel/runtime/filter/data,
record actual inspect/cgroup settings and controller delegation, output/exit/elapsed
time, external canary observations, cleanup/orphan checks and resource ownership.
Include denial controls and exact timeout/grace bounds. Keep evidence bounded and
redacted; missing/unsupported prerequisites are NOT RUN, never PASS. A container's
own stdout assertion cannot establish host/network isolation or cleanup.

P4-02 adds offline contract/unit/bundle tests only. **No Docker command, image
build/pull, daemon inspection, host/container code execution or runtime isolation
probe was run.** FR-05/S05/G3 and E2E-06/AT-06 remain NOT ACCEPTED. Production
authentication, live BNPL/read-only credentials and live Ollama gates stay open.
