# Architecture

## Scope and status

AegisAI is a modular monolith with a dedicated worker planned for background work.
P1-01 implements settings and HTTP liveness; P1-02 adds shared data contracts,
state vocabulary and typed errors in `aegis.core` (see [contract reference](contracts.md)).
P1-03 adds the provider port, fake implementation and OpenAI SDK adapter, tested
offline. Other modules, worker runtime and runtime integration remain planned.
Ollama now provides local generation by default through `apps.llm`; OpenAI is an
optional backend. This does not add task submission or agent execution to the API.
P1-04 adds bounded retry and per-generation usage accounting to composed Ollama
generation; live provider acceptance remains pending.
P1-05 implements in-memory prompt registration, pin/render and local schema validation.
P1-06 adds an explicit offline harness smoke composition with fake ports and per-run
budget/trace. It is not wired to API or worker transport.
P1-07 adds unit fault/regression review and safe validation at CLI/retry boundaries;
it introduces no new runtime component or infrastructure connection.
P2-01 adds a pure ingestion/chunking pipeline and local in-memory version publisher.
P2-02 adds authorized lexical reads/citations. P2-03 adds bounded embeddings/hybrid
retrieval, explicit tenant/model routes and snapshot checks across awaits. P2-04
adds local reranking and bounded citation-based context with point-of-use access
checks; [context-to-generation composition](context.md) is fake-only. Production
model/API/worker/harness integration and learned-reranker evaluation remain open.
P2-05 adds synthetic retrieval ground truth and a bounded evaluation runner through
injected system ports; [evaluation architecture](retrieval-evaluation.md) distinguishes
fixture smoke from live/held-out quality evidence. P2-06 adds [exact-source excerpt
verification/publication checks](answers.md), separate from semantic answer verification.
P2-07 reviews the failure boundaries and [offline acceptance matrix](phase-two-acceptance.md);
it adds no runtime service or production wiring.
P3-01 adds [internal MCP ports and a fake read-only gateway](mcp.md), with explicit
allowlist/pins/schema checks and per-call authorization; real MCP/BNPL remains planned.
P3-02 adds an opt-in [HTTP transport adapter](mcp-http.md) behind MCPClient, tested
with mock JSON/SSE responses; live compatibility/auth and BNPL integration stay open.
P3-03 adds [versioned synthetic BNPL manifests and business tools](bnpl.md) with
server-side date/row/column limits. Domain policy remains authoritative; the HTTP
contract path still uses MockTransport exclusively.
P3-04 adds [optional local ref publication/resolution](data-refs.md) after validated
tool output. Current tenant/snapshot policy is checked before body access and again
at release; no remote ref, durable store or production consumer integration is added.
P3-05 reviews these [offline acceptance boundaries](phase-three-acceptance.md),
hardens projected cell schemas and error/accounting paths, and adds cross-module
failure tests. It introduces no new transport, backend or production service.
P4-01–05 add sandbox fake/design/mock supervision, inert runner framing and a
separate authenticated intent/local journal reference. P4-06 adds
[mock receipt-only bridge wire and recovery review](sandbox-bridge-review.md),
current internal no-dispatch review and explicit pinned storage recovery.
Real effects, production authentication and all runtime isolation gates stay open.
P4-07 adds a [durable synthetic effect consumer/backend reference](sandbox-effects.md),
separate from the unchanged bridge wire and mock supervisor/runtime RPC.
P4-08 reviews [fake effect failure/recovery and terminal publication](sandbox-effects-review.md)
with pending-cancel/deadline guards, exact effect read-back and cross-history checks.
P4-09 adds [independent fake backend fencing/outcome lookup](sandbox-independent-backend.md),
using two pinned files with backend-first bootstrap and explicit divergence handling.
P4-10 reviews [independent backend failure/recovery](sandbox-independent-recovery.md):
post-COMMIT read-back/fence/auth gates, pre-activation evidence validation, full
owner/lease binding and terminal contradiction rejection without recreating authority.
P4-11 adds [local interprocess bootstrap coordination](sandbox-coordinator.md) in
apps, through an explicitly selected third pinned file C. A single C writer
transaction spans B→A→B; independent backend operations never need C or A.
P5-01 adds [typed exact read caching](cache.md) in core/gateway, with mandatory
current policy checks, bounded in-memory LRU/TTL and explicit fake-only composition.
It does not wire cache to existing RAG/MCP/harness or add a router/Redis client.
P5-02 adds [policy-first metadata routing](routing.md), with exact target/data
allowlists before estimate ranking and fresh authorization at selection/check.
It adds no provider execution, reservation/fallback or cache/harness integration.
P5-03 adds [bounded fake dispatch and local task reservation](fake-dispatch.md)
through a separate fake-only port and explicit dispatch permission. Budget holds
are atomic locally; current policy and remaining capacity guard every fallback.
No existing live provider, cache/API/worker/harness composition is wired to it.
P5-04 [reviews failures offline](phase-five-acceptance.md): cancellation guards on
failed policy/clock checks, monotonic budget blocks and shared exact receipt/result
validation. The review adds no production composition or external adapter.
P6-01 adds an [independent structured-summary verifier](verification.md) in core/
evaluation. Apps supplies a scoped synthetic oracle authority and explicitly
composes it with the existing MCP producer; the evaluation domain does not import
MCP/apps or fetch data. Full task/semantic/live verification remains pending.
P6-02 adds [bounded fake summary repair](summary-repair.md) through core ports;
apps composes existing gateway reservations, one local fake provider and current
oracle/dispatch checks. Live demo/conversation and task-publication paths are unchanged.
P6-03 adds [public summary-verifier conformance evaluation](summary-evaluation.md):
typed independent outcome labels, split guards, bounded oracle-free trials,
explicit metrics and an externally pinned report reader. Apps composes the actual
P6-01 verifier; no model or task-production path is added.
P6-04 [reviews offline release/history/accounting boundaries](phase-six-acceptance.md).
It adds no module/service: final result/report validation stays inside deadline/
cancel guards, repair replies are admitted before advancing, and malformed
evaluation output preserves valid usage while still failing the case.
P7-01 adds [scoped task lifecycle metadata](task-lifecycle.md) in core/harness:
immutable pins/history, local expected-revision CAS, mandatory completion verification
and current access checks. Apps explicitly composes the P6-01 verifier and synthetic
policy. The old smoke and live API/conversation/worker paths stay unchanged.
P7-02 adds an [apps-owned local SQLite reference](task-store.md) behind the same
repository port: explicit pinned reopen and transactional metadata CAS/capacity
across cooperating processes. PostgreSQL/worker/checkpoint/action recovery stays pending.
The product is a reusable agent harness.

