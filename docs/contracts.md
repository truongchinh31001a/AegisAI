# Shared contracts and typed errors — P1-02

This implements the shared envelopes in design section 0.6 and the error vocabulary
used by future module boundaries. It adds no provider, task execution, authentication,
authorization, budget reservation, filesystem access or external service connection.
The API still exposes only its P1-01 liveness behavior.

## Public modules and validation

Import data contracts from `aegis.core.contracts` and errors from
`aegis.core.errors`. Both depend only on the standard library and existing Pydantic
validation dependency. No dependencies or lockfile entries were added.

Contracts reject undeclared fields, validate nested models and support Pydantic
JSON serialization, JSON parsing and JSON Schema generation. Counts are strict
integers: strings, booleans and fractional values are rejected. Identifiers are
nonempty strings without whitespace; references are opaque nonblank strings.
References do not prove existence, ownership, safe filesystem paths or access rights.

Fields are frozen against reassignment. Nested JSON objects remain mutable; these
models are not deep immutable snapshots. Boundary validation revalidates existing
instances, including nested contracts, rather than trusting a prior construction.
Input/arguments accept finite JSON values only and preserve untrusted text unchanged.
They are omitted from model `repr`; explicit serialization still contains them and
must not be used as an unsanitized log or public response.

`validate_contract(ModelType, payload)` turns Pydantic validation failures into a
safe `InvalidInputError`, suppressing raw validation details from the displayed
exception chain. Direct model construction and Pydantic parsing methods still raise
`ValidationError`; `.errors()` can include raw inputs and must not be exposed as-is.

## Implemented contracts

| Contract | Fields and meaning |
| --- | --- |
| `Principal` | Required `user_id`, `tenant_id`, `policy_version`; `roles` and `scopes` default to empty tuples |
| `TaskRequest` | Required `task_id`, `user_id`, `tenant_id`, `task_type`, JSON-object `input`, `budget`; optional `snapshot_id` |
| `Evidence` | Required `id`, `source_type`, `source_ref`, `version`, SHA-256 `checksum` |
| `ToolCall` | Required `call_id`, `tool_name`, JSON-object `arguments`, `idempotency_key` |
| `ToolResult` | Required `status`; optional `data_ref`, `error_code`, `usage`; `evidence_refs` defaults to an empty tuple |
| `Artifact` | Required `id`, `tenant_id`, `task_id`, `path_ref`, MIME `mime_type`, SHA-256 `checksum` |
| `Budget` | Default caps: 8 LLM calls, 12 tool calls, 20,000 tokens, 180 seconds; required explicit `max_cost_usd` |
| `Usage` | Optional `llm_calls`, `tool_calls`, `input_tokens`, `output_tokens`, `total_tokens`, `cost_usd`; absent values remain `None` |

Contract decisions made concrete for P1-02:

- Role wire values are `admin`, `analyst`, `viewer`. A role is metadata, not an
  implicit permission grant; Admin has no automatic cross-tenant access.
- TaskRequest is an **internal** envelope. A future composition root must bind its
  identity fields from server-side authentication, never copy trusted identity from
  a client body. P1-02 does not implement this authentication or binding service.
- `snapshot_id` is optional for tasks such as policy questions. Future BNPL task
  validation must require and verify a snapshot when the task needs one.
- Evidence source wire values are `document`, `tool`, `dataset`, `artifact`.
  These identify provenance categories; the contract does not verify the source.
- Checksums use 64 lowercase hexadecimal SHA-256 characters. This validates the
  representation; matching a checksum against file/data bytes is a later verifier job.
- Artifact MIME type is a `type/subtype` string without parameters. `path_ref`
  remains an opaque reference, not an instruction to read a local path.
- Tool statuses are `success` and `error`. Success cannot carry an error code;
  error requires one of the seven canonical codes. A successful no-output tool may
  omit `data_ref`. A failed tool may carry a diagnostic `data_ref`; callers must
  use `status` and must not reuse it as a successful result.
- Counts/cost caps can be zero to disable actions/spending. Duration must be a
  positive integer. USD is finite nonnegative Decimal, serialized as a decimal
  string; supply Decimal or decimal strings to preserve exact amounts.
- Unknown usage/cost stays unknown. Known total tokens must be at least the known
  components, and must equal input + output when both components are present.
  Missing components/totals are not inferred. Provider adapters will normalize usage
  to this definition before constructing the contract.
