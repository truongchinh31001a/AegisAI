# Roadmap

The phases below describe planned direction, not completed functionality.
Phase 1 foundation code P1-01–P1-06 and P1-07 unit failure review are implemented
and tested offline. Live provider acceptance and durable runtime work remain open.
Phase 2 has P2-01 ingestion, P2-02 authorized lexical retrieval/citations
P2-03 embeddings/hybrid retrieval, P2-04 local reranking/bounded context
P2-05 synthetic retrieval evaluation, P2-06 exact-source publication checks and
P2-07 offline regression/acceptance review, using a local task breakdown below.
P3-01 starts Phase 3 with internal MCP contracts and a fake read-only gateway.
P3-02 adds an opt-in HTTP transport adapter, verified exclusively through mocks.
P3-03 adds synthetic versioned BNPL manifests and bounded read-only business tools.
P3-04 adds opt-in local result refs with current authorization at resolution.
P3-05 reviews failures/regressions and records the offline acceptance matrix.
P4-01 starts Phase 4 with shared sandbox contracts and a bounded scripted fake.
P4-02 adds a design-only launcher/profile and versioned isolation test environment.
P4-03 adds restricted mock RPC transport and a bounded lifecycle supervisor.
P4-04 reviews failure/recovery and launcher/runner framing with offline regressions.
P4-05 designs authenticated bridge authority and persistent ownership/reconciliation with local reference tests.
P4-06 reviews mock bridge wire/consumer boundary and lost-credential/storage failure recovery.
P4-07 adds durable fake effect admission/outcomes and a fenced synthetic backend.
P4-08 reviews fake-effect failure/recovery, terminal read-back and history coherence.
P4-09 adds independent fake backend epoch/outcome authority and two-store reconciliation.
P4-10 reviews independent backend publication, terminal contradictions and recovery.
P4-11 adds optional pinned local interprocess bootstrap coordination for the fake backend.
P5-01 starts the offline cache foundation; earlier real acceptance gates stay open.
P5-02 adds policy-first metadata model selection; dispatch/reservation/fallback stay pending.
P5-03 adds a separate bounded fake dispatch/reservation foundation; real gates remain pending.
P5-04 reviews local cache/router/dispatch failures and records an offline acceptance matrix.
P6-01 starts shared verification and independent deterministic synthetic-summary checks.
P6-02 adds bounded fake repair and fresh verification using retained gateway reservations.
P6-03 adds a versioned public summary-conformance dataset, bounded runner and external report checks.
P6-04 reviews Phase 6 failure/regression boundaries and records the offline acceptance matrix.
P7-01 starts shared task lifecycle contracts, scoped in-memory CAS and verifier-gated completion.
P7-02 adds pinned local SQLite metadata persistence, explicit reopen and interprocess CAS.

| Phase | Name | Intended outcome | Repository status |
| --- | --- | --- | --- |
| 0 | Requirement Analysis and System Design | Requirements, boundaries and architecture decisions | Initial architecture documented; broader analysis not verified |
| 1 | LLM and Prompt Foundation | Foundation, shared contracts, model access and prompts | P1-01–P1-07 tested offline; live acceptance and durable runtime remain pending |
| 2 | RAG and Context Engineering | Retrieval and controlled context assembly | P2-01–07 offline foundation/review; semantic/live/held-out/durable gates and G2 remain open |
| 3 | MCP and Tool Engineering | Typed and controlled tool integration | P3-01–05 offline foundation and review; live/durable/auth/mapping/read-only credential gates open |
| 4 | Sandbox and Security | Isolated execution and authorization policies | P4-01–11 offline references/review, independent fake backend and local interprocess coordination; real runtime/auth/backend/isolation/recovery gates open |
| 5 | Cache and Intelligent Router | Cost-aware caching and routing | P5-01–04 exact cache, metadata selector, bounded fake dispatch/reservation and offline failure review; real/distributed/Redis/semantic/benchmark gates pending |
| 6 | Evaluation Engineering | Quality, safety, cost and regression evaluation | P6-01–04 summary verifier, fake repair, conformance dataset/runner and offline failure review; full task/semantic/live/held-out/benchmark gates pending |
| 7 | Agent Harness Engineering | Reusable orchestration and agent lifecycle | P7-01–02 scoped lifecycle/verifier and local SQLite metadata/CAS offline; PostgreSQL/worker/action/checkpoint/recovery gates pending |
| 8 | Integration, Benchmark and Deployment | Controlled BNPL integration, measured benchmarks and deployment | Planned |

## P1-01 boundary

P1-01 provides package structure, Python 3.12/uv configuration, validated settings,
HTTP liveness, deterministic tests, quality tooling, CI configuration and initial
documentation. It does not implement any of the nine planned product modules.

## P1-02 boundary

P1-02 adds TaskRequest, Principal, Evidence, ToolCall, ToolResult, Artifact,
Budget/Usage, state/role/status vocabulary, canonical typed errors, boundary
validation and FND-01/FND-02 tests. See [contract reference](contracts.md).
It adds no provider ports/adapters, authentication, policy engine or agent execution.

## P1-03 boundary

P1-03 adds the async provider port, model message/request/response and action
envelopes, deterministic FakeLLMProvider and the first OpenAI Responses SDK adapter.
The same contract suite runs against fake and actual SDK translation behind
MockTransport; no live cloud call has been verified. Text and locally validated
action proposals work; there is no action execution. See [providers](providers.md).

## Local provider update

The user-requested Ollama adapter now runs through the same offline contract tests
as fake/OpenAI and is selected by default. The generation CLI uses configurable
`LLM_MODEL`, defaulting to the locally identified `qwen2.5:7b-instruct` tag.
OpenAI remains optional. Live smoke testing was deferred by the user.

## P1-04 implementation and acceptance boundary