## High-level design

```mermaid
flowchart TD
    Client[Local HTTP client] --> API[apps.api: implemented composition root]
    API --> Health[GET /health: implemented liveness]
    API --> Config[aegis.core: implemented settings]
    API -. future wiring .-> Harness[aegis.harness: implemented offline smoke loop]
    Smoke[apps.smoke: explicit offline composition] --> Harness
    Worker[apps.worker: planned composition root] -. future wiring .-> Harness
    Worker -. future configuration .-> Config
    Harness -. future runtime wiring .-> LLM[apps.llm: implemented provider composition]
    CLI[Explicit generation CLI or helper] --> LLM
    LLM -->|Ollama default| Retry[Bounded retry: one deadline and per-attempt usage]
    Retry --> Native[apps.adapters.ollama: one HTTP attempt]
    Native -->|explicit invocation| Local[Ollama server: live verification pending]
    Retry --> Report[Response or typed error: aggregate usage and attempts]
    LLM -->|explicit fake selection| Fake[Scripted fake: one attempt]
    LLM -->|explicit cloud selection| Cloud[Optional OpenAI adapter: one attempt]
    Harness -->|single-attempt injected fake| Fake
    Harness --> Prompts[aegis.prompts: implemented registry and render]
    Harness --> Ledger[Per-run budget reservation and content-free trace]
    Harness --> Synthetic[Fake policy / addition tool / deterministic verifier]
    Caller[Explicit in-process prompt caller] --> Prompts
    Prompts --> Bundle[PromptBundle: reference / messages / schema / render hash]
    Harness -. future context wiring .-> RAG[aegis.rag: ingestion and authorized lexical/hybrid reads]
    Ingest[apps.rag_smoke: explicit synthetic ingestion] --> RAG
    Reads[apps.retrieval_smoke: authorized reads and citations] --> RAG
    RAG --> Versions[In-memory versions and current ACL overlay]
    Hybrid[apps.hybrid_smoke: synthetic vectors] --> RAG
    RAG --> Snapshot[Authorized snapshot: tenant / ACL / as_of / revision]
    RAG --> Embed[Injected EmbeddingProvider: fake or native Ollama]
    Embed --> Vectors[Validated same-space vectors: bounded LRU]
    RAG --> Fusion[Lexical + cosine ranks: RRF and exact citations]
    ContextSmoke[apps.context_smoke: fake-only composition] --> Hybrid
    ContextSmoke --> Context[ContextBuilder: local rerank and bounded selection]
    Fusion -->|citations| Context
    Context --> Evidence[Atomic canonical evidence read and snapshot checks]
    Evidence --> Versions
    Context --> Data[Materialize: re-authorized user JSON with exact citations]
    Data -->|fake-only smoke| Fake
    AnswerCLI[apps.answer_smoke: one fake structured draft] --> Excerpts[ExtractiveAnswerVerifier]
    Excerpts -->|materialize through core port| Context
    AnswerCLI --> Fake
    Fake -->|untrusted JSON in excerpt smoke| Excerpts
    Excerpts --> Release[Exact excerpts / canonical citations / fresh publication checks]
    Harness -. future runtime wiring .-> MCP[aegis.mcp: fake read-only gateway]
    MCPCLI[apps.mcp_smoke: synthetic metadata only] --> MCP
    MCP --> MCPPins[Application-approved bindings and descriptor pins]
    MCP --> MCPPolicy[Tenant / role / scope / snapshot / current revision]
    MCP --> MCPFake[Injected FakeMCPClient: scoped in-memory fixtures]
    MCP --> MCPAudit[Bounded metadata-only audit; failure blocks release]
    MCP -->|injected client in contract tests| MCPHTTP[apps.adapters.mcp_http: pinned HTTP translation]
    MCPHTTP -->|offline verification| MCPMock[HTTPX MockTransport: JSON / SSE fixtures]
    BNPLSmoke[apps.bnpl_smoke: explicit synthetic composition] --> MCP
    MCP -->|injected client| BNPLTools[SyntheticBNPLClient: manifest / summary / flagged list]
    BNPLTools --> BnplSnapshots[Immutable tenant and snapshot data: checksums / coverage / minor units]
    MCP -->|opt-in after validation| RefStore[Bounded in-memory result registry: bytes and scoped descriptor]
    Consumer[Explicit current-principal data consumer] --> Resolve[Gateway resolve_data: current scopes / grants / pin]
    Resolve -->|authorized read and checksum/schema validation| RefStore
    Harness -. future runtime wiring .-> Sandbox[aegis.sandbox: bounded scripted fake]
    SandboxCLI[apps.sandbox_smoke: explicit offline composition] --> Sandbox
    Sandbox --> SandboxPolicy[Injected task / tenant / snapshot grants and revision fence]
    Sandbox --> SandboxFixtures[Trusted finite script: no code execution]
    Sandbox -->|in integration tests: current-principal refs| Resolve
    DesignCLI[apps.sandbox_design: disabled profile and NOT_RUN inventory] --> LaunchDesign[Validated versioned design bundle]
    LaunchComposition[Explicit offline test composition] --> Planner[aegis.sandbox: pure launch planner]
    Planner --> Preview[apps.adapters.sandbox_docker: JSON preview only]
    RuntimeCLI[apps.sandbox_runtime_smoke: explicit mock lifecycle] --> Supervisor[aegis.sandbox: bounded supervisor / ownership ledger]
    Supervisor --> RuntimePort[Core restricted SandboxRuntimeTransport]
    RuntimePort --> RuntimeClient[apps MockLauncherRuntimeClient: HTTPX MockTransport only]
    RuntimeClient --> RuntimeMock[In-memory launcher: no Docker or code execution]
    RuntimeClient --> RunnerCodec[aegis.sandbox: bounded inert runner frame codec]
    RuntimeMock --> RunnerCodec
    BridgeDemo[apps.sandbox_bridge_design: offline metadata reference] --> BridgeDesign[aegis.sandbox: authenticated disabled intent planner]
    BridgeDesign --> BridgeAuth[Mandatory auth / exact plan policy / trusted observer ports]
    BridgeWire[apps MockBridgeWireClient/Server: MockTransport only] --> BridgeDesign
    BridgeWire --> BridgeReceipt[Redacted receipt: execution/dispatch disabled]
    IntentReview[Internal fresh intent review: NO_DISPATCH] --> BridgeDesign
    BridgeDesign --> JournalPort[Core ownership journal port]
    JournalPort --> JournalSQLite[apps SQLite reference: CAS / events / fenced sessions]
    EffectsCLI[apps.sandbox_effects_smoke: offline lost-reply recovery] --> FakeConsumer[aegis.sandbox: bounded fake effect consumer]
    FakeConsumer --> BridgeDesign
    FakeConsumer --> EffectPorts[Core synthetic admission / outcome / backend ports]
    EffectPorts --> FakeBackend[apps SQLite fake backend: current fence / authority gate]
    FakeBackend --> EffectsSQLite[New local ownership extension: admission + events + fake receipts]
    FakeConsumer --> TerminalReadback[Fenced exact terminal read-back / fresh authority / cancel and deadline]
    TerminalReadback --> EffectsSQLite
    IndependentCLI[apps.sandbox_independent_effects: serialized local bootstrap] --> IndependentConsumer[aegis.sandbox: independent fake consumer]
    IndependentConsumer --> BridgeDesign
    IndependentConsumer --> AdmissionStore[apps file A: independent admission / acknowledgement cache]
    IndependentConsumer --> BackendPort[Core independent backend fence / register / apply / lookup / close]
    BackendPort --> BackendStore[apps file B: own epoch / attempts / outcomes / tombstones]
    BackendStore --> BackendRelease[P4-10: committed read-back / native fence / fresh authority]
    IndependentConsumer --> RecoveryDecision[P4-10: source lookup first / terminal contradictions denied]
    RecoveryDecision --> BackendPort
    IndependentCLI --> Coordinator[P4-11 explicit file C: local interprocess writer mutex]
    Coordinator --> Handover[Hold across quiesce B / claim A / activate B]
    Handover --> BackendStore
    Handover --> AdmissionStore
    Supervisor -->|fresh input checks in synthetic integration| Resolve
    Harness -.-> Security[aegis.security: planned]
    Harness -. future wiring .-> Gateway[aegis.gateway: exact cache / metadata routing offline]
    CacheCLI[apps.cache_smoke: synthetic grants / FakeLLM] --> Gateway
    Gateway --> CachePolicy[Current cache/source authorization before access and publication]
    Gateway --> ExactCache[Bounded exact LRU / TTL / provenance / scoped invalidation]
    RoutingCLI[apps.routing_smoke: synthetic catalog / no dispatch] --> Router[Policy-first metadata selector]
    Router --> RoutePolicy[Exact target and data-class allowlists / fresh policy]
    Router --> RouteDecision[Known estimate ranking / typed SELECTED or NO_ROUTE]
    RouteDecision -. future reserve and execute .-> Gateway
    DispatchCLI[apps.fake_dispatch_smoke: synthetic-only] --> FakeDispatch[BoundedFakeDispatcher: fresh policy / bounded fallback]
    FakeDispatch --> DispatchBudget[Local task ledger: reserve / accept / settle or refund]
    FakeDispatch --> Router
    FakeDispatch --> FakePort[Core synthetic single-attempt port]
    FakePort --> FakeAdapter[apps FakeDispatchProvider: FakeLLMProvider only]
    Harness -. future task-evaluation wiring .-> Evaluation[aegis.evaluation: retrieval runner and structured-summary verifier]
    EvalCLI[apps.retrieval_eval: explicit offline composition] --> Evaluation
    Evaluation --> EvalPort[Oracle-free RetrievalEvalSystem input]
    EvalPort -->|injected port| EvalPipeline[apps: isolated lexical/hybrid/context trials]
    EvalPipeline --> RAG
    Evaluation --> EvalReport[Counts / macro Recall at 5 / safe failures / manifest]
    VerifyCLI[apps.verification_smoke: explicit synthetic MCP producer] --> SummaryVerify[aegis.evaluation: nine deterministic summary checks]
    SummaryVerify --> ReferencePort[Core independent reference resolve and current check port]
    ReferencePort --> OracleAuthority[apps: pinned independent fixture and synthetic scope grant]
    SummaryVerify --> SummaryReport[PASSED / FAILED / INCOMPLETE; no task publication credential]
    RepairCLI[apps.summary_repair_smoke: explicit offline composition] --> RepairLoop[aegis.evaluation: bounded verify-repair-reverify]
    RepairLoop --> SummaryVerify
    RepairLoop --> RepairPort[Core one-call fake repair port]
    RepairPort --> RepairAdapter[apps: current oracle authority plus explicit repair and dispatch grant]
    RepairAdapter --> FakeDispatch
    LifecycleCLI[apps.task_lifecycle_smoke: explicit metadata composition] --> Lifecycle[aegis.harness TaskLifecycle: policy / state / expected revision]
    Lifecycle --> TaskRepo[Core repository port: scoped immutable task snapshot]
    TaskRepo --> MemoryTasks[Bounded in-memory repository: local atomic CAS]
    TaskRepo --> SQLiteTasks[apps SQLite adapter: pinned local durable metadata and transactional CAS]
    Lifecycle --> CompletionPort[Core completion verifier and current source check port]
    CompletionPort --> LifecycleAdapter[apps adapter: independent P6-01 verifier]
    LifecycleAdapter --> SummaryVerify
    SummaryEvalCLI[apps.summary_eval: pinned public dev fixture] --> SummaryRunner[aegis.evaluation: bounded conformance trials and metrics]
    SummaryRunner --> EvalInput[Core input: scope / principal / candidate; no expected labels]
    EvalInput --> SummaryVerify
    SummaryRunner --> ExternalReport[Report reader: compare internal rows and external dataset/config pins]
    MCP -. controlled tools or APIs, future .-> BNPL[External BNPL_BIG_DATA]
```