- `TaskState` names match design section 0.9. This is vocabulary only; transition
  enforcement, terminal-state guards and persistence belong to later harness tasks.

The USD cap is required instead of inventing a universal provider budget. These
objects describe limits and measurements; no spending or token enforcement happens
until a future runtime reserves budget and records actual usage.

## Typed errors and retryability

| Wire code | Exception | Can explicitly opt into retry? |
| --- | --- | --- |
| `INVALID_INPUT` | `InvalidInputError` | No |
| `FORBIDDEN` | `ForbiddenError` | No |
| `TIMEOUT` | `OperationTimeoutError` | Yes, after classifying as recoverable |
| `PROVIDER_UNAVAILABLE` | `ProviderUnavailableError` | Yes, after classifying as transient |
| `BUDGET_EXCEEDED` | `BudgetExceededError` | No |
| `VERIFICATION_FAILED` | `VerificationFailedError` | Yes, if repair is allowed |
| `INTERNAL_ERROR` | `InternalError` | No |

All inherit `AegisError`; the base class also represents a safe internal error.
Retryability defaults to **False**, including timeouts and unavailable providers.
Only the three eligible categories accept `retryable=True`. This flag is a hint:
callers must still check operation idempotency, policy, retry count and budget.
It is not an instruction to blindly replay a tool call or side effect.

