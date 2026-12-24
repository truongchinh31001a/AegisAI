# AegisAI

Local model evaluation: [Vietnamese business Q&A, vLLM versus Ollama](docs/local-model-business-comparison.md).
Latest measured results: [comparison run 03](docs/local-model-business-comparison-results-03.md).

**Nền tảng AI có kiểm thử và thực nghiệm — chưa production-ready.**

Staging deployment: [API Docker image, Compose with Ollama, release manifests,
smoke tests and rollback](docs/staging-deployment.md). The workflow requires an
explicitly provisioned Linux runner. [Local Compose acceptance](docs/local-compose-acceptance.md)
records real Ollama/GPU smoke, manual rollback and automatic rollback; deployment
through the staging runner remains pending.

Local user demo: run the API below and open [`/demo`](http://127.0.0.1:8000/demo),
or call `POST /ask`. This is an unverified Ollama text-generation demo, with no
RAG, BNPL data or tool access. See [demo usage and acceptance status](docs/product-demo.md).

Next.js frontend: see [setup and checks](apps/web/README.md). Run the backend on
`127.0.0.1:8000`, then `cd apps/web`, `npm ci`, and `npm run dev`; open
[the Vietnamese workspace](http://127.0.0.1:3000). The frontend includes Q&A,
live service status and usage guidance for the same local, unverified demo.

Quality acceptance remains open: comparison run 03 still has serious business
errors; the subsequent guarded run failed with `TimeoutError`; no held-out
acceptance has been completed. Automated tests and local experiments do not
establish production readiness.

AegisAI is an independent AI infrastructure platform whose core product will be a
reusable agent harness. The first planned business use case is financial risk
analysis. P1-01 provides the project foundation and a liveness API; P1-02 adds
shared data contracts and typed errors; P1-03 adds fake generation and the first
provider adapter behind a common async contract. Local generation now defaults
to **Ollama**, with OpenAI retained as an optional adapter. P1-04 adds bounded Ollama
retries and per-generation usage accounting; live acceptance remains pending.
P1-05 adds an in-memory Prompt Registry with explicit version/hash pinning, validated
rendering and local output schema checks.
P1-06 adds a bounded offline harness smoke loop using a fake model/tool and verifier.
Phase 2 starts with **P2-01**, a repository-local task for versioned text/Markdown
ingestion and deterministic character chunking into an in-memory store.
P2-02 adds lexical retrieval and citations with current tenant/ACL/effective-date checks.
P2-03 adds explicit embedding spaces, fake/Ollama embedding adapters and authorized
hybrid retrieval using lexical + cosine ranks fused with RRF.
P2-04 adds local reranking and bounded citation-based context, with point-of-use
authorization and a separate fake-only context-to-generation smoke. P2-05 adds a
versioned 16-case synthetic dev ground truth and bounded retrieval evaluation runner.
P2-06 adds typed exact-source excerpts and current-access checks before publication;
free-form semantic answer verification remains planned. P2-07 reviews these failure
boundaries and records the [offline acceptance matrix](docs/phase-two-acceptance.md).
P3-01 adds [internal MCP contracts and a fake read-only gateway](docs/mcp.md), with
explicit tool pins, scoped invocation checks and bounded, validated inline results.
P3-02 adds an opt-in [MCP HTTP adapter](docs/mcp-http.md), verified with mock JSON/SSE
transport. It does not connect the app to a live MCP or BNPL server.
P3-03 adds [versioned synthetic BNPL manifests and read-only business tools](docs/bnpl.md),
with explicit date/row/column limits and independent numerical oracles.
P3-04 adds [bounded local data refs](docs/data-refs.md) for large validated results,
with tenant/snapshot/checksum metadata and fresh authorization at resolution.
P3-05 reviews Phase 3 failure boundaries and records the
[offline acceptance matrix](docs/phase-three-acceptance.md); live BNPL/auth/credential
gates remain open.

## Problem

AI applications need explicit boundaries for model access, context, tools,
execution, security, cost and evaluation. AegisAI will provide those reusable
capabilities without coupling business workflows to a particular LLM framework.
The current harness demonstration is offline and synthetic. Cost optimization and
the production security engine remain planned.

## Architecture principles

- Modular monolith with a dedicated worker planned for background work.
- Framework-independent core; API and worker applications are composition roots.
- Explicit module boundaries, typed contracts and dependency injection.
- Security-first design and evaluation-driven development.
- Simple, testable implementations and local-first development.
- No premature microservices, unnecessary abstractions or secrets in source code.

BNPL_BIG_DATA remains a separate external platform responsible for data engineering,
streaming, batch processing and ML predictions. Future integration will use
controlled MCP tools or APIs. AegisAI does not import its code, access its database
or connect to it in this task.

## Planned modules

| Module | Package | Status |
| --- | --- | --- |
| LLM Gateway | `aegis.llm`, `apps.adapters` | Partial: fake + Ollama (default) + optional OpenAI; bounded Ollama retry/usage; streaming/fallback planned |
| Prompt Engineering and Management | `aegis.prompts` | P1-05 registry/render/schema foundation; durable task pinning and model evaluation planned |
| Advanced RAG | `aegis.rag` | P2-01–06 scoped retrieval/context, synthetic eval and exact excerpt checks; semantic/live/durable gates open |
| MCP Gateway | `aegis.mcp`, `apps.adapters.mcp_http` | P3-01 gateway, P3-02 mock HTTP, P3-03 synthetic BNPL, P3-04 local scoped refs; live/durable/workspace gates open |
| Sandbox Execution | `aegis.sandbox`, `apps.adapters.sandbox_*` | P4-01–11 offline references/review, independent fake backend and optional local interprocess bootstrap coordinator; real runtime/auth/isolation gates open |
| Authorization and Policy Engine | `aegis.security` | Planned |
| Cache and Intelligent Model Router | `aegis.gateway` | P5-01–04 exact cache, metadata routing, bounded fake dispatch/reservations and offline failure review; real/distributed, Redis/semantic/live/benchmark gates pending |
| Evaluation Framework | `aegis.evaluation` | P2-05 retrieval; P6-01 verifier, P6-02 fake repair, P6-03 conformance data/runner; full task/semantic/live/benchmark gates pending |
| Custom Agent Harness | `aegis.harness` | P1-06 bounded smoke; P7-01/02 scoped verifier-gated lifecycle and apps SQLite metadata/CAS; durable worker/action integration pending |

## Current status

Version **0.1.0**: **P1-01–P1-07 foundation and unit review** implemented and tested offline;
P2-01–07 scoped retrieval/context, synthetic evaluation and exact-source publication
checks have offline regression evidence. P3-01 adds fake-only tool contract evidence;
P3-02 adds mock HTTP translation behind the same MCPClient port.
P3-03 adds synthetic manifest/summary/flagged-list behavior behind that port.
P3-04 adds opt-in reference delivery and current-permission resolution.
P3-05 hardens projected output validation and failure/accounting boundaries.
P4-01 adds sandbox contracts, scoped input resolution and bounded fake outcomes;
no submitted code runs on the host or in a container.
P4-02 adds a versioned launcher/profile design, a pure Docker preview and a NOT_RUN
isolation-environment inventory; real image/runner/daemon bridge remain unimplemented.
P4-03 adds a restricted mock RPC transport and bounded supervisor with owned cleanup,
late-create fencing and quarantine. Real daemon transport/server and execution remain absent.
P4-04 reviews recovery/wire failures: generation-fenced mock RPC v2, server-side
execution replay checks and bounded inert runner framing. Full Phase 4 remains open.
P4-05 adds mandatory auth/policy/observer ports, disabled create/start intents and a
local SQLite ownership journal with CAS, restart fencing and reconciliation tests.
Its credentials/observations are synthetic; no production authentication or daemon bridge exists.
P4-06 adds strict mock bridge wire/receipts, current-intent review without dispatch,
owner-only status after token loss and fail-closed uncertain storage recovery.
P4-07 adds durable single-effect admission/outcomes and a fenced SQLite fake backend;
recovery reads stored synthetic facts and never replays effects or unseals ownership.
P4-08 reviews cancellation, terminal read-back and ownership/CREATE/START history
coherence, with additional local crash/recovery regressions.
P4-09 separates backend epoch/attempt/outcome authority into its own SQLite file;
authenticated lookup works while the ownership journal is unavailable.
Live provider acceptance and durable worker integration remain pending.
Implemented: validated settings, a FastAPI application factory, `/health`, `/ready`,
the local `/demo` page and `POST /ask` text-generation endpoint,
shared contracts, typed errors, automated tests, development tooling and a
GitHub Actions workflow. See [shared contracts and error semantics](docs/contracts.md).
The LLM foundation has a deterministic fake, native Ollama adapter and optional
OpenAI SDK adapter with shared offline contract tests; see [provider usage](docs/providers.md).
The prompt foundation includes trusted definitions, schema validation, few-shot and
deterministic render tests; see [prompt usage and boundaries](docs/prompts.md).
The harness smoke loop composes these foundations through core ports; see
[harness scope and usage](docs/harness.md). RAG has offline ingestion and authorized hybrid retrieval;
see [ingestion](docs/rag.md), [hybrid retrieval](docs/hybrid-retrieval.md) and
[local reranking/context](docs/context.md) and [MCP contracts/gateway](docs/mcp.md).
See [sandbox contracts, fake usage and open isolation gates](docs/sandbox.md).
The production security engine and worker remain planned. See [roadmap](docs/roadmap.md),
[architecture](docs/architecture.md) and [ADR 0001](docs/adr/0001-architecture.md).

Planning from the project charter: [MVP scope checklist](docs/scope-checklist.md)
and [scope-based test plan](docs/test-plan.md). These describe planned acceptance
and regression tests. P1-01/P1-02 tests and P1-03 provider contract tests are
implemented, together with P1-04 retry/usage and P1-05 prompt tests; the test plan records remaining cases.
P1-07 adds failure-focused unit coverage and fixes CLI configuration handling and
retry response/usage validation. P5-04 adds 52 cache/router/fake-dispatch regression
and compatibility cases; 42 reproduced failures on the P5-03 baseline. See the
[Phase 5 offline acceptance matrix](docs/phase-five-acceptance.md).
P6-01 adds 104 structured-summary verification cases; live acceptance and the
remaining scope are recorded separately in the test plan.
P6-02 adds 83 bounded fake repair cases, reusing scoped dispatch/reservations and
independent verification; its real-model/task-publication gates remain pending.
P6-03 adds a separate versioned summary-verifier conformance dataset/runner and
externally pinned report reader; full task/repair/held-out quality acceptance remains open.
P6-04 adds 34 failure/regression cases and the
[Phase 6 offline acceptance matrix](docs/phase-six-acceptance.md), including final
release guards, repair-history admission and preserved malformed-output usage.
P6-04 validation: **3651 passed, 1 opt-in image test skipped**; Ruff lint/format,
strict mypy (151 source files), build and three wheel smokes pass.
P6-03 validation: **3617 passed, 1 opt-in image test skipped**; Ruff lint/format,
strict mypy (151 source files), build and wheel smoke pass.
P6-02 validation: **3534 passed, 1 skipped** (opt-in built-container acceptance);
Ruff lint/format, strict mypy (147 source files), build and wheel smoke pass.
R0/R1 adds 40 offline runner/adapter regressions and a separately recorded local live subset.
Offline checks use Ruff lint/format, strict mypy and pytest (commands below).
Historical check counts in acceptance reports apply to their recorded checkouts;
they do not constitute business-quality or held-out acceptance for this version.

## Run the opt-in R0/R1 live Ollama subset

```powershell
uv run python -m apps.ollama_live --generation-model qwen3:4b-instruct-2507-q4_K_M --embedding-model qwen3-embedding:0.6b --embedding-dimensions 1024 --output evals/runs/ollama-live.json
```

This uses real loopback HTTP and native adapters with fixed synthetic inputs,
installed models, at most twelve model requests, zero retries and no automatic pulls.
The [local acceptance report](docs/r01-live-acceptance.md) records nine passing
live cases and three NOT_RUN cases; complete R0/R1 acceptance remains partial.
Use its pinned-digest command for reproduction. Model quality, server-side
termination, paid-provider budgets and production integration remain open.
The separate manual workflow requires an explicitly provisioned trusted runner.

The [RTX 4060/Qwen3 follow-up](docs/ollama-rtx4060-qwen3.md) records actual CUDA
offload for `qwen3:4b-instruct-2507-q4_K_M` and `qwen3-embedding:0.6b` (1024D).
Warm and model-reload R1 runs pass nine cases; the initial cold embedding timeout
and three NOT_RUN gates are retained separately.

## Review deterministic summary verification

```powershell
uv run python -m apps.verification_smoke
```

P6-01 adds [shared verification contracts and an independent deterministic checker](docs/verification.md).
It checks schema, explicit provenance, evidence, per-currency rows/amounts and
flagged totals against a separately pinned oracle. Current authority is checked
before comparison and release; missing data stays INCOMPLETE. The smoke uses the
synthetic MCP producer with zero model calls. Full task evaluation, live repair, semantic/
artifact checks, production auth/data and G5 remain pending.

## Review bounded fake summary repair

```powershell
uv run python -m apps.summary_repair_smoke
```

P6-02 adds a [bounded repair loop](docs/summary-repair.md): verify, perform one
authorized/reserved fake call, then verify again. It stops on missing/untrusted
evidence, repeated failures, repair limits or deadline. Only freshly passed text is
returned. The smoke uses scripted corrections; live repair, task-state integration
and full G5 remain pending. Existing local live/Compose evidence remains separate.

## Review summary-verifier conformance

The separate P6-03 [summary evaluation](docs/summary-evaluation.md) runs with
`uv run python -m apps.summary_eval`. It checks 16 public synthetic dev outcomes,
including rejection/incomplete/denial behavior. Expected labels stay outside system
inputs; failed trials remain in metrics and absent held-out data fails explicitly.
It makes no model call and does not measure financial-answer or repair quality.

P6-04 [reviews these offline boundaries](docs/phase-six-acceptance.md). Final
validation remains inside deadline/cancel checks, inconsistent repair replies stop
before another call, and malformed evaluation output retains valid incurred usage.
The full Phase 6/G5, real task/repair and held-out gates remain pending.

## Review scoped task lifecycle

The separate [P7-01 task lifecycle foundation](docs/task-lifecycle.md) runs with
`uv run python -m apps.task_lifecycle_smoke`. It pins task/source/prompt/model/
config metadata, uses current task/source authorization and local revision CAS,
and permits success only through the actual deterministic summary verifier.
It performs no model/tool/runtime call. Durable worker/recovery, action-budget
integration, approval/retry and full Phase 7/G5 remain pending.
Validation: **3769 passed, 1 opt-in image test skipped**; Ruff lint/format, strict
mypy (156 source files), build and wheel smoke pass. Durable worker acceptance remains pending.

P7-02 adds a [pinned local SQLite metadata repository](docs/task-store.md), explicit
reopen, transactional CAS between processes and fail-closed storage recovery.
Run `uv run python -m apps.task_store_smoke` for temporary-file persistence and
fresh saved-result verification with zero model/tool/runtime calls. PostgreSQL,
worker leases, execution checkpoints/resume and all real acceptance gates remain pending.
P7-02 validation: **3831 passed, 1 existing opt-in image skip**; Ruff lint/format
and strict mypy (158 source files) pass. The new focused suite has 193 passing cases.

## Review authorized exact caching

```powershell
uv run python -m apps.cache_smoke
```

P5-01 adds [cache contracts and an authorized exact read cache](docs/cache.md).
Keys bind tenant/principal/current permission revision and all supplied provenance;
TTL, scoped invalidation, bounded LRU bytes and fresh authorization guard reuse.
The smoke uses synthetic grants and FakeLLM only. Redis, routed dispatch/fallback, semantic
cache, live auth/provider/BNPL/runtime and G4 acceptance remain pending.

## Review policy-first model selection

```powershell
uv run python -m apps.routing_smoke
```

P5-02 adds [routing contracts and metadata-only model selection](docs/routing.md).
Exact target/data permissions are filtered before estimates; restricted data stays
local. Known estimates, capabilities and declared budget bound deterministic
selection. The smoke makes zero provider calls. Actual dispatch/fallback, budget
reservation, live data-policy/model validation and G4 benchmarks remain pending.

## Review bounded fake dispatch and reservation

```powershell
uv run python -m apps.fake_dispatch_smoke
```

P5-03 adds [local task reservation and bounded fake dispatch/fallback](docs/fake-dispatch.md).
Explicit dispatch scope/grant, exact input/binding checks and current permission
are required before each fake call. Each attempt reserves its trusted bound;
failed/missing usage stays accounted, and only explicit transient errors allow a
fresh allowed fallback. Live provider dispatch, durable/distributed budget, worker/
cache integration and all real acceptance gates remain pending.

P5-04 reviews these boundaries: cancellation survives failing policy/clock checks,
budget-exceeded blocks remain monotonic, and settled receipts/result totals must
cover accepted usage. The [offline acceptance matrix](docs/phase-five-acceptance.md)
maps tests to implemented subsets and separates all pending production gates.
Cross-module cache/dispatch composition exists only in synthetic tests.

## Review independent backend fencing and outcomes

```powershell
uv run python -m apps.sandbox_independent_effects
```

This uses separate pinned journal/backend files and demonstrates lost-reply recovery
with lookup while the journal is closed. Bootstrap quiesces the fake backend before
ownership takeover. P4-11 supplies a pinned local SQLite coordinator across that
sequence and uses it in this smoke. Execution stays disabled; real backend and
distributed coordinator gates remain open. See [P4-09 semantics and limits](docs/sandbox-independent-backend.md).

P4-10 adds [44 failure/recovery regressions](docs/sandbox-independent-recovery.md).
Backend replies require committed read-back, a current native fence and fresh
authorization; activation validates persisted evidence. Terminal journal facts
cannot recreate or overwrite contradictory backend authority. Lookup and
acknowledgement bind the complete owner/lease context. These are offline metadata
checks; the original 18 isolation scenarios remain NOT_RUN.

P4-11 adds [local interprocess bootstrap coordination](docs/sandbox-coordinator.md):
42 new regression cases include actual competing metadata processes and abrupt
helper exit. Every participant must share the same retained coordinator file/pins.
There is no TTL lease, automatic retry or cross-store atomic commit; omitting the
explicit coordinator retains the legacy single-process composition.

## Review durable synthetic effects

```powershell
uv run python -m apps.sandbox_effects_smoke
```

This demonstrates a lost fake CREATE reply, pinned reopen, fenced takeover and
fact-only recovery with ownership still quarantined. No code/daemon runs.
See [P4-07 admission, outcomes and fake backend fencing](docs/sandbox-effects.md).
See [P4-08 failure/recovery review and limits](docs/sandbox-effects-review.md).

## Review authenticated bridge and ownership persistence

```powershell
uv run python -m apps.sandbox_bridge_design
```

This uses ephemeral mock credentials and a temporary local metadata journal to
demonstrate commit/reopen/fence/quarantine/reconcile, with execution disabled.
See [bridge/auth/ownership design and limits](docs/sandbox-bridge.md).
See [P4-06 wire, consumer boundary and recovery](docs/sandbox-bridge-review.md)
for the mock protocol, lost-token diagnostics and storage ambiguity decisions.

## Run the mock sandbox runtime lifecycle

```powershell
uv run python -m apps.sandbox_runtime_smoke
```

This drives create/inspect/stage/start/poll/collect/remove through an HTTP mock and
checks cleanup ownership. No daemon or submitted code runs; isolation stays NOT_RUN.
See [runtime transport, supervisor and limits](docs/sandbox-runtime.md).
See [wire/runner serialization](docs/sandbox-wire.md) and the
[Phase 4 offline acceptance matrix](docs/phase-four-acceptance.md) for reviewed
recovery behavior and explicit NOT_RUN/NOT_IMPLEMENTED gates.

## Review the sandbox launcher design

```powershell
uv run python -m apps.sandbox_design
```

This validates the profile and 18 planned isolation scenarios, reporting disabled
execution and zero executed runtime cases. No Docker/host/container execution.
See [launcher/profile and test environment](docs/sandbox-launcher.md).

## Run the offline sandbox fake smoke

```powershell
uv run python -m apps.sandbox_smoke
```

This consumes a trusted scripted result with checked text-artifact metadata. Submitted
Python is inert text; no host/container execution or isolation acceptance is implied.
See [limits, cancellation and test mapping](docs/sandbox.md).

## Run the offline data-ref smoke

```powershell
uv run python -m apps.data_ref_smoke
```

This delivers a 400-row synthetic result through a small local reference, verifies
its checksum on explicit resolution, then blocks a revoked read with zero body
access. No model, network or database is needed. See [scope and limits](docs/data-refs.md).

## Run the offline BNPL business-tool smoke

```powershell
uv run python -m apps.bnpl_smoke
```

This reads versioned synthetic fixtures and returns the Q3/S1/A oracle: 3 transactions,
USD 600 total, 2 flagged, USD 400 flagged. It needs no network, model or database.
See [manifest, quotas and unavailable/partial semantics](docs/bnpl.md).

## Run the offline MCP smoke

```powershell
uv run python -m apps.mcp_smoke
```

The fake gateway discovers approved Knowledge/BNPL metadata tools, permits an
Analyst read and blocks Viewer BNPL access and tenant spoofing with zero dispatch.
It needs no model, network or database. See [contracts and limits](docs/mcp.md).

## Run the offline harness smoke task

```powershell
uv run python -m apps.smoke
```

This produces a verified synthetic addition result and JSON trace with two fake
LLM dispatches and one fake tool dispatch. It needs no Ollama server, key, network
or database. Reported tokens and zero USD are scripted synthetic values. The smoke
ledger relies on trusted fake-operation bounds; real-provider/retry budget integration
is separate work. See [budget and cancellation semantics](docs/harness.md).

## Run the offline ingestion smoke task

```powershell
uv run python -m apps.rag_smoke
```

This ingests synthetic inline Markdown twice and prints matching receipts with one
stored version. It makes no model/network/database call. Ingestion requires a
trusted same-tenant Admin with explicit scope; reader authorization and retrieval
are implemented separately in P2-02. See [RAG ingestion reference](docs/rag.md).

## Run the offline retrieval smoke task

```powershell
uv run python -m apps.retrieval_smoke
```

This selects v2 at its effective-date boundary, resolves an exact citation and
demonstrates denial after ACL revocation. Read scope and explicit role/user grants
are required; Admin has no implicit read bypass. It makes no model/database/network
call. See [retrieval and citation semantics](docs/retrieval.md).

## Run the offline hybrid retrieval smoke task

```powershell
uv run python -m apps.hybrid_smoke
```

This uses scripted vectors to demonstrate lexical + dense RRF retrieval, citation
resolution, bounded vector reuse and ACL revocation. It needs no live model or
network. Ollama embeddings require an explicitly configured embedding model,
revision/dimensions and tenant route; the generation model is not reused implicitly.
See [embedding contracts, bounds and remaining gates](docs/hybrid-retrieval.md).

## Run the offline context smoke task

```powershell
uv run python -m apps.context_smoke
```

This composes synthetic hybrid retrieval, local term-coverage reranking, bounded
context and fake generation. Sources enter user JSON; trusted instructions stay
separate. Materialization rechecks current grants and canonical content, including
for a saved bundle. No live model/network call is made. See [context contracts and
limits](docs/context.md); READY/PARTIAL/ABSTAIN describe source selection, not answer quality.

## Run the synthetic retrieval evaluation

```powershell
uv run python -m apps.retrieval_eval
uv run python -m apps.retrieval_eval --systems lexical hybrid hybrid-context
```

The default evaluates hybrid-context against 16 public synthetic dev cases, with
pinned data/config/model-space provenance and JSON results. The comparison exits 1
because lexical misses the known synonym case; that failed case is retained.
These are smoke results using scripted vectors, not real semantic-quality evidence.
No held_out split or live model is supplied. See [fixture/oracles](evals/README.md)
and [metrics, errors and reproducibility](docs/retrieval-evaluation.md).

## Run the offline source-excerpt smoke task

```powershell
uv run python -m apps.answer_smoke
```

This checks a fake structured draft against canonical source text, citation/offsets
and the current context pin, then blocks saved-result release after grant revocation.
It returns source excerpts only; semantic claims and contradictions are not verified.
See [extractive contracts, limits and publication checks](docs/answers.md).

## Installation

Requirements: Python **3.12**, uv and a terminal. Windows 11 PowerShell is supported;
WSL2 is optional. No GPU or external service is needed. The project's
`.python-version` selects Python 3.12 even if the system `python` command is 3.11.

Install uv if needed (see the [official uv installation guide](https://docs.astral.sh/uv/getting-started/installation/)):

```powershell
winget install --id=astral-sh.uv -e
```

From the project root:

```powershell
uv python install 3.12
uv sync --locked
# Optional: create your local configuration once; do not overwrite an existing .env.
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

`uv sync --locked` installs the project and the default `dev` dependency group
from the generated `uv.lock`. The CI pins uv to 0.9.5, the version used for this
initialization. When intentionally changing dependencies, run `uv lock`, review the
lockfile and run the checks below. Never edit the lockfile by hand.

## Configuration

`aegis.core.config.Settings` loads constructor values, process environment variables,
`.env` in the working directory, then defaults (in that order). Keys are case
insensitive. Unknown `.env` keys are rejected to catch configuration typos; unrelated
process environment variables are ignored. Local `.env` files are ignored by Git.

| Environment variable | Default | Validation / purpose |
| --- | --- | --- |
| `APP_NAME` | `aegis-ai` | Nonempty service name |
| `APP_VERSION` | `0.1.0` | Nonempty version, used in health and OpenAPI |
| `APP_ENV` | `development` | `development`, `test`, `staging`, `production` |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` |
| `API_HOST` | `127.0.0.1` | Nonempty host without whitespace |
| `API_PORT` | `8000` | Integer from 1 to 65535 |
| `LLM_PROVIDER` | `ollama` | `ollama`, explicit local `vllm`, `fake` (explicit script), or optional `openai` |
| `LLM_MODEL` | `qwen3:4b-instruct-2507-q4_K_M` | Nonempty model ID used by the explicit generation CLI |
| `OLLAMA_CONTEXT_TOKENS` | `8192` | Native generation/warm-up `num_ctx` for configured providers; integer 1024–262144, server controlled |
| `OLLAMA_EMBEDDING_MODEL` | `qwen3-embedding:0.6b` | Installed embedding model |
| `OLLAMA_EMBEDDING_DIMENSIONS` | `1024` | Embedding space dimension, 1–4096; re-embed when changing space |
| `OLLAMA_WARMUP_TIMEOUT_SECONDS` | `180` | Deadline per warm-up call, maximum 180 seconds |
| `OLLAMA_WARMUP_TOTAL_SECONDS` | `300` | Total warm-up deadline, maximum 360 seconds |
| `OLLAMA_RECOVERY_POLL_SECONDS` | `5` | API background readiness interval and initial retry delay, maximum 60 seconds |
| `OLLAMA_RECOVERY_MAX_BACKOFF_SECONDS` | `60` | Capped exponential warm-up retry delay, at least the poll interval, maximum 300 seconds |
| `OLLAMA_DRAIN_TIMEOUT_SECONDS` | `30` | Close admission and wait for composed active calls; maximum 180 seconds |
| `OLLAMA_BASE_URL` | `http://127.0.0.1:11434` | HTTP(S) origin; no credentials, query, fragment or path |
| `VLLM_BASE_URL` | `http://127.0.0.1:18080` | Loopback HTTP origin for the opt-in WSL pilot |
| `VLLM_API_KEY` | unset | SecretStr for the local pilot; supplied from private WSL credentials |
| `OPENAI_API_KEY` | unset | Optional SecretStr; required only by the explicit OpenAI composition helper |

`APP_ENV` is metadata; it does not enable production security or alter behavior.
The startup command below passes host, port and log level from these settings to
Uvicorn. No external clients or service connections are created by configuration.

[WSL vLLM pilot](docs/vllm-wsl-pilot.md) is deployed with pinned Qwen3 4-bit
generation, unchanged Ollama embedding and explicit Ollama fallback. The recorded
pilot R1 suite passes 20 cases including native active drain and concurrent
cancellation; normal defaults remain Ollama. Use [the opt-in profile](infra/vllm-pilot.env.example)
and the private WSL API key described in the report.

[Active-request drain](docs/ollama-r1-active-drain.md) now closes Aegis admission,
waits for active calls, then permits daemon shutdown. Local generation and embedding
composition contexts drain before closing HTTP clients. Direct native signal drain
and per-request CUDA kernel preemption remain unsupported in the tested backend profile.

[R1 technical probes](docs/ollama-r1-technical.md) now record 25 passing cases,
including idle graceful shutdown, batch embedding cancellation, two concurrent
chat streams and labelled HTTP/vector fault injection. Kernel preemption and
native draining under active load remain unaccepted.

For explicit daemon lifecycle and in-flight termination probes, see
[R1 lifecycle results and isolated runner](docs/ollama-r1-lifecycle.md): 12 cases
pass on the recorded host; cooperative disconnect has separate runner evidence.

API startup warms both Qwen3 models in the background. `/health` remains liveness;
`/ready` returns 503 until real chat and embedding inference succeeds, then 200
while both selected digests remain loaded. An API-owned background worker checks
readiness and automatically warms both models again after an outage or eviction,
with bounded attempts and capped exponential retry delays. FE readiness polling
reenables sending after recovery, without an API restart or replaying questions.
Selected digests remain pinned; replacing model revisions requires explicit
operator configuration/restart. See [warm-up, recovery and R1 evidence](docs/ollama-warmup-readiness.md).

## Run a local LLM with Ollama

Start Ollama on your computer, or run `ollama serve` if the server is not already
running. In a separate terminal, check `ollama list`. The configured default is
`qwen3:4b-instruct-2507-q4_K_M`; use a model you have installed or change `LLM_MODEL`.
The application never pulls a model automatically. If you choose to install these
models, run `ollama pull qwen3:4b-instruct-2507-q4_K_M` and
`ollama pull qwen3-embedding:0.6b` yourself. Warm them before the generation CLI:

```powershell
uv run python -m apps.ollama_runtime
```

```powershell
uv run python -m apps.llm --prompt "Tra loi ngan gon: 2 + 2 bang bao nhieu?"
```

You can override the model and request bounds:

```powershell
uv run python -m apps.llm --model qwen3:4b-instruct-2507-q4_K_M --prompt "Hello" --max-output-tokens 64 --timeout 120
```

The CLI returns JSON with the provider, model, output and available usage. `--action`
requests a typed action proposal; it does not execute tools or code. Local inference
needs no API key. Ollama generation permits at most three attempts for explicitly
transient failures, with capped backoff inside one request deadline. There is no
automatic cloud fallback. Ollama must be running
and the selected model must be installed. Local-only runtime dependencies can be
installed with `uv sync --locked --no-dev`; development tests include the optional
OpenAI SDK. Cloud use requires `uv sync --locked --extra openai`, explicit
`LLM_PROVIDER=openai`, `LLM_MODEL` and `OPENAI_API_KEY`.

Configure retry with `OLLAMA_RETRY` JSON in `.env` (see `.env.example`);
`max_attempts=1` disables retries. Responses and terminal errors expose aggregate
usage and per-attempt records. Missing measurements stay `null`, including cost.
See [retry policy and accounting limits](docs/providers.md#p1-04-bounded-retry-and-usage-accounting).

## Run the API locally

From the project root, this command uses all configured server settings:

```powershell
uv run python -c 'import uvicorn; from aegis.core.config import Settings; from apps.api.main import create_app; s = Settings(); uvicorn.run(create_app(s), host=s.api_host, port=s.api_port, log_level=s.log_level.lower())'
```

Alternatively, for development with reload and explicit server arguments:

```powershell
uv run uvicorn apps.api.main:app --reload --host 127.0.0.1 --port 8000
```

The Uvicorn CLI uses its own host, port and logging arguments; it does not
automatically read the application's `API_HOST`, `API_PORT` or `LOG_LEVEL`.
With the defaults, inspect [API docs](http://127.0.0.1:8000/docs) or run:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health
```

Expected HTTP **200**:

```json
{"status": "ok", "service": "aegis-ai", "version": "0.1.0"}
```

This endpoint reports application liveness only. It performs no checks of
databases, models, GPUs, providers or other external systems.

Open [the Vietnamese demo](http://127.0.0.1:8000/demo) after `/ready` returns 200,
or ask a question directly:

```powershell
$body = @{ question = "Giải thích ngắn gọn kiểm thử AI là gì." } | ConvertTo-Json
Invoke-RestMethod http://127.0.0.1:8000/ask -Method Post -ContentType 'application/json; charset=utf-8' -Body ([System.Text.Encoding]::UTF8.GetBytes($body))
```

Responses include `answer`, `provider`, `model`, measured `usage`,
`verification_status: "unverified"` and an experimental-status notice. The API
accepts only `question` (1–4,000 characters), pins the server-configured Ollama
model and caps output at 512 tokens with a 90-second request deadline. Not-ready
models return 503; timeouts return 504; invalid completions return 502.
Only Ollama is supported by this demo; no cloud fallback is selected.
Keep this unauthenticated development API bound to loopback; use synthetic,
non-sensitive questions. See [the full contract and limits](docs/product-demo.md).

## Development checks

```powershell
uv sync --locked
uv run ruff check .
uv run ruff format --check .
uv run mypy aegis apps
uv run pytest -q
```

Use `uv run ruff format .` to format changes. Tests isolate environment variables
and `.env`, and use in-process ASGI/HTTPX MockTransport. Provider contract tests
exercise fake, Ollama HTTP and OpenAI SDK translation without network, keys, GPU or database.
CI runs these same checks on pull requests and pushes to `main`
with read-only repository permissions and no service secrets.

## Current limitations

There is no streaming or automatic live-provider fallback,
durable prompt storage/task binding, production embedding/hybrid/context pipeline,
live-verified MCP transport/server, sandbox,
production authentication/authorization, deployed cache/routing, full task evaluation, durable agent execution,
database integration, frontend or production deployment. The dedicated worker
is an architectural decision, not a runnable service. The API is for local
development; no production security or readiness guarantees are provided.
Empty tracked directories are reserved for future work, not implemented features.
Ollama has a bounded local live generation/action/embedding subset; see the
[R0/R1 evidence and pending gates](docs/r01-live-acceptance.md). OpenAI live acceptance
remains pending. Ollama action output requests a compatible wire JSON Schema and
validates the original contract locally;
OpenAI action output uses JSON object mode. Both validate locally and do not execute
actions. Request limits do not enforce a task-level USD budget.