Solid arrows represent current behavior; dotted arrows represent intended future
composition, not existing imports or integrations. Provider arrows describe explicit
generation calls tested offline; they do not claim a live server/model was verified.
No broker or task transport has
been selected. P1-01 does not create connections at startup or import time.

## Module responsibilities

| Location | Responsibility | Current state |
| --- | --- | --- |
| `apps/api` | HTTP transport, configuration injection, composition | Factory and liveness |
| `apps/worker` | Background application composition and lifecycle | Package marker only |
| `apps/adapters` | Concrete SDK/infrastructure translation | Ollama generation/embeddings, optional OpenAI generation, P3-02 MCP HTTP profile; not wired to API |
| `apps/llm.py` | Explicit provider composition and CLI | Ollama with bounded retry/usage; explicit fake or optional OpenAI; no cloud fallback |
| `aegis/core` | Shared framework-independent settings, contracts, provider port and errors | P1-02 envelopes; model/retry contracts; P3-01 MCP client/gateway/policy/audit ports |
| `aegis/llm` | Provider-independent validation, fake generation and retry/accounting | FakeLLMProvider, text/action validation and RetryingLLMProvider |
| `aegis/prompts` | Prompt registry, versioning, render and schema validation | P1-05 in-memory foundation; task binding/storage remain planned |
| `aegis/rag` | Ingestion/versioning; tenant/ACL/time-aware reads and citations | P2-01–06 scoped retrieval/context and exact excerpts; semantic/live/durable gates open |
| `apps/rag_smoke.py` | Synthetic ingestion composition | Same version twice, one publication; no model/file/network/database call |
| `apps/answer_smoke.py` | Fake source-excerpt composition | Exact drafts, post-generation and saved-result checks; no semantic verification claim |
| `apps/context_smoke.py` | Fake-only context/generation composition | Local rerank, whole-source selection, fresh materialization and revoked-bundle denial |
| `apps/hybrid_smoke.py` | Synthetic hybrid composition | Explicit fake vectors; cache, exact citation and revocation; no network |
| `apps/retrieval_smoke.py` | Synthetic retrieval/citation/revocation composition | Explicit read point; exact citation; no model/network/database call |
| `aegis/mcp` | Controlled tool integration boundary | P3-01 pinned fake read-only gateway, scoped policy/schema validation and bounded audit; real transport deferred |
| `apps/mcp_smoke.py` | Explicit synthetic tool composition | Knowledge/BNPL metadata fixtures; Analyst success, Viewer/spoof denial with 0 dispatch |
| `aegis/core/bnpl.py`, `aegis/mcp/bnpl.py` | Versioned synthetic read-only business boundary | P3-03 manifests, exact summaries/projected rows, quotas and unavailable/partial status; real BNPL not mapped |
| `apps/bnpl_smoke.py` | Explicit synthetic business composition | Packaged pinned fixture, Q3/S1 oracle and current tenant/snapshot grants; no network/database |
| `aegis/mcp/data_refs.py`, gateway resolver | Validated local result delivery | P3-04 bounded immutable ref registry, use-time authorization and checksum/schema checks; no remote URLs |
| `apps/data_ref_smoke.py` | Explicit large synthetic result composition | 400 rows through a local ref, authorized materialization and revoked-read denial; no model/network |
| `aegis/core/sandbox*.py`, `aegis/sandbox` | Sandbox ports and bounded offline orchestration | P4-01 fake; P4-02 design; P4-03 mock supervisor; P4-04 generation-fenced recovery/wire review and inert runner codec; actual runtime/isolation planned |
| `apps/sandbox_smoke.py` | Explicit fake sandbox composition | Inert code, fixture result, in-memory text artifacts; no host/container runtime |
| `apps/sandbox_design.py`, `apps/adapters/sandbox_docker.py` | P4-02 design bundle and Docker preview | Disabled, no client/daemon/start path; image unset, mock image metadata only |
| `apps/adapters/sandbox_runtime.py`, `sandbox_mock.py`, `apps/sandbox_runtime_smoke.py` | P4-03 restricted RPC adapter and synthetic server/composition | MockTransport mandatory, no live endpoint/default/daemon; mock lifecycle and source-ref pipeline tests |
| `apps/adapters/_sandbox_wire.py`, runtime/mock adapters | P4-04 restricted wire v2 | Exact request/operation correlation and runtime generation; framed stage, same-server execution replay guard; no v1 fallback or real runner |
| `aegis/core/sandbox_bridge.py`, `aegis/sandbox/bridge*.py` | P4-05 auth/ownership design contracts and state machine | Mandatory synthetic-auth/current-policy/observer ports; committed disabled intents; no effect dispatcher |
| `apps/adapters/sandbox_ownership_sqlite.py`, `sandbox_bridge_mock.py`, `apps/sandbox_bridge_design.py` | P4-05 local journal and mock authority reference | Explicit metadata file, pinned store ID, transactional CAS/events and restart quarantine; no production TLS/JWT, daemon or power-loss acceptance |
| `apps/adapters/sandbox_bridge_wire.py`, `aegis/sandbox/bridge.py` | P4-06 mock wire, internal no-dispatch review and owner diagnostic | Receipt-only wire; fresh publication checks; no retry after ambiguous result; poisoned storage requires explicit pinned reopen; no durable consumer/backend fence |
| `aegis/core/sandbox_effects.py`, `aegis/sandbox/effects.py`, `apps/adapters/sandbox_effects_sqlite.py` | P4-07 durable fake admission/outcomes and backend gate | Unique lifetime lease/effect, atomic fake fence check, persisted synthetic receipt, scoped fact-only recovery; real backend fencing/remote effects NOT IMPLEMENTED |
| Same internal effect ports/consumer/reference | P4-08 failure/recovery review | Exact terminal read-back, pending-cancel/deadline publication checks, issued ownership history and START→CREATE evidence; no real runtime acceptance |
| `aegis/core/sandbox_backend.py`, `aegis/sandbox/backend_authority.py`, `independent_effects.py`, `apps/adapters/sandbox_backend_sqlite.py`, `sandbox_independent_journal.py` | P4-09 independent synthetic backend; P4-10 publication/recovery review | Backend lookup/fence/read-back needs no ownership journal; terminal contradictions preserved; no cross-file atomicity, multi-process coordinator or real backend |
| `aegis/security` | Authorization and policy decisions | Planned |
| `aegis/core/cache.py`, `aegis/gateway` | Typed exact cache and current policy ports | P5-01 ephemeral read-only cache; fake source grants; Redis/semantic/live gates pending |
| `apps/cache_smoke.py` | Explicit cache composition | Synthetic cold/warm/revoke/tenant/TTL/invalidation; FakeLLM only, no production wiring |
| `aegis/core/routing.py`, `aegis/gateway/router.py`, `routing_policy.py` | Metadata-only model selection | P5-02 policy-first allowlists/data residency, estimates and current policy check; no dispatch/reservation |
| `apps/routing_smoke.py` | Explicit routing composition | Synthetic profiles/permissions; zero provider calls; no fallback/worker/API integration |
| `aegis/core/dispatch.py`, `aegis/gateway/dispatch_budget.py`, `fake_dispatch.py` | Scoped reservations and bounded synthetic generation | P5-03 exact local receipt states, unknown/failed accounting and fresh fallback permissions; no durable/distributed/live integration |
| `apps/adapters/fake_dispatch_provider.py`, `apps/fake_dispatch_smoke.py` | Single-attempt fake adapter/composition | Existing FakeLLMProvider only; real provider factory remains unchanged |
| `aegis/evaluation` | Quality, safety and cost evaluation | P2-05 retrieval runner; P6-01 verifier, P6-02 fake repair, P6-03 conformance dataset/runner; full task/semantic/live verification pending |
| `aegis/core/summary_evaluation.py`, `apps/summary_eval.py` | Pinned public verifier-conformance trials and reports | Typed independent labels, split guards, explicit denominators and external dataset/config reader; no model call or full task benchmark |
| `aegis/core/repair.py`, `apps/adapters/summary_repair.py`, `apps/summary_repair_smoke.py` | Explicit scoped repair composition | Existing single-attempt fake gateway and retained budget; fresh oracle checks, no gold in model prompts; no live/task publication wiring |
| `aegis/core/verification.py`, `apps/adapters/verification.py`, `apps/verification_smoke.py` | Typed verification and explicit oracle/MCP composition | Nine mandatory checks; current synthetic reference authority; independent fixed expected values; no judge, repair or worker/API publication |
| `aegis/harness` | Bounded smoke and scoped lifecycle metadata | P1-06 unchanged; P7-01 policy/pinned records/CAS/verifier completion; durable worker/action integration pending |
| `aegis/core/task_lifecycle.py`, `apps/adapters/task_lifecycle.py`, `apps/task_lifecycle_smoke.py` | Typed metadata state machine and explicit synthetic composition | No action dispatch; source recheck and saved-result re-verification; approval/retry/lease/checkpoint paths unsupported |
| `apps/adapters/task_store_sqlite.py`, `apps/task_store_smoke.py` | P7-02 pinned local durable TaskRepository reference | Whole-record transactions, exact schema/store/limits, interprocess metadata CAS/capacity; PostgreSQL/worker/checkpoint/action recovery pending |
| `apps/smoke.py`, `apps/adapters/smoke.py` | Explicit synthetic composition | No settings/network/model server; fake policy/tool/verifier |
| `evals/datasets`, `evals/configs` | Versioned evaluation inputs | 16-case synthetic dev dataset + config/vector pins; no held-out/live benchmark |
| `fixtures` | Nonsecret test inputs | Prompt golden, synthetic policy v1/v2 and reviewed chunk bundle; retrieval oracles now in evals |
| `infra/sandbox` | P4-02 profile and isolation-environment declarations | Versioned design JSON, 18 NOT_RUN scenarios; no Dockerfile/Compose/runtime |
| Other `infra`, `migrations`, `mcp_servers` | Future infrastructure, schema and tool adapters | Empty placeholders |

