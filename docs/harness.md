# Minimal harness — P1-06

P7-01 adds a separate [scoped task lifecycle foundation](task-lifecycle.md), with
typed pinned records, authorized in-memory CAS and mandatory completion checks.
The P1-06 loop and its historical limits below are unchanged. Durable worker,
lease/checkpoint/recovery, retry/approval and full Phase 7/G5 remain pending.

P1-06 is an in-process smoke loop with a scripted fake provider, a pure fake
addition tool, explicit synthetic policy and a deterministic result verifier.
It implements a small part of the target harness, independently of API/worker
transport, persistence, recovery, MCP, sandbox and real model execution.

Run from the repository root:

```powershell
uv run python -m apps.smoke
```

The command uses no application settings, API keys, network, Ollama server, GPU or
external data. It prints a HarnessResult JSON with `SUCCEEDED`, sum `5`, synthetic
evidence, two LLM dispatches, one tool dispatch, 40 synthetic reported tokens and
a content-free trace. The scripted measurements and zero USD values describe this
pure fake demonstration; they are not measurements or prices of a real model.
Failure returns a terminal result and a nonzero CLI exit status.

## Composition and ports

`apps.smoke` registers an action-schema prompt and pins its ID/version/hash,
constructs a TaskRequest, trusted synthetic Principal and HarnessConfig, then
injects ports into `aegis.harness.loop.MinimalHarness`:

| Port | Smoke implementation |
| --- | --- |
| LLMProvider | FakeLLMProvider; exactly one attempt per generate call |
| PromptRenderer | P1-05 PromptRegistry; rendered once using the expected hash |
| ToolExecutor | FakeAddTool; only `add_numbers(left, right)` with bounded strict integers |
| HarnessPolicy | SmokePolicy; Analyst plus explicit `smoke:run` / `smoke:add` scopes |
| ResultVerifier | SmokeVerifier; candidate shape, sum and evidence must match an observed tool result |

The core contracts are in `aegis.core.harness`; PromptRenderer is a core protocol.
The harness imports only core, its own package, Pydantic and the standard library.
Concrete fake/provider/registry composition stays in `apps`. There are no default
allow-all policy or verifier-success implementations. The caller supplies an
already authenticated principal; the CLI's synthetic principal is not authentication.

## Loop and state boundaries

Before any provider call, the loop validates inputs, checks task/principal user
and tenant binding, authorizes the task, resolves the pinned prompt and checks
context limits. Each iteration reserves a single model dispatch and requests an
ActionEnvelope in action mode. The returned action must also satisfy the registered
prompt output schema. Model text is never executed directly.

- CALL_TOOL: construct call/idempotency IDs, authorize the named tool, validate
  arguments, reserve tool capacity, invoke once and record the observation. Its
  content enters a user message labelled as untrusted data. Identical repeated
  tool proposals fail before a second invocation.
- FINALIZE: transition to VERIFYING and call the mandatory verifier. Only verifier
  completion within the deadline permits SUCCEEDED and publication of the candidate.
- STOP: terminal PARTIAL without publishing the unverified candidate/reason text.
- RUN_CODE: FORBIDDEN. There is no code executor or sandbox in this smoke loop.

Implemented transitions are QUEUED → RUNNING → VERIFYING → SUCCEEDED plus
failure/budget/cancellation exits and RUNNING → PARTIAL. Invalid transitions and
unsupported WAITING_APPROVAL/RETRY_PENDING paths are rejected. This is not the full
durable lifecycle shown on the target diagrams. There is no automatic retry, tool
replay, fallback or resume; even a transient retry hint ends this run safely.

The loop limits steps, context message/character counts, LLM/tool dispatch counts,
tokens, USD capacity and elapsed task duration. No history is silently truncated.
Async calls and verification have a per-operation timeout bounded by the remaining
task deadline; the monotonic clock is also checked after synchronous fake completion.
Task deadline exhaustion is BUDGET_EXCEEDED; a shorter operation timeout is TIMEOUT.
These are cooperative async deadlines, not host/process isolation for arbitrary code.