Ollama, bounded retry and per-generation usage accounting are implemented with
offline tests. A single deadline covers calls and backoff; only explicitly transient
transport/service errors retry. See [retry/usage details](providers.md#p1-04-bounded-retry-and-usage-accounting).
Live acceptance remains pending by user choice. Task-wide budget reservation and
durable usage/audit belong to the harness. Prompt foundation is implemented in P1-05;
do not mark live acceptance or financial budget enforcement complete.
Benchmark results require actual measured runs; none exist yet.

## P1-05 boundary and next step

PromptRegistry supports trusted application definitions, immutable ID/version
publication, SHA-256 pinning, schema-validated variables/few-shot/output and
deterministic rendering with a synthetic golden fixture. It has no database, admin
API or automatic CLI selection. PRM-01–04 have offline tests; task binding, live
model quality and end-to-end authorization are not implied. See [prompt reference](prompts.md).

## P1-06 boundary and next step

MinimalHarness composes a pinned prompt, single-attempt fake provider, pure fake
tool, mandatory synthetic policy and deterministic verifier. Each dispatch reserves
capacity first and settles nullable usage afterward. State transitions, action/schema
checks, bounded steps/context/deadlines, duplicate-action rejection and safe in-memory
trace have tests. Only a verified candidate becomes SUCCEEDED. See [harness reference](harness.md).

This adds no API route, worker, checkpoints, approvals, sandbox, retry/resume,
distributed reservation or real-provider spending guarantee. Missing usage retains
configured fake bounds; false bounds stop without hiding incurred measurements.
P1-07 reviews these failure boundaries below. Persisted task execution and full
nine-module integration remain later work. Live Ollama smoke stays deferred by user choice.

## P1-07 boundary and remaining gates

The unit review adds malformed output/accounting, timeout/cancellation, missing
configuration and retry regression cases. Test-driven fixes reject explicit blank
CLI model overrides, return safe JSON for malformed settings, revalidate retry
provider responses and retain only valid measurements. Unexpected provider failures
become safe terminal INTERNAL_ERROR with one dispatched call. There are 669 passing
offline tests; [test-plan traceability](test-plan.md) records existing and new evidence.

No new provider/harness features, automatic smoke retry, dependency or live call was
added. Before integration, schedule outstanding live-provider gates and define
Phase 2 RAG scope; full financial/security/worker acceptance is still pending.

## P2-01 boundary and next step

The source defines Phase 2 but no P2 task IDs. P2-01 is the repository's local first
step: shared ingestion contracts, strict UTF-8 text/Markdown parsing, stable checksums
and character windows, with atomic/idempotent in-memory publication. Tenant/ACL/time
metadata is retained, and same-tenant Admin plus explicit ingest scope is required.
Fixtures and tests cover invalid input, bounds, concurrent duplicates and immutable
versions. See [ingestion details](rag.md); this is partial RAG-01 evidence.

P2-02 implements the in-memory read path below. P2-03 adds embeddings and hybrid
retrieval; P2-04 adds local reranking/context below. PostgreSQL,
live embedding/model calls, API/worker wiring and benchmarks remain pending.

## P2-02 boundary

InMemoryDocumentStore now implements the core Retriever search/resolve protocol.
It filters tenant, read scope, live grants and explicit `as_of` before chunk decoding
and lexical ranking. Citations bind exact version/fingerprint/chunk/checksum and are
re-authorized at resolution. ACL updates require same-tenant Admin/manage scope,
remain separate from content identity and survive duplicate ingest. Ambiguous
active versions are excluded without fallback; empty search does not claim an answer.
See [read policy, citation and concurrency semantics](retrieval.md).

This adds no embedding/model call, hybrid/rerank, authentication service, durable
storage or context-to-LLM wiring. Local tests cover RAG-03/04 and parts of RAG-02/05/06;
complete end-to-end policy/grounding and retrieval-quality evaluation remain open.

## P2-03 boundary and next step

The async EmbeddingProvider port has a scripted fake and native Ollama adapter.
HybridRetriever combines authorized lexical and cosine ranks with RRF, preserving
exact citations. Tenant/model routes deny by default; live ACL/date filtering happens
before body decoding, embedding and cache lookup. Tenant revision snapshots fence
async calls without holding the store lock over network awaits. The bounded LRU
isolates tenant and model space; calls/batches/deadlines and usage include failures.
See [hybrid contracts and architecture decisions](hybrid-retrieval.md).

Offline tests verify contracts, synthetic ranking, safe failures and authorization
regressions. They do not accept a live embedding model/dimension setting, semantic
quality, Recall@5, financial budget guarantees or production security. Live Ollama
remains deferred. P2-04 below adds local reranking/context and point-of-use checks.
A ground-truth retrieval evaluation set remains needed before broader Phase 2 acceptance.

## P2-04 boundary and next step

LocalReranker and TermCoverageReranker provide a deterministic lexical coverage
baseline over canonical authorized evidence. ContextBuilder resolves/deduplicates
citations, rechecks snapshots across the reranker await, selects whole chunks within
source/serialized-character limits and reports READY/PARTIAL/ABSTAIN with reasons.
Materialize re-authorizes current grants/principal/date/revision and reconstructs
canonical user JSON at point of use. Fixed developer instructions remain separate
from all retrieved text/metadata. See [context architecture and limitations](context.md).

The offline smoke composes this with synthetic hybrid retrieval and FakeLLMProvider.
It does not implement a learned reranker, semantic contradiction/grounding verifier,
production answer service, tokenizer/model-window reservation, API/worker/runtime
integration or external identity authority. Live Ollama stays deferred. Next Phase 2
step is implemented below as P2-05 synthetic retrieval evaluation; real model
quality/held-out evaluation is still required before choosing/tuning a learned reranker.

## P2-05 boundary and next step

A public synthetic dev dataset pins eight documents, four snapshots and sixteen
explicit retrieval oracles. The independent validator checks IDs/refs/permissions
and family/query/snapshot split leakage. RetrievalEvaluationRunner injects oracle-free
system inputs, bounds trials/deadlines, keeps failed answerable cases in macro Recall@5
and separately scores expected-empty/error outcomes. Safety/integrity failures cannot
be overridden by relevance. Reports retain counts, nullable usage and actual provenance.

The app composes real lexical/hybrid/context implementations with scripted fake
vectors. It re-prepares chunk pins, resets state per trial and packages fixtures for
source/wheel use. The observed lexical synonym miss is reported, not relabeled.
See [evaluation scope and observed smoke](retrieval-evaluation.md).

This is not the 120-task benchmark, a blind held-out set, a live-model quality gate,
semantic grounding/conflict verification, BNPL verification or the full evaluation
framework. Live Ollama remains deferred. P2-06 below implements a deliberately
extractive source/answer boundary. Semantic/live-model and production auth/storage
integration gates remain open before broader Phase 2 acceptance.

## P2-06 boundary and next step

AnswerDraft permits exact labeled source quotes or abstention, with a context pin.
ExtractiveAnswerVerifier prepares fresh user data, rejects malformed output, verifies
absolute spans against canonical chunks and rebuilds citations/quote checksums.
It preserves partial-context caveats and rechecks authorization after generation and
before returning. Saved results must pass publish again; recomputing a hash does not
bless changed citations or stale permissions. The explicit app smoke uses one fake
provider call. See [exact excerpts and publication boundary](answers.md).

This verifies source fidelity only. It does not verify arbitrary prose, relevance,
source truth, numeric derivations or semantic conflicts, and does not assign task
SUCCEEDED. No production generation/routing service, API/worker integration or new
billing/budget ledger is added. Live Ollama remains deferred. P2-07 below reviews
these regressions and freezes offline evidence while retaining semantic/held-out
quality and production identity/storage gates before broader acceptance.

## P2-07 offline review and next step

The Phase 2 regression review adds 44 cases and fixes invalid falsey config/usage
fallbacks, validated fake-model access, decoded memory-header checks and serialized
report/digest/metric consistency. Cross-module HTTP MockTransport regressions connect
the native embedding adapter through hybrid/context/fake generation/excerpt release,
including second-call failures, cancellation, and stale bindings after regrant.
The frozen retrieval corpus and labels are unchanged. See [acceptance matrix](phase-two-acceptance.md).

Current local evidence is 1,193 passing tests plus lint/format/type/build/package
checks. The implemented offline foundation is reviewed; full Phase 2/M03/M08 and
G2 are not accepted. Live Ollama stays deferred, and semantic/live/held-out quality,
financial task budgeting, real identity/storage and production integration remain open.

The next isolated task identified by this review is implemented as P3-01 below.

## P3-01 boundary and next step

Core defines MCP client/gateway/policy/audit ports and typed discovery/invocation
contracts. ReadOnlyMCPGateway uses application-approved aliases, full descriptor
pins, local schema checks, explicit tenant/role/scope/snapshot grants, one deadline
and metadata-only audit. In-flight revocation/regrant invalidates pending results.
The app smoke uses two synthetic metadata tools and no external connection.
See [MCP architecture, evidence and limitations](mcp.md).

This closes the requested offline P3-01 coding task, not Phase 3/M04 or G2.
No real MCP transport, BNPL mapping/credentials, data refs, artifact writes,
automatic retries, durable audit, runtime idempotency or task budget integration
is implemented. Live Ollama remains deferred.

The proposed transport task is implemented as P3-02 below; the P3-01 description
above remains the original fake-only boundary.

## P3-02 boundary and next step

StreamableHTTPMCPClient in apps/adapters implements the unchanged MCPClient port.
It pins protocol 2026-07-28 and a documented AegisAI metadata profile, uses exact
application-approved endpoint/bindings and tenant-scoped configuration, translates
JSON-RPC JSON/SSE replies, bounds pagination/raw bytes/notifications and preserves
one operation deadline. No retries, fallback, sessions or automatic continuation.
MockTransport contract tests compose it through the real gateway/policy, including
zero-HTTP denials and revocation before release. See [transport decisions](mcp-http.md).

There is no live MCP/BNPL connection, authentication acceptance, database credential
proof, arbitrary business mapping or API/worker/harness wiring. Phase 3/M04/G2 stay
open. Live Ollama remains deferred. The proposed synthetic business-tool task is
implemented as P3-03 below; this P3-02 boundary remains historical.

## P3-03 boundary and next step

Versioned synthetic sources/transactions/manifests are sealed into immutable scoped
snapshots with canonical checksums and explicit coverage/amount/label semantics.
SyntheticBNPLClient implements get_data_manifest, get_risk_summary and
list_flagged_transactions behind the same MCPClient port. The gateway and server
independently enforce current policy; date intervals, row/group counts and column
projections are bounded. Currency groups never merge and integer minor units avoid
float arithmetic. Missing inputs yield unavailable; cut lists are explicitly partial.
See [contracts, fixture oracle and scope](bnpl.md).

The public fixture and independent AT-04 oracles run in memory and through the
HTTP adapter using MockTransport. This is not real schema mapping, DB read-only
credential proof, financial task verification or full Phase 3/M04/G2 acceptance.
Live Ollama remains deferred. The proposed reference task is implemented as P3-04
below. Real BNPL integration still needs schema, identity and credential review.

## P3-04 boundary and next step

The gateway optionally stores a validated bounded result and returns an opaque
tenant/snapshot/pin/query/checksum descriptor instead of duplicate inline data.
The bounded in-memory registry is authoritative. Explicit resolution requires
current resolve + original invoke/category scopes and tool/snapshot grants;
forged metadata, stale policy/pins and corrupt bytes fail closed. Authorization
is fenced across storage awaits and release. No remote URI fetch or tool replay.
See [contracts, budgets, regrant semantics and limitations](data-refs.md).

The unchanged small smoke remains inline; a new 400-row / 113,406-byte synthetic
recipe is checked in memory and through mock HTTP. Storage is ephemeral, without
TTL/durable retention or production identity. No live BNPL connection, sandbox/
context consumption or full M04/G2 acceptance. Live Ollama remains deferred.
The proposed failure/regression review is implemented as P3-05 below.

## P3-05 offline review and next step

The review adds 39 cases, fixes validated constructor state, safe discovery-policy
failures and corrupted-store reservation release, and tightens projected cell types,
declared row columns and configured output quotas. The actual synthetic engine is
tested through native mock HTTP and local refs under malformed output, disconnect,
revoke/regrant, cancellation and corrupted storage. Fixtures/oracles are unchanged.
See [Phase 3 offline acceptance matrix](phase-three-acceptance.md).

Current local evidence is 1,619 passing tests plus lint/format/strict mypy.
The reviewed offline foundation is ready for continued coding; full Phase 3/M04/G2
is not accepted. Live BNPL schema/mapping, identity/authentication, actual SELECT-only
credentials/views and write-denial tests remain unreviewed/unrun. Live Ollama stays
deferred. No live access or production authorization is implied by these results.

The proposed sandbox fake task is implemented as P4-01 below.

## P4-01 sandbox contracts and bounded fake

Shared ports/envelopes, explicit scoped grants and a finite scripted executor are
implemented without parsing or executing submitted code. Real async deadlines,
capacity/output/artifact limits, simulated resource-quota decisions, scoped MCP
input resolution and revoke/regrant fences have offline tests. Cancellation
propagates after releasing local capacity; no failure publishes artifacts or retries.
See [sandbox behavior and SBX mapping](sandbox.md).

Local evidence: 149 new cases, 1,768 full-suite tests; lint/format/strict mypy pass.
These results accept only the fake foundation. FR-05/S05/G3 and E2E-06/AT-06 remain
open: no real launcher, cgroups, hard OS deadline/process cleanup, network/filesystem/
secret isolation or artifact publication/download service. Full production security,
live BNPL/auth/read-only credentials and live Ollama gates are unchanged.

The proposed launcher/profile design is implemented as P4-02 below.

## P4-02 launcher/profile and isolation environment design

Core profile/plan contracts and a pure authorized metadata planner are implemented.
Docker API field translation lives in `apps.adapters` and accepts mock image metadata
only. The versioned image remains unset; no client/start path, runner or image exists.
The environment bundle defines a disposable Linux VM/rootless/cgroup v2 target,
required effective controls and 18 NOT_RUN scenarios. Execution is disabled, with
zero runtime isolation cases executed. See [design and lifecycle](sandbox-launcher.md)
and [ADR 0002](adr/0002-sandbox-launcher.md).

The proposed lifecycle bounds execution to 30 seconds plus 2 seconds kill grace and
5 seconds cleanup, within the remaining outer task budget. Runtime supervision,
authorization/materialization, safe artifact collection, cleanup quarantine and
ownership reconciliation still need implementation and actual runtime evidence.

Local evidence: 114 new offline design cases, 1,882 full-suite tests; lint/format/
strict mypy pass. Configuration tests do not accept FR-05/S05/G3, SBX runtime X or
E2E-06/AT-06. Host/container code execution was not performed. Live BNPL/auth/
SELECT-only credentials and live Ollama gates remain open.

The proposed mock lifecycle task is implemented as P4-03 below.

## P4-03 restricted transport and bounded supervisor

Core lifecycle contracts, a policy-aware supervisor and an explicit HTTP mock
launcher client/server are implemented. The transport accepts no live endpoint,
default real transport or arbitrary Docker options. Input/code is inert stage data.
Creation/start is single-attempt; all execution stages share one deadline. Repeated
cancellation awaits bounded owned cleanup. Late-create barriers, no-descendant
confirmation, quarantine and no-replay/capacity bounds have mock regression tests.
Current MCP refs are resolved/verified before use and after cleanup/publication checks.
See [semantics and limitations](sandbox-runtime.md) and [ADR 0003](adr/0003-sandbox-runtime-mock.md).

Local evidence: 147 new cases; 2,029 full-suite tests; lint/format/strict mypy pass.
These are mocked lifecycle assertions, not actual cgroups, process signals, container
removal or isolation measurements. The 18 isolation scenarios stay NOT_RUN. No real
daemon transport/server, image/runner, safe filesystem artifact extraction, durable
ownership/reconciliation or production API/worker budget integration is accepted.
FR-05/S05/G3, E2E-06/AT-06 and live BNPL/auth/read-only/Ollama gates remain open.

The proposed failure/recovery and wire review is implemented as P4-04 below.

## P4-04 failure/recovery and launcher/runner wire review

Eleven regressions reproduced gaps in lost-ledger cleanup, new-supervisor replay,
post-seal stage, declared code metadata, HTTP encoding/routing and signal validation.
Runtime generation binding now quarantines old ownership after launcher replacement;
the same mock server blocks tenant/execution replay under a new lease. RPC v2 has
strict correlation and UTF-8/identity metadata. An inert bounded frame codec checks
INPUT/SAMPLE/ARTIFACTS bytes/hash/plan/kind/sequence; no runner or process reader exists.
See [wire specification](sandbox-wire.md), [ADR 0004](adr/0004-sandbox-wire-recovery-review.md)
and [Phase 4 offline acceptance matrix](phase-four-acceptance.md).

Local evidence: 81 new cases, 2,110 full-suite tests; lint/format/strict mypy pass.
The existing 18 isolation scenarios/profile/oracles are unchanged and stay NOT_RUN.
The offline foundation is reviewed for continued development; full Phase 4/FR-05/
S05/G3 and E2E-06/AT-06 are NOT ACCEPTED. No daemon, image build/pull, submitted
host/container execution or actual recovery/cleanup/isolation probes were run.
Durable ownership/generation, authenticated recovery/adoption, simultaneous restart,
real runner/bridge, filesystem artifacts and production policy/budgets remain open.

The proposed auth/ownership design is implemented as P4-05 below.

## P4-05 authenticated bridge and ownership/reconciliation design

Mandatory service-auth/policy/observer/journal ports, an execution-disabled intent
state machine and a local SQLite reference are implemented. The mock credential
registry supplies identity rather than client claims; run and owner cleanup scopes
are separate, plan grants exact and authority rechecked after observer callbacks.
Records/events commit together with revision CAS, pinned store identity and fenced
sessions. Reopen/takeover quarantines unresolved ownership; no automatic replay or
adoption follows. See [design and gates](sandbox-bridge.md) and
[ADR 0005](adr/0005-authenticated-bridge-ownership-design.md).

Local evidence: 109 new cases, 2,219 full-suite tests; lint/format/strict mypy pass.
Persistence evidence is local file reopen and transactional failure/CAS tests,
not power-loss or actual runtime recovery. No production auth verifier/listener,
effect consumer, daemon connection, runner or submitted code execution was added.
The prior mock runtime remains separate; all 18 isolation scenarios stay NOT_RUN.
Full Phase 4/FR-05/S05/G3 and E2E-06/AT-06 remain NOT ACCEPTED.

The proposed wire/recovery review is implemented as P4-06 below.

## P4-06 bridge wire/effect-consumer boundary and recovery review

Strict mock-only HTTP requests return redacted disabled receipts. Internal intent
review rechecks current identity/policy/session/revision without consuming or
dispatching. Publication verifies exact journal receipt/read-back and fresh authority.
Current owner cleanup credentials can inspect status after token loss, without
recovering secrets or obtaining mutation authority. Lost replies never retry effects.
Uncertain commit/failed rollback retires the local SQLite connection; explicit
pinned reopen/takeover validates audit/root/FK coherence and quarantines obligations.
See [wire/recovery decisions](sandbox-bridge-review.md) and
[ADR 0006](adr/0006-bridge-wire-recovery-review.md).

Local evidence: 80 new regressions, 2,299 full-suite tests; lint/format/strict mypy
pass. Twelve cases reproduced on P4-05 baseline, two further storage inconsistencies
before their fixes. The runtime RPC/profile and 18 NOT_RUN isolation scenarios are
unchanged. Production auth/listener, durable consumer claim/backend fencing,
vault/adoption, real storage crash/restore and end-to-end runtime restart remain
unimplemented/unaccepted. Full Phase 4/FR-05/S05/G3 and E2E-06/AT-06 stay open.

The proposed durable fake-effect task is implemented as P4-07 below.

## P4-07 durable effect admission/outcomes and fake backend fencing

An explicit new-file SQLite extension persists unique lease/effect admission,
DISPATCHING, bounded history and APPLIED/UNKNOWN/ABORTED outcomes. A bounded
domain fake consumer rechecks current bridge authority; the backend checks the
live fence/exact ownership/admission and fresh policy inside its synthetic mutation
transaction. Backend receipt commit and consumer acknowledgement are separate,
so lost replies retain evidence without replay. Cleanup-authorized recovery with
the original lease/token records only a stored fake fact or closes admission;
ownership remains sealed/quarantined after takeover. Wire and real execution stay
disabled. See [semantics/recovery](sandbox-effects.md) and
[ADR 0007](adr/0007-durable-fake-effects.md).

Local evidence: 88 new cases, 2,387 full-suite tests; Ruff lint/format and strict
mypy (100 source files) pass. Interruption windows use local close/reopen and
injected faults, not process kill/power loss. No daemon or submitted code ran.
Fake backend effects and fences share SQLite's transaction domain; no distributed
exactly-once or real backend fencing acceptance is implied. The profile and 18
NOT_RUN isolation scenarios remain unchanged. Production auth/listener, remote
fenced effects/outcome lookup, vault/adoption/restore, real runner/isolation and
supervisor restart remain open; full Phase 4/FR-05/S05/G3 and E2E-06/AT-06 stay
NOT ACCEPTED. Live BNPL/auth/SELECT-only credentials and Ollama gates are unchanged.

## P4-08 durable fake-effect failure/recovery review

Terminal completion/recovery now requires exact fenced read-back. Pending task
cancellation is checked before fake mutation/publication and error normalization;
elapsed deadline is rechecked after the last synchronous review. Issued snapshots
must match ownership history, and an observed START needs matching APPLIED CREATE
resource evidence on decode/recovery/takeover. No schemas, capacities, execution
flags or wire operations changed. See [review and matrix](sandbox-effects-review.md)
and [ADR 0008](adr/0008-durable-effect-recovery-review.md).

Local evidence: 38 new cases; 2,425 full-suite tests pass with Ruff lint/format and
strict mypy (100 source files). Twelve cases failed on P4-07 baseline `826de9c`;
three more cancellation/error cases failed during follow-up before their fix.
The additional matrix covers START interruption windows, read-back authority/
storage/epoch failures and lost begin/read/recovery commit acknowledgements.
The profile and all 18 isolation scenarios remain unchanged/NOT_RUN. This accepts
only the reviewed local synthetic foundation. Real backend fencing/outcomes,
production auth, actual crash/restore, runner/isolation and full runtime restart
remain open; Phase 4/FR-05/S05/G3 and E2E-06/AT-06 are NOT ACCEPTED. Live BNPL/
schema/auth/SELECT-only credentials and live Ollama gates are unchanged.

## P4-09 independent fake backend fencing and outcome lookup

The new backend owns a separate pinned SQLite file, epoch, accepted attempts,
outcome history and tenant/execution/effect tombstones. It never opens the ownership
journal. Registration/apply and scoped lookup use mandatory fresh mock workload
authority plus the original lease/token. Journal A caches acknowledgements, never
infers absence from local rows and refuses legacy co-located apply/recovery paths.
Backend-first quiesce→ownership claim→activate is serialized in local composition;
uncertain/missing/contradictory outcomes deny publication without replay.
See [semantics and boundaries](sandbox-independent-backend.md) and
[ADR 0009](adr/0009-independent-fake-backend.md).

Local evidence: 78 new cases; 2,503 full-suite tests pass, with Ruff lint/format and
strict mypy (106 source files). Tests cover journal-independent lookup, backend-only
reopen, five interruption windows, stale epochs/activation, lost replies/commit
acknowledgements, in-flight revoke/cancel, scope/token checks, replacement-service
replay, capacities, divergence and single-process concurrent bootstrap. Three
implementation gaps were reproduced before their fixes. No daemon or submitted
code ran. The profile and 18 NOT_RUN isolation cases are unchanged. Real backend
controls, multi-process coordinator lease, production auth, actual crash/restore,
runner/isolation/artifacts and supervisor integration remain open; full Phase 4/
FR-05/S05/G3 and E2E-06/AT-06 are NOT ACCEPTED. Live BNPL/schema/auth/SELECT-only
credentials and live Ollama gates remain unchanged.

## P4-10 independent fake backend failure/recovery review

Backend reply publication now reads back committed evidence, checks the native
fence after the final read COMMIT and reauthenticates current service/owner/lease.
Activation validates all backend evidence before enabling ACTIVE. Recovery looks
up B first: known terminal A requires the same terminal source fact; missing,
pending or conflicting B is preserved rather than reconstructed. Direct backend
close enforces the same restriction. Pending cleanup remains bounded/authorized;
acknowledgement and lookup validate full owner/lease provenance.
See [review and recovery decisions](sandbox-independent-recovery.md) and
[ADR 0010](adr/0010-independent-backend-recovery-review.md).

Local evidence: 44 new cases; 2,547 full-suite tests pass, with Ruff lint/format and
strict mypy (106 source files). Twenty-five cases fail on baseline `ffd05e4`; six
more were reproduced before follow-up fixes. Thirteen additional cases cover
compatible recovery and failed read-back acknowledgements. Existing P4-09 oracles
are unchanged. Faults model local SQLite/auth windows, not actual crashes or
distributed atomicity. No daemon or submitted code ran. Schemas/wire/profile and
18 NOT_RUN isolation cases are unchanged. Multi-process coordination, production
auth, real backend/runner/isolation, actual crash/restore and supervisor integration
remain open. Full Phase 4/FR-05/S05/G3 and E2E-06/AT-06 remain NOT ACCEPTED;
live BNPL/auth/read-only credentials and Ollama gates remain unchanged.

## P4-11 local interprocess fake-backend bootstrap coordinator

An optional third pinned SQLite file holds one writer transaction across backend
quiesce→ownership claim→backend activate. The app checks config/pair pins before
mutation and retained lock/pins at step boundaries. Acquisition waits are bounded;
there is no TTL theft, retry loop or fallback. Ambiguous acquisition/release retires
the handle; failed release suppresses the response without rolling back A/B facts.
The smoke provisions/reopens C; legacy callers without an explicit coordinator
remain single-process only. Backend lookup needs neither A nor C and current run/
cleanup authorization remains mandatory. See [design/recovery](sandbox-coordinator.md)
and [ADR 0011](adr/0011-local-bootstrap-coordinator.md).

Local evidence: **42 new cases; 2,589 full-suite tests pass**, Ruff lint/format and
strict mypy (107 source files). Three spawned metadata-process cases verify held
lock contention, normal/abrupt helper exit and paused cross-process bootstrap.
The rest cover provisioning/pins/budgets/corruption, failure/cancellation/lost-lock
boundaries, uncertain acquisition/release and source/auth independence. No Docker
or submitted code ran. Only same-file/pins cooperating local processes are covered;
network/multi-host/distributed leases, bypassing callers and hostile/coherent
storage rollback remain outside acceptance. A/B/wire/profile and 18 NOT_RUN
isolation scenarios are unchanged. Production auth, real backend/runner/isolation,
actual crash/restore and full supervisor recovery remain open. Full Phase 4/FR-05/
S05/G3 and E2E-06/AT-06 are NOT ACCEPTED; live BNPL/auth/read-only/Ollama gates
are unchanged.

## P5-01 authorized exact read-cache foundation

Core now defines typed read-only cache context/key/value/entry, bounds and policy/
cache ports. The gateway implementation is an ephemeral LRU with exact provenance,
monotonic TTL, scoped invalidation and bounded encoded bytes. Current tenant/user/
role/scope/source/snapshot/date permission is checked before access and again at
publication/write. Principal and permission revision separate keys, so revoke/
regrant cannot resurrect old results. There is no producer execution, side-effect
receipt cache, fuzzy matching or automatic fallback. Apps explicitly composes
synthetic grants/FakeLLM; prior RAG vector caching and all real gates are unchanged.
See [design and limits](cache.md) and [ADR 0012](adr/0012-authorized-exact-cache.md).

Local evidence: **127 new tests; 2,716 full-suite tests pass**, Ruff lint/format and
strict mypy (111 source files). The gateway dependency guard is extended as well.
Four last-clock cancellation/invalidation gaps
were reproduced before their follow-up fix. This implements an offline subset of
GAT-01/02/03/04 and local GAT-07; it does not accept Redis/network failures, full
E2E cache use or claim benchmark savings. Router/allowed-model fallback, semantic
cache, source/auth production adapters, task-wide budget and worker/API integration
remain pending. Full Phase 5/S07/FR-07/G4 is PENDING; starting this offline work does
not close G3 or any provider/BNPL/runtime/isolation gate. No Docker or submitted code
ran; all 18 runtime isolation scenarios remain NOT_RUN.

## P5-02 policy-first model routing foundation

Core defines pinned targets, bounded catalogs/request/estimates, current routing
authorization and selected/no-route decisions. Gateway filters exact target/data
permissions before capability, configured quality/latency and estimated cost;
restricted data remains local. Fixed Decimal arithmetic and stable tie-breaking
produce reproducible metadata choices. Selection/check reauthorize, bind the same
fresh request/catalog and reject stale revoke/regrant or nonoptimal/foreign choices.
The explicit apps smoke contains only synthetic metadata and makes zero provider
calls. Existing Ollama, cache and harness compositions stay unchanged.
See [semantics/limits](routing.md) and [ADR 0013](adr/0013-policy-first-model-routing.md).

Local evidence: **73 new cases; 2,789 full-suite tests pass**, Ruff lint/format and
strict mypy (115 source files). Tests cover forbidden cheapest targets, residency,
identity/data grants, all no-route categories, unknown estimates, boundary budgets,
Decimal/tie determinism, current catalog/request binding, revoke/regrant, policy
failures and actual task cancellation. This accepts only the offline GAT-05 subset.
Estimates are not measured quality/latency/cost or reservation bounds. Provider
dispatch/fallback, budget reservation/settlement, source/data/endpoint production
validation and live benchmarks remain pending. GAT-06/E2E-07/AT-07 and full Phase 5/
S07/FR-07/G4 are PENDING. G3 and all prior live gates stay open; the 18 isolation
scenarios remain NOT_RUN. No Docker or submitted code ran.

## P5-03 bounded fake dispatch/fallback and local reservation

Core adds scoped budget/reservation, synthetic single-attempt binding and result
contracts. Gateway atomically holds calls/tokens/USD under expected budget revision,
rechecks explicit dispatch permission, invokes one fake target, settles known/unknown
usage, and reselects under fresh policy/budget only on explicit transient failure.
Each target is tried once per invocation, at most four calls. Reserved work can be
refunded only before acceptance; incurred/unknown/late/revoked outcomes remain charged.
Invalid/over-bound usage blocks the task ledger and in-flight success publication.
Apps wraps the existing FakeLLMProvider, with no new real-provider client.
See [accounting/recovery limits](fake-dispatch.md) and [ADR 0014](adr/0014-bounded-fake-dispatch.md).

Local evidence: **94 new cases; 2,883 full-suite tests pass**, Ruff lint/format and
strict mypy (120 source files). Tests cover contract limits, exact state transitions,
atomic/concurrent reservations, no dispatch without capacity/explicit grant, each
fallback condition, conservative unknown/invalid/overrun usage, scope/input/provider
binding, revocation, actual cancellation/timeout, no-yield/cancel-suppressing late
completions and shared-task blocked publication. Only the local fake GAT-06 subset
is implemented. Production identity/source/data/token/endpoint validation, real
provider dispatch, durable/distributed reservation/recovery, idempotency and worker/
cache integration remain pending. E2E-07/AT-07/BEN and full S07/FR-07/Phase 5/G4
are not accepted; previous live gates and G3 remain open, 18 isolation scenarios
remain NOT_RUN. No Docker or submitted code ran.

## P5-04 offline cache/router/fake-dispatch failure review

The review adds **52 cases**, including **42 reproduced baseline failures** and
10 compatibility/composition controls. Cancellation is preserved when policy/clock
checks fail; BUDGET_EXCEEDED cannot be downgraded by later verification failures.
Core and ledger share exact settlement math, and result validation rejects reused
receipt IDs or task charges below local attempts. Valid zero/partial/unknown and
overrun evidence remains decodable. Synthetic cross-module composition stays in
tests, with no automatic production cache/dispatch wiring.

Local evidence: **2,935 full-suite tests pass**, including **346 focused P5 cases**;
Ruff lint/format and strict mypy (120 source files) pass. Existing schema fields,
versions, limits and prior fixtures/oracles remain unchanged. See the
[offline acceptance matrix](phase-five-acceptance.md) and
[ADR 0015](adr/0015-phase-five-failure-review.md).

Only named offline subsets are accepted. Full Phase 5/S07/FR-07/G4,
E2E-03/AT-03/E2E-07/AT-07/BEN, live auth/source/provider/BNPL credentials,
Redis/semantic cache, durable/distributed budget/recovery, idempotency and worker/
API/cache integration remain pending. G3 remains open and all 18 runtime isolation
scenarios stay NOT_RUN. No Docker or submitted code ran.

## P6-01 shared verification and independent structured-summary checker

This local Phase 6 breakdown implements an EVAL-01 subset using synthetic BNPL
per-currency summaries. Core defines explicit scope/claim/reference/check/report
contracts; evaluation compares schema, source/query/evidence pins, complete data,
rows, currency and integer minor-unit/flagged totals. An injected source resolves
independent gold without candidate access and rechecks current authority before
comparison/release. Only all nine checks PASS yields PASSED; missing data remains
INCOMPLETE, and deterministic failure cannot be overridden by a judge vote.

Apps composes the original pinned independent oracle with the existing read-only
synthetic MCP producer. Existing MCP DTOs, fixtures/oracles and harness/provider
paths are unchanged. Candidate provenance must explicitly supply every pin,
including defaulted MCP schema/manifest versions. No judge/repair/provider call or
worker/API task-publication path is added. See [scope and limits](verification.md)
and [ADR 0016](adr/0016-deterministic-summary-verification.md).

Local evidence: **104 new cases; 3,039 full-suite tests pass**. Ruff lint/format,
strict mypy (124 source files) and the 117-case focused/architecture suite pass.
Only the named offline subset is implemented. The 120-task/80–40 dev/held-out
set, full task runner/metrics, repair, semantic/artifact checks, B0–B3/ablations,
live auth/oracle/BNPL/schema/read-only credentials and measured benchmarks remain
pending. Full Phase 6/S08/FR-08/G5 and E2E/AT/BEN are not accepted. G3/G4 and all
prior real gates remain open; 18 isolation scenarios stay NOT_RUN. No Docker or
submitted code ran.

## P6-02 bounded fake repair and fresh verification

This EVAL-02 subset adds core bounded repair contracts and an evaluation-domain
verify/repair/reverify loop. Apps composes a single local FakeDispatchProvider,
existing BoundedFakeDispatcher (one attempt, no fallback) and retained local task
ledger. Current oracle/repair/dispatch permission is checked at actual dispatch
boundaries. Only a fresh passed candidate is returned; missing or untrusted
evidence, repeated output, limits and deadlines stop without failed candidate data.
The reference/principal/scope stay fixed, and no independent gold enters model
messages. No duplicate budget engine or new real-provider path is added.

Baseline `894ae93` includes later demo/conversation/local Compose work and has
3,452 collected tests. P6-02 adds **83 cases** (13 contracts,31 unit,39 integration);
the focused Phase6/architecture suite has **200 passing cases** and strict mypy
checks 147 source files. Full local suite: **3,534 passed,1 skipped**
(existing built-container acceptance needs STAGING_TEST_IMAGE); Ruff lint/format,
mypy, build and wheel smoke pass. See [repair scope/limits](summary-repair.md),
[test plan](test-plan.md) and [ADR0017](adr/0017-bounded-summary-repair.md).

Scripted fake correction is not measured model repair quality. Real repair,
production identity/oracle/data, task publication/state integration, durable/
distributed budgets and recovery, semantic/artifact verification and full G5/
held-out/benchmark acceptance remain pending. Prior local live/Compose acceptance
is preserved separately; P6-02 composition connects to no Docker daemon/Ollama
and executes no submitted code. All 18 sandbox
isolation scenarios remain NOT_RUN.

## P6-03 versioned summary-conformance evaluation

This offline EVAL-03/04/05 subset adds typed public synthetic dev data/config,
independent per-case outcome labels, source/family/input leakage guards, a bounded
one-system runner and an external dataset/config report reader. Apps composes the
actual deterministic summary verifier with fresh synthetic authorities; case
expected status/check/error labels never enter the evaluated input. Failures and
case timeouts remain in denominators; missing usage and zero denominators remain
unknown/null. Shared run expiry cannot publish a complete report from a prefix.

The 16-case fixture has 3 valid, 10 rejected, 1 incomplete and 2 denied inputs. The
observed smoke matches 16/16 known conformance labels with zero model/tool calls;
this is not a financial-answer, model-quality or held-out benchmark. Existing
BNPL/retrieval fixtures and live demo/Compose evidence remain unchanged. See
[scope/labels/limits](summary-evaluation.md) and
[ADR0018](adr/0018-summary-conformance-evaluation.md).

Baseline `6b6e56e`: 3534 passed, 1 existing opt-in image skip. P6-03 adds 83 tests
(32 contracts, 39 unit, 12 integration); the focused suite plus architecture has 96
passing tests. Full local suite: **3,617 passed, 1 skipped** (existing image gate
requires STAGING_TEST_IMAGE); Ruff lint/format, strict mypy (151 source files),
build and wheel smoke pass. Full task/repair evaluation,
120-task 80/40 held-out data, B0-B3/ablations, representative real models, production
source/auth/oracle, semantic/artifact verification and full Phase6/S08/FR08/G5/
E2E/AT/BEN acceptance remain pending. P6-03 composition uses no Docker daemon,
Ollama or submitted code. All 18 sandbox isolation scenarios remain NOT_RUN.

## P6-04 Phase 6 failure review and offline acceptance matrix

This local review covers P6-01 structured summaries, P6-02 bounded fake repair and
P6-03 public conformance evaluation. It adds **34 regression cases**, with **21
failures observed on baseline e181de5 before fixes** and thirteen further admission,
error and compatibility controls. Final repair result decoding and final external
report reading now remain inside elapsed-deadline/cancellation guards. A saved
repair history cannot continue past unsafe evidence or a repeated failed candidate.
Each fake reply is admitted before advancing, with retained ledger/scope/budget,
revision progress, unique local receipts and cumulative charge coverage. Malformed
evaluation envelopes keep valid incurred usage while still failing the row.

Only three production modules change; fields/versions/limits, fixtures/oracles,
pinned public dataset/config and live compositions are unchanged. Other task work
may settle unused capacity, so global tokens/USD are not incorrectly required to
increase. The focused Phase 6/architecture suite has **317 passing tests**; Ruff
lint/format and strict mypy (151 source files) pass. Full local suite: **3,651
passed, 1 skipped** (existing built-container gate needs STAGING_TEST_IMAGE);
build and all three wheel smokes pass. See the
[offline acceptance matrix](phase-six-acceptance.md) and
[ADR 0019](adr/0019-phase-six-failure-review.md).

Only named offline subsets are accepted. Full Phase 6/S08/FR-08/G5, full task/repair
evaluation, 120-task unseen held-out data, representative model/quality/billing,
production auth/oracle/BNPL, durable worker/budget/recovery, semantic/artifact
verification and E2E/AT/BEN remain pending. Prior local live/Compose acceptance
stays separate; all eighteen sandbox isolation scenarios remain NOT_RUN. This
review adds no Docker daemon/Ollama connection or submitted code execution.

## P7-01 scoped task lifecycle foundation

The first local Phase 7 breakdown implements shared task lifecycle contracts,
authorized metadata transitions and a bounded in-memory repository with atomic
expected-revision CAS. Task/snapshot/prompt/model/config/verifier pins and event
prefixes cannot change on update. Generic commands cannot request success; an
injected mandatory verifier binds its outcome to exact candidate/manifest/actor.
PASSED commits SUCCEEDED with the candidate; FAILED/INCOMPLETE never publish it.
Saved successful data is freshly verified and source/task-authorized on read.

Apps composes the existing independent P6-01 summary verifier and explicit
synthetic task policy. No model/tool/runtime is dispatched. The P1-06 smoke and
live API/conversation/worker paths are unchanged. A committed cancel defeats a
completion's stale revision; two completions may both verify but only one commits.
Unknown write outcomes are not replayed or assumed rolled back. One terminal-event
slot is reserved so bounded metadata history cannot consume cancellation capacity.

Baseline `325ef72`: 3,651 passing tests plus one opt-in image skip. P7-01 adds
**118 cases** (59 contract, 12 repository unit, 47 integration); focused with
architecture: **131 passed**. Ruff lint/format and strict mypy (156 source files)
pass. Full local suite: **3,769 passed, 1 skipped** (existing image gate requires
STAGING_TEST_IMAGE); build and new/old wheel smokes pass. See
[lifecycle scope/state/failure semantics](task-lifecycle.md),
[test plan](test-plan.md) and [ADR 0020](adr/0020-task-lifecycle-foundation.md).

This accepts only a metadata lifecycle foundation. Full Phase 7/S09/FR-09/G5,
worker lease/heartbeat/fencing, durable checkpoints/recovery/resume, retry/
approval/hooks, artifact publication and real action/budget/identity integrations
remain pending. WAITING_APPROVAL/RETRY_PENDING paths are unsupported. Metadata
CAS is not exactly-once work or ownership across stores/processes. Prior local
live/Compose evidence remains separate; all eighteen isolation scenarios retain
NOT_RUN. This composition opens no daemon/model connection or submitted code path.


## P7-02 pinned local durable task metadata

The next local design breakdown implements the TaskRepository port with an apps
SQLite reference. Explicit exclusive provisioning and trusted store/limits pins
prevent silent recreate/repair. Whole-record transactions preserve manifest,
event prefix, revision, verifier outcome and successful result atomically. Shared
bounds preserve P7-01 behavior; same-file interprocess CAS/capacity is tested.

Reopen validates schema, pins and all bounded rows. Corruption/lock/storage failure
blocks access; uncertain commit retires the instance without retry. Local child
process exits before/after COMMIT demonstrate rollback versus retained metadata.
Current source/task authority and fresh result verification remain in TaskLifecycle;
reopen never reconstructs authorization. A synchronous late commit may persist
while the lifecycle suppresses its reply on timeout/cancellation.

Baseline `8e223f8`: 3,769 passed and one opt-in image skip. P7-02 adds **62 cases**;
focused with existing lifecycle/store/contracts/architecture: **193 passed**.
Full suite: **3,831 passed, 1 skipped**; Ruff lint/format and strict mypy
**158 source files** pass. The opt-in built-container gate still requires STAGING_TEST_IMAGE.
See [scope, failure semantics and gates](task-store.md), [test plan](test-plan.md)
and [ADR 0021](adr/0021-local-durable-task-metadata.md).

Only local metadata persistence/CAS is accepted offline. PostgreSQL/migrations,
worker lease/heartbeat/fencing, execution checkpoints/resume, real side-effect
recovery/budgets, approval/retry/hooks, artifacts and full Phase7/S09/FR09/G5/
E2E/AT/BEN remain pending. Prior local live/Compose evidence is separate; eighteen
sandbox isolation cases remain NOT_RUN. No model/daemon connection or submitted
runtime code is executed by this composition.