## Dependency rules

1. `aegis` must not import `apps`, FastAPI, Uvicorn or concrete external
   infrastructure implementations. Pydantic/pydantic-settings are permitted; jsonschema
   is permitted only in the prompt validation package. These are
   validation/configuration dependencies; the core is independent of the web framework.
2. `apps` may import `aegis` and infrastructure adapters to assemble applications.
   API and worker composition roots must not depend on each other.
3. Future module interactions must use explicit typed contracts and dependency
   injection. Keep transport and provider details outside core business logic.
   Static import tests guard core, harness, prompt, RAG, evaluation, LLM, MCP,
   sandbox and gateway domain packages. HTTPX/Ollama/OpenAI stay in apps adapters.
4. Do not implement speculative interfaces or empty service classes. Define
   contracts when a requested module has concrete requirements.
5. BNPL_BIG_DATA is external. Integrate only through controlled MCP tools or APIs
   in later phases, without importing its implementation or connecting to its database.
6. Future execution and tool access must respect authorization and security
   policies. This task contains no such execution paths or policy enforcement.

## Current application lifecycle

`Settings` validates constructor/environment/dotenv values without contacting
services. `create_app(settings)` accepts an explicit settings instance for tests
and composition; without one it loads fresh settings. A module-level ASGI `app`
supports Uvicorn. Each factory instance owns its settings without a global cache.
`GET /health` returns a typed liveness response whose service and version come from
that configuration. It makes no readiness claims.