## Reservation and measured usage

BudgetLedger is private to one sequential run. Reservation is a synchronous
check-and-update before execution, with no await between them. Pending reservations
count against the same budget; settlement is single-use. This is not a database
transaction, distributed ledger or worker concurrency protocol.
If the deadline expires after reservation but before dispatch, that unstarted
reservation is released without inventing a measured call.

`usage` contains nullable reported measurements, with known dispatch counts even
when an operation fails. `charged` contains conservative capacity consumption:

1. Reserve the configured trusted per-call token/USD upper bound before dispatch.
2. Settle once after success or failure. Refund only measurements that are known;
   if usage is missing, retain the reservation and keep the measurement `null`.
3. Reject the next dispatch when its reservation cannot fit. Equality is permitted,
   so limits concern the next reservation rather than a guessed final usage.

Input/output token splits remain partial when only part is reported. A known total
or both known splits may reduce the token charge; otherwise retain at least the
reservation and the reported lower bound. Costs use Decimal. Tool operations are
contractually pure and make no hidden LLM calls; unsupported reported operation
counts are rejected. Malformed port results still count the dispatched call.

The bounds must be valid for the trusted injected fake ports. They are not token
estimates inferred from character counts, and they are not obtained from pricing
services. If a port reports usage above its declared bound, preserve the actual
measurements and stop with BUDGET_EXCEEDED; incurred work cannot be undone.
The reported charge can then exceed that bound. No within-budget guarantee is
claimed for a broken bound or a real provider. Unknown cost never becomes a measured
zero, even when the fake operation's configured reservation is zero.

**Do not inject `apps.llm`'s composed Ollama retry provider.** P1-06 requires a
single-attempt provider and wires only fake generation. A future real-provider
integration needs trustworthy model-specific bounds and a reservation for every
retry; detecting invalid metadata after a call cannot prevent hidden network calls.
This smoke ledger does not change the budget semantics of the standalone LLM CLI.

## Trace and cancellation

HarnessResult includes task/trace IDs, the configured model, prompt reference,
terminal state/reason, steps, usage, charged capacity and ordered TraceEvents.
Events record state/action types, resource kind, safe error code and usage/budget
snapshots. They omit prompts, raw exceptions, code, arguments, tool data, candidate
text and chain-of-thought. Explicit successful result serialization still contains
the verified result; this is not a general logging/redaction service or public API.

Cancellation propagates as CancelledError after settling any active dispatch and
recording CANCELLED. A caller can pass and retain a `RunTrace` recorder to inspect
the terminal metadata; no HarnessResult is returned on cancellation. A recorder
cannot be reused across runs. There is no durable trace store or cancel endpoint.
Unknown in-flight usage remains unknown, with its capacity charged conservatively.

The call/idempotency IDs identify operations within this invocation. A fresh trace
ID is generated per run; this is not persisted idempotency or crash-safe replay.
Task and config snapshots prevent caller mutation during the run, but a complete
code/config/data/policy manifest and persisted pin recovery remain later work.

## Test-plan evidence

HAR-01/02 cover limited transitions, supported/rejected action branches, malformed
output, repeated proposals and verifier-gated success. HAR-03 covers exact/near
limits, denial before dispatch, reservation/settlement order, partial/unknown usage,
Decimal cost, false bounds, context growth and deadline. HAR-04 has failure-stop
coverage only; retry handling still belongs to the standalone provider decorator.
HAR-07 covers cancellation in an active call with retained safe trace metadata.
HAR-08 covers STOP, step limits and missing/forged evidence.

Tests also assert zero calls on task denial, zero tool invocations on policy/schema
denial, model/tool/verifier timeout, prompt pin retention, independent concurrent
runs and synthetic secret canaries. Injection checks prove message separation,
not live-model obedience or complete authorization/isolation across services.

Worker leases, distributed reservations, checkpoints, crash recovery, approvals,
artifact publishing, real-data verification, live Ollama acceptance, full task
reproducibility and financial/performance benchmarks remain unimplemented/unverified.