`error.to_dict()` exposes only `code`, a fixed safe `message` and `retryable`.
There is no arbitrary public message/details input. Wrap underlying exceptions
using `raise ProviderUnavailableError() from cause` when appropriate, keeping raw
diagnostics private. Serializing this safe payload does not sanitize arbitrary
tracebacks, logging, API responses or third-party exception strings elsewhere.
Public HTTP mappings remain deferred. P1-04 adds optional `.usage` and `.attempts`
accounting metadata to typed errors without changing this safe payload; composed
Ollama applies bounded retries only to explicit transient transport/service errors.
See [provider retry and accounting](providers.md#p1-04-bounded-retry-and-usage-accounting).

## Example

```python
from aegis.core.contracts import TaskRequest, validate_contract
from aegis.core.errors import InvalidInputError

# Synthetic values stand in for an already authenticated server-side principal.
payload = {
    "task_id": "task-1",
    "user_id": "analyst-1",
    "tenant_id": "tenant-a",
    "task_type": "risk_report",
    "input": {"query": "Summarize synthetic Q3 data"},
    "budget": {"max_cost_usd": "0.25"},
    "snapshot_id": "synthetic-s1",
}

try:
    task = validate_contract(TaskRequest, payload)
    serialized = task.model_dump_json()
except InvalidInputError as error:
    public_error = error.to_dict()
```

## Validation and test-plan mapping

- **FND-01:** required/extra fields; strict counts; invalid and nested budgets;
  unknown role/source/status/error values; SHA-256/MIME/ref validation; consistent
  token usage and tool results; JSON round trips; generated schemas; no implicit
  grants; safe boundary error conversion.
- **FND-02:** AST import checks for `aegis/core` and `aegis/harness`, plus negative
  samples for apps/FastAPI/infrastructure/relative/TYPE_CHECKING imports. The harness
  now has a minimal in-process smoke loop. These checks establish dependency direction,
  not a sandbox against dynamic code or a complete worker runtime.
- **FND-03 subset only:** error payload and boundary validation tests use synthetic
  secret canaries. End-to-end API/log/audit redaction remains planned.
- P1-01 health/config tests remain part of the suite. Provider ports, provider
  request/response schemas, the fake and first OpenAI adapter are now implemented
  in P1-03; see [provider contracts](providers.md). P1-04 adds Ollama, bounded retries
  and per-generation usage. P1-05 adds [prompt definitions/references/bundles](prompts.md)
  in `aegis.core.prompts` and an in-memory registry; live acceptance and tool/security/runtime
  behavior remain separate work.
  P1-06 adds core [harness ports/results/trace/charge contracts](harness.md), with
  execution and reservation in `aegis.harness`; durable recovery remains planned.

Run the existing Ruff, mypy and pytest commands in the README. Tests need no network,
keys, database, Docker or GPU. No runtime benchmark or coverage percentage is claimed.

P2-01 adds versioned [RAG ingestion contracts](rag.md) in `aegis.core.rag`:
DocumentMetadata, IngestionConfig, DocumentChunk, PreparedDocument, IngestReceipt
and DocumentPublisher. Core models validate shape/intervals; the RAG pipeline checks
checksums, chunk identity and prepared-bundle consistency before publication.
Read grants/time metadata do not implement retrieval authorization or `as_of` selection.
P2-02 adds [Retriever, Citation/EvidenceChunk and read request/grant contracts](retrieval.md).
The in-memory reader enforces tenant/scope/current grants/effective intervals before
chunk decoding and rechecks at resolve; ingestion metadata remains immutable.

P2-03 adds [embedding spaces, async provider and hybrid/snapshot contracts](hybrid-retrieval.md).
Embedding and generation are distinct ports; the shared Usage envelope counts one
embedding RPC as one model call without assuming known tokens or zero local cost.

P2-04 adds [local reranker, canonical evidence snapshots and bounded context contracts](context.md).
Context states describe selection only. A saved ContextBundle is not an access
capability; materialization re-authorizes and reconstructs its user-channel payload.

P2-05 adds [synthetic dataset, oracle-free system input, observation and report contracts](retrieval-evaluation.md).
Reports separate recall, expected-empty/errors and mandatory safety/integrity failures;
zero metric denominators are null and missing usage cannot become zero.

P2-06 adds [quote-only AnswerDraft, CitedExcerpt, ExtractiveAnswer and context materializer contracts](answers.md).
They validate exact source fidelity and current publication access, not arbitrary
claims, source truth or TaskState success. Saved result hashes confer no permission.

P2-07 tightens existing evaluation record invariants: report digest, unique matching
variant case order, row kind/failure labels, summary metrics and nullable usage are
checked together. This is [record consistency](phase-two-acceptance.md), not signed
authenticity or authorization. No contract fields, fixture pins or dependencies changed.

P3-01 adds [MCP ports and envelopes](mcp.md) in `aegis.core.mcp`: approved bindings,
descriptor pins, catalogs/views, scoped invocations/replies, successful inline
ToolResult extension, grants/authorization stamps, limits and safe audit events.
They are internal contracts rather than MCP JSON-RPC schemas. Policy and pin/schema
enforcement live in `aegis.mcp`; composition and synthetic fixtures live in `apps`.

P3-02 leaves those domain ports unchanged. The [HTTP adapter](mcp-http.md) translates
a pinned MCP revision and explicit version/scope metadata into the same catalog and
reply envelopes. Server assertions are checked rather than filled from the request;
they do not establish authentication or external read-only permissions.

P3-03 adds [synthetic BNPL contracts](bnpl.md) in aegis.core.bnpl: immutable scoped
snapshot/manifest, explicit source mapping and minor-unit records, limits and
complete/partial/unavailable results. Core validates metadata/integrity/shape;
aegis.mcp.bnpl performs authorized read calculations. Shared MCP ports are unchanged.

P3-04 adds [local reference context/descriptor, limits, storage and resolver ports](data-refs.md)
to aegis.core.mcp. MCPToolResult supports exclusive inline/reference delivery;
MCPReply and MCPClient stay unchanged. References bind original tool/call/query,
tenant/snapshot/policy version, bytes and checksum. MCPOperation/audit gain resolve;
current resolve/invoke/category scopes and original snapshot grant are required.

P3-05 tightens BNPL projected cells and their pinned output schemas: each value
uses its transaction constraint, published cells cannot be null, and the declared
projection controls row keys. Output schemas also retain configured row/column/group
caps. Descriptor hashes change, so old refs are not reinterpreted under new pins.
This is [structural consistency](phase-three-acceptance.md), not authentication or
general financial/query-truth verification. Fixture/schema version labels and data
hashes remain unchanged.

P4-01 adds [sandbox envelopes and ports](sandbox.md) in `aegis.core.sandbox`:
ExecutionSpec/Limits/Result/Artifact, SandboxPolicy/Authorization and SandboxExecutor.
Approved inputs use the existing core MCPDataRef/Resolver port. Declarations and
checksummed fake payloads are not runtime isolation or future access capabilities.
`aegis.sandbox` owns only bounded scripted behavior and a local grant policy;
the application supplies identity, policy, script and resolver. Cancellation
propagates after releasing local capacity; no retries or real code execution.

P4-02 adds [design-only launcher intent](sandbox-launcher.md) in
`aegis.core.sandbox_launcher`: SandboxLaunchProfile/Scope/Plan and the synchronous
SandboxLaunchPlanner port. Plans bind profile/resource/request metadata without
retaining code or resolving inputs. They are permanently execution-disabled and
cannot grant current access or start a runtime. Docker translation and NOT_RUN
environment declarations remain in `apps`/`infra`; no runtime dependency enters core.

P4-03 adds [restricted runtime contracts](sandbox-runtime.md) in
`aegis.core.sandbox_runtime`: transport lifecycle port, scoped lease/handle,
mock readiness/inspection/input/sample/collection/ownership, task-time budget,
supervisor config and terminal result. Cleanup requires sealed creation plus absent/
no-descendant assertions, not an acknowledgement. These are mock-only receipts and
cannot attest real isolation. The existing design plan and P4-01 result stay unchanged.

P4-04 adds [RunnerFrame and inert framing](sandbox-wire.md) in core/domain, with no
interpreter, I/O or infrastructure dependency. RuntimeLease/Readiness/Inspection now
require a launcher instance ID; generation loss cannot default to clean absence.
Mock RPC v2 requires request/operation correlation and framed stage data. These are
intentional internal wire changes, not backwards compatibility or authentication.
See [review evidence and recovery limits](phase-four-acceptance.md).

P4-05 adds [bridge identity/intent/ownership/journal/observer contracts](sandbox-bridge.md)
in `aegis.core.sandbox_bridge`. Internal identity metadata is not authentication;
the reference requires an explicit synthetic credential-to-service auth port and
current exact-plan/owner permissions. Intent execution stays disabled. Domain
state transitions bind journal/store/fence/revision/lease/provenance; SQLite and
credential/observer fixtures remain application implementations. Real authentication,
effect dispatch and durable runtime recovery are not supplied by these contracts.

P4-06 adds [BridgeReceipt, BridgeLookup and BridgeIntentReview](sandbox-bridge-review.md).
Receipts whitelist non-secret metadata with execution/dispatch disabled and no
credential recovery. Internal review requires exact current record/session and
fresh authority; VALIDATED_NO_DISPATCH is not a consumer claim. Owner cleanup
status can inspect by lease ID without a lost token, but cannot mutate/recover it.
The app-only mock wire never returns full intents/records or accepts caller
identity/observation. Runtime RPC v2 and ownership-record-v1 are unchanged.

P4-07 adds [EffectAdmission, FakeEffectReceipt and synthetic journal/backend ports](sandbox-effects.md).
Admissions bind a server-minted effect ID, consumer, exact issued ownership/session
and one CREATE/START obligation. ADMITTED→DISPATCHING→APPLIED/UNKNOWN and scoped
ABORTED recovery have bounded immutable history and no terminal replay. Outcomes
must match persisted fake evidence. Execution remains disabled; synthetic APPLIED
does not confirm actual resources, unseal ownership or grant dispatch permission.
These internal snapshots contain ownership digests and are not public wire DTOs.

P4-08 adds [EffectJournal.load_effect and terminal publication read-back](sandbox-effects-review.md).
The consumer compares exact persisted completion/recovery results, rechecks pending
cancellation/deadline at publication and validates issued snapshots against ownership
history. Existing fake-effect/ownership schemas, wire operations and capacities
are unchanged; no real backend or authentication capability is added.

P4-09 adds [independent BackendFence/Record/Observation and ports](sandbox-independent-backend.md).
Backend epoch and ownership writer fence have separate meanings/pins. REGISTERED/
IN_FLIGHT are unresolved; UNKNOWN is not absence; APPLIED/ABORTED bind immutable
backend evidence and original effect identity. IndependentEffectResult matches the
fresh backend fact with the journal acknowledgement. The normalized binding is
an identity projection, not current ADMITTED state. Existing EffectAdmission and
wire schemas stay unchanged. Internal records contain digests and are not public
wire DTOs; no contract enables real execution or authenticates an untrusted caller.

P4-10 reviews [independent backend failure/recovery](sandbox-independent-recovery.md)
without changing contracts, schemas, capacities or wire versions. Backend reply
publication requires exact committed read-back, a post-read-COMMIT native fence
check and fresh authority. Activation validates stored evidence. Terminal journal
assertions cannot create missing backend authority or close a conflicting pending
record, including direct backend close calls. Pending cleanup recovery remains
authorized and bounded. Consumer lookup validates runtime/plan/token binding;
acknowledgement validates immutable owner provenance. These are point-in-time
consistency checks, not atomic authorization across stores or real runtime proof.

P4-11 adds an [app-owned local bootstrap coordinator](sandbox-coordinator.md).
It stores only coordinator/backend/journal pins under its own
`synthetic-bootstrap-coordinator-v1` schema and holds one SQLite writer transaction
across quiesce→claim→activate. It is not an effect/authorization port or public DTO;
existing aegis contracts and A/B/wire schemas are unchanged. Application ID
properties enable pre-mutation pin binding. Each process owns its handle; no TTL
lease or distributed coordinator contract is introduced.

## P5-01 exact read-cache contracts

[`aegis.core.cache`](../aegis/core/cache.py) defines CacheDependency,
ExactCacheContext/Key/Entry, CacheValue, CacheAuthorization, CacheLimits, the
synthetic CacheGrant, CachePolicy and ExactCache ports. Versioned context/key/
entry literals prevent interpreting these objects as action/approval/idempotency
receipts. Context binds exact input/provenance; key additionally binds tenant,
principal and current permission revision. Entry checks payload checksum/bytes
and local-clock creation/expiry. Bodies are omitted from repr; nested JSON must
still be detached at storage/use boundaries. Hashes do not authenticate callers
or prove semantic equivalence. See [semantics, bounds and pending gates](cache.md).

The cache accepts only trusted app-resolved read contexts and validated read
results; policy must recheck current source access/pins/time. This is not a
production authenticator, source ACL adapter, router or financial verifier.

## P5-02 routing contracts

[`aegis.core.routing`](../aegis/core/routing.py) defines bounded RoutingTarget,
Candidate/Catalog/Request/Authorization/Decision/Grant and RoutingPolicy/ModelRouter
ports. Metadata pins bind identity, request and catalog to current policy revision.
Unknown estimates remain nullable; exact Decimal rate arithmetic is configuration,
not measured usage or a proven budget bound. A decision is SELECTED with its exact
eligible candidate/estimate or NO_ROUTE with neither. Restricted selections require
local residency; all decisions have `dispatch="disabled"`. Check rejects changed
request/catalog/auth or a nonoptimal selection. No provider API, prompt body,
credential, endpoint, fallback execution or reservation contract is supplied.
See [routing semantics and remaining gates](routing.md).

## P5-03 fake dispatch and local reservations

[`aegis.core.dispatch`](../aegis/core/dispatch.py) adds scoped DispatchBudget/
Charge/Reservation/Snapshot, actual-message DispatchRequest digest, bounded config,
SyntheticProviderBinding/GenerationPort, FakeDispatchPolicy and typed attempt/result.
Exact receipts bind ledger/scope/target/input; RESERVED→DISPATCHED→SETTLED and
RESERVED→RELEASED are terminal/refund boundaries. Measured usage is distinct from
conservative charged capacity. Missing/invalid measurements never imply zero cost.

RoutingGrant gains additive `allow_fake_dispatch=false`; the explicit fake path
also requires `routing:dispatch` and fresh check_dispatch, separate from selection.
P5-02 metadata decisions keep dispatch disabled. Fake results cannot enable live
execution, omit settled history, reuse another scope or publish a blocked/over-cap
snapshot. No durable journal, provider credential or exactly-once contract is added.
See [accounting, limits and pending gates](fake-dispatch.md).

P5-04 tightens semantic validation without changing fields/versions. A SETTLED
receipt must equal `settled_dispatch_charge(bound, usage)`: one fake call, zero
tools, known tokens/cost charged and unknown capacity retained. Legitimate overrun
receipts remain decodable evidence. Fake results require distinct reservation IDs
and task charged tokens/USD at least equal to the sum of local attempt charges;
other accepted task calls may make global totals larger. This is internal decode
validation, not a proof of authenticity or a durable accounting journal.

## P6-01 structured-summary verification

[`aegis.core.verification`](../aegis/core/verification.py) defines a pinned
SummaryVerificationScope, strict SummaryCandidate, independent authorized
SummaryVerificationReference/Source, bounded limits and SummaryVerificationReport.
Only synthetic per-currency BNPL summaries are supported. All candidate provenance
fields must be explicit, including fields that have defaults in existing MCP DTOs.
The source resolves independently of candidate data and rechecks current identity,
exact source/query pins and revision. No task success credential or provider/tool
execution port is added.

Reports require exactly nine canonical checks. FAIL dominates UNKNOWN; only all
PASS yields PASSED. Invalid schema cannot supply checked claims; incomplete data
cannot supply numeric passes. A payload hash validates internal consistency, not
authenticity or current permission. Reports contain no raw candidate/expected data.
Saved reports require a fresh verification call before reuse. See
[verification semantics and limits](verification.md).

## P6-02 bounded fake summary repair

[`aegis.core.repair`](../aegis/core/repair.py) adds SummaryRepairConfig/Request/Result,
SummaryVerifier and a one-call fake SummaryRepairPort. A request binds an exact
FAILED report to candidate bytes and scope; checked source/evidence binding errors
cannot be repaired. Config allows 0–4 repairs, bounded candidate size/deadline.
Reports retain one scope/principal/reference/revision across attempts. Only a fresh
PASSED candidate may be returned; incomplete/failed outcomes contain no raw text.

Results require one report per initial/repaired candidate, unique settled receipts,
the same retained ledger and task charges covering all invocation receipts within
budget. Reports remain consistency metadata, not a task success or permission
credential. Apps supplies current source/dispatch checks, existing gateway holds
and single local fake generation. No SDK, real repair, task-state or durable
accounting contract is added. See [limits and pending gates](summary-repair.md).

## P6-03 summary-verifier conformance evaluation

[`aegis.core.summary_evaluation`](../aegis/core/summary_evaluation.py) adds a versioned
synthetic SummaryEvalDataset/Config, independent expected check oracle, trusted
authority registry, oracle-free SummaryEvalInput, report-or-error observation and
bounded manifest/rows/metrics/report. Only scope/principal/candidate enter the
evaluated system. Reports omit raw inputs, numeric reference values and exceptions.

Readers require every planned case exactly once, exact expected-oracle/report
binding pins, mandatory mismatch labels, correct denominator/nullable usage metrics
and a reproducible digest. `validate_summary_report(value, dataset, config)` checks
the external input plan as well as internal consistency, catching coordinated
row/plan omissions or changed pins even after rehashing. These are conformance
artifacts, not authenticated verification results or production policy credentials.
See [dataset/check semantics and limits](summary-evaluation.md).

## P6-04 semantic validation review

Fields, versions and configured bounds remain unchanged. Core repair requests and
result histories share the same repairability rule. Every intermediate candidate
must permit repair and be distinct from preceding failed candidates; saved history
cannot claim a later success after an earlier required stop. The evaluation loop
also admits each single local fake receipt before advancing, requiring retained
ledger/scope/budget, revision progress, unique receipts and cumulative local charge
coverage. This consistency checking is not receipt authenticity or a new budget.

Final result/report validation is followed by fresh deadline/cancel checks before
release. A malformed evaluation envelope still fails, but its independently valid
Usage is retained for aggregation; invalid measurements stay unknown. See the
[Phase 6 offline acceptance matrix](phase-six-acceptance.md).

## P7-01 scoped task lifecycle contracts

[`aegis.core.task_lifecycle`](../aegis/core/task_lifecycle.py) adds TaskKey/Manifest,
model pin, bounded limits/commands/events, internal verification outcome and
TaskRecord, plus policy/completion-verifier/repository ports. Records bind exact
task/source/prompt/model/config/verifier pins to a contiguous state/revision history.
Only VERIFYING plus the injected verifier's PASSED outcome may carry a successful
candidate; generic commands cannot self-attest success. INCOMPLETE/FAILED outcomes
contain no candidate. Approval/retry/resume states are reserved and unsupported.

Repository updates preserve immutable manifest and history prefix and compare the
expected revision atomically in the local retained instance. Full records contain
privileged input/result data; event payloads are content-free. Typed consistency
and hashes are not authorization credentials or durable/worker ownership proof.
Source/task access is fresh at use/release and saved success is reverified on read.
See [state rules, failure semantics and pending gates](task-lifecycle.md).

P7-02 implements the existing TaskRepository port with an apps-owned SQLite
reference. No new lifecycle state or execution capability is introduced. Exact
schema/store/limits pins and scoped canonical records survive explicit reopen;
shared bounds/history rules and transactional CAS preserve the P7-01 contract.
Storage uncertainty never grants retry/replay permission. See
[durable metadata scope and pending gates](task-store.md).