P1-02 contracts validate data and expose safe typed validation errors. They do not
authenticate principals, resolve references, enforce permissions, reserve budget or
execute state transitions. Those behaviors remain separate runtime responsibilities.

The native Ollama adapter, optional OpenAI adapter and scripted fake implement the same async port.
Success returns a validated response; failures raise typed errors. Each request makes
one attempt in raw adapters. The composition root wraps Ollama with bounded retry
in `aegis.llm`, returning aggregate and per-attempt usage under one request deadline.
Real-provider task budget integration remains unimplemented. Native SDK retries are disabled;
request deadlines, cancellation and client cleanup are tested via MockTransport.
There are no external connections at
import/startup. See [provider contract and remaining limits](providers.md).

Prompt registration is application-owned configuration, with canonical snapshots
and append-only ID/version keys. Runtime variables enter only user messages;
JSON Schema validation is local and performs no reference retrieval. The caller
explicitly builds ModelRequest from the rendered bundle and validates output against
its registered pin. The CLI/API do not automatically render prompts. Durable task
binding, authorization and persistence remain planned. See [prompt contracts](prompts.md).

`apps.smoke` now composes a separate MinimalHarness with pinned prompts, fake
single-attempt generation, explicit synthetic policy, a pure fake tool and verifier.
It reserves each dispatch, settles measured/unknown usage, bounds context/steps/time
and records a safe per-run trace. Candidate publication requires verification.
This does not compose the Ollama retry decorator or implement distributed/durable
budgets. See [harness contracts and remaining limits](harness.md).

The distribution explicitly includes `aegis` and `apps`. Python 3.12 and
`uv.lock` define the development dependency environment. Tests isolate process
configuration and local files and need no external services. Ruff, strict mypy
and pytest run in CI. See [ADR 0001](adr/0001-architecture.md) for trade-offs.

## Editable system diagrams

[Open the draw.io diagram](diagrams/aegisai-system.drawio) in diagrams.net.
Pages 01–06 describe the design target, with implementation labels where applicable.
Page **07 Current implementation P1-04** shows the separate health and generation
paths, Ollama retry/accounting, offline evidence and remaining acceptance gates.
Page **08 Prompt Registry P1-05** adds publication, explicit pin/render, caller
composition and output validation. The P1-04 page remains a historical code snapshot.
The target harness's RETRY_PENDING state is not implemented by the generation
decorator. Durable task usage, budget reservation and recovery remain planned.
Page **09 Harness smoke P1-06** shows the current bounded fake loop. Its in-memory
ledger is separate from the planned durable/shared budget and recovery mechanisms.
Page **10 RAG ingestion P2-01** shows the current document write path, separate
from the future read/retrieval path. Schema/grant metadata is not runtime reader filtering.
Page **11 Retrieval and citations P2-02** adds that in-memory read path, including
filter-before-scoring, citation rechecks and current ACL overlay. The P2-01 page is
an ingestion snapshot, not a claim that read filtering remains unimplemented.

Page **12 Embeddings and hybrid P2-03** shows the authorized snapshot, explicit
embedding route, checks across async calls, bounded same-space LRU and RRF evidence.
Pages 07–11 remain historical implementation snapshots. Embedding calls are tested
with fake vectors/MockTransport; live Ollama and production context/harness integration stay open.

Page **13 Local rerank and context P2-04** shows atomic canonical evidence reads,
local reranking, bounded whole-source selection and point-of-use materialization
before a fake generation call. Pages 07–12 remain historical implementation snapshots.
The source role/data tests are not a claim of live-model prompt-injection immunity.

Page **14 Retrieval evaluation P2-05** shows pinned dataset/config, independent
oracle/split validation, oracle-free injected trials, safety-first scoring and actual
run provenance. Pages 07–13 remain historical snapshots. The corpus/vectors are
public synthetic smoke fixtures; no live or blind held-out result is implied.

Page **15 Exact excerpts P2-06** shows quote-only model data, canonical span/citation
checks, partial/abstain outcomes and current-access rechecks at saved-result release.
Pages 07–14 remain historical snapshots. EXTRACTED proves an exact source excerpt,
not semantic grounding, source truth or a successful financial task.

Page **16 Phase 2 review P2-07** summarizes reviewed offline boundaries, corrected
failure cases, actual local evidence and open gates. Pages 07–15 remain historical
snapshots. Review PASS OFFLINE does not imply G2/full Phase 2 acceptance.

Page **17 MCP contracts P3-01** shows the separate fake-only discovery/invoke path,
application-owned pins and policy, post-await revocation checks, audit/deadline
failures and open transport/BNPL gates. Pages 07–16 remain historical snapshots.
Read-only fake implementations do not prove external database credential restrictions.

Page **18 MCP transport P3-02** shows the unchanged domain port, explicit tenant
endpoint/bindings, protocol/profile validation, bounded JSON/SSE and pagination,
cleanup/error handling and mock gateway tests. Pages 07–17 are historical snapshots.
No live server or database authorization acceptance is implied.

Page **19 Synthetic BNPL P3-03** shows immutable scoped snapshots, versioned
manifest, bounded business queries, exact currency-separated arithmetic and
partial/unavailable semantics. Pages 07–18 remain historical snapshots; neither
the in-memory path nor mock HTTP path establishes real read-only credentials.

Page **20 Data refs P3-04** shows gateway-only publication, authoritative descriptor
and bytes, bounded storage and explicit use-time policy/integrity validation.
Pages 07–19 remain historical snapshots. References confer no permission, and
materialized copies require fresh authorization at the next use boundary.

Page **21 Phase 3 review P3-05** records the reviewed offline scope, bounded fixes,
cross-module failure evidence and separate live BNPL/auth/read-only credential gates.
Pages 07–20 remain historical snapshots; review PASS OFFLINE does not close M04/G2.

Page **27 Bridge wire and recovery P4-06** shows the redacted mock protocol,
internal NO_DISPATCH review, owner-only lost-token diagnostics and uncertain
storage recovery. Pages 07–26 remain historical snapshots. Pages 01/06 carry the
current summary/test evidence. The XML structure/IDs/edges/bounds were checked;
no diagram renderer or actual isolation runtime was run.

Page **28 Durable fake effects P4-07** shows admission/outcome transactions,
synthetic backend gate and crash/revoke/cancel recovery. Pages 07–27 remain
historical snapshots. SQLite-local fencing does not accept a distributed backend
or actual runtime recovery; the original 18 isolation scenarios remain NOT_RUN.

Page **29 Effect recovery review P4-08** records the failure fixes, START/commit/
read-back matrix and open acceptance gates. Pages 07–28 remain historical snapshots.
XML/IDs/edges/bounds are checked structurally; no renderer or runtime was run.

Page **30 Independent backend P4-09** shows separate authorities/files, backend-first
handover, independent authenticated lookup and remaining gates. Pages 07–29 remain
historical snapshots. This is a local fake backend, not real execution acceptance.

Page **31 Independent recovery P4-10** records the publication gates, terminal versus
pending recovery decisions and 44 regression cases (2,547 full-suite tests). Pages
07–30 remain historical snapshots; pages 01/06 carry current summaries. Backend
checks use file B only; core/domain owns orchestration, apps owns SQLite. The
single-process bootstrap mutex and real runtime/auth/isolation gates are unchanged.

Page **32 Local coordinator P4-11** shows optional file C, pinned local writer-lock
scope, failure/recovery and spawned metadata-process evidence. Pages 07–31 remain
historical snapshots; pages 01/06 summarize the current state. The legacy path
remains single-process; the explicit coordinated path serializes cooperating local
processes using the same retained C. Distributed leases, cross-file atomicity and
real runtime gates stay open. XML is checked structurally; no renderer was run.

Page **33 Exact cache P5-01** shows current authorization before access/publication,
versioned scope/provenance keys, bounded LRU/TTL and invalidation, plus pending
router/live gates. Pages 07–32 remain historical snapshots; pages 01/06 summarize
current status. The smoke is explicit/fake-only, separate from existing RAG/MCP/
harness compositions. No Redis or production source/auth integration is implied.

Page **34 Model routing P5-02** shows policy filtering before estimation, bounded
eligibility/ranking, fresh decision checks and pending dispatch/budget/live gates.
Pages 07–33 remain historical snapshots; pages 01/06 carry current summaries.
All routing numbers are synthetic configuration. No renderer or provider was run.

Page **35 Fake dispatch P5-03** shows scope/actual-input checks, explicit fake-dispatch
permission, atomic capacity holds, accepted-call accounting, fresh bounded fallback
and pending real gates. Pages 07–34 remain historical snapshots; pages 01/06 carry
the current summary. No Docker or submitted code was run; diagram checks are structural.

Page **36 Phase 5 review P5-04** records cancellation on failed policy/clock checks,
monotonic budget blocks, shared settlement validation and synthetic composition
regressions. It adds no module/service or production wiring. The
[offline acceptance matrix](phase-five-acceptance.md) separates local evidence from
all pending real gates. Pages 07–35 are historical snapshots; pages 01/06 summarize
the current state. XML checks are structural; no visual renderer was run.

Page **37 Summary verification P6-01** shows the independent oracle boundary,
mandatory structured checks, fail/unknown outcomes and point-in-time authority.
Apps composes actual synthetic MCP summaries and the original pinned fixed oracle;
the evaluation domain uses only core ports. PASSED is not a task success credential.
Full task/semantic/artifact/live/held-out/benchmark gates remain pending. Pages
07–36 are historical snapshots; pages 01/06 carry current summaries. Diagram
validation is structural only; no visual renderer, Docker or submitted code ran.

Page **38 Bounded repair P6-02** shows verify/repair/reverify, fixed independent
oracle authority, explicit dispatch checks and the retained gateway budget. Only
freshly passed candidate text is returned; missing/untrusted evidence and bounded
stopping conditions cannot publish failed text. Live demo/conversation paths and
prior local live/Compose evidence remain unchanged. Full task/real repair/durable/
held-out/G5 gates stay pending. Pages07-37 are historical snapshots; pages01/06
carry current summaries. Diagram checks are structural; no visual renderer ran.

Page **39 Summary evaluation P6-03** shows versioned public dev labels, declared
split/input guards, oracle-free bounded trials, explicit denominators and report
checks against external dataset/config pins. The actual deterministic verifier
runs with fresh synthetic authorities; no model generation occurs. Full task/
repair/held-out/model-quality/G5 acceptance and prior live/Compose evidence remain
separate. Pages07-38 are historical snapshots; pages01/06 carry current summaries.
Diagram validation is structural only; no visual renderer ran.

Page **40 Phase 6 review P6-04** records final validation/release guards, shared
repair-history consistency, early fake reply admission and retained malformed-
output usage. It adds no module/service or real composition. The
[Phase 6 offline matrix](phase-six-acceptance.md) accepts only named subsets and
keeps full task/real/held-out/G5 gates pending. Prior local live/Compose evidence
remains separate. Pages07-39 are historical snapshots; pages01/06 summarize current
status. Diagram checks are structural; no visual renderer ran.

Page **41 Task lifecycle P7-01** shows owner-scoped pinned records, local optimistic
CAS, mandatory verifier completion and current access before data release. The
new composition dispatches no model/tool/runtime and does not wire the existing
smoke or live worker/API. Durable ownership/checkpoint/recovery, retry/approval,
actual action budgets and full Phase7/G5 remain pending. Pages07-40 are historical
snapshots; pages01/06 carry current summaries. Diagram checks are structural only;
no visual renderer ran.


Page **42 Durable task metadata P7-02** shows the apps SQLite reference behind
the unchanged repository port: explicit trusted provision/reopen, whole-record
transactions, bounded integrity checks and interprocess metadata CAS/capacity.
Storage uncertainty requires explicit fact inspection; current task/source checks
still gate release. PostgreSQL, workers, checkpoints and real action recovery/G5
remain pending. Pages07-41 stay historical; pages01/06 carry current summaries.
Validation checks XML IDs, edges and bounds structurally; no visual renderer ran.
