# R0/R1 — Local Ollama live acceptance subset

Cập nhật sau báo cáo này: [R1 lifecycle và server cancellation](ollama-r1-lifecycle.md)
đã kiểm ba mục còn NOT_RUN trong daemon cô lập; có 12 PASS và probe cancel/release riêng.
Kết quả bên dưới được giữ theo đúng phạm vi/lượt chạy lịch sử.

Cập nhật hiện tại: [Qwen3 mặc định, warm-up/readiness và R1](ollama-warmup-readiness.md).
Các run và caps bên dưới được giữ làm lịch sử trước thay đổi warm-up.

GPU/model update: [Qwen3 trên RTX 4060](ollama-rtx4060-qwen3.md) ghi nhận cặp mới
100% GPU, lượt đầu timeout và các lượt warm/reload đạt. Các số đo CPU/VRAM=0 bên
dưới là lịch sử của cặp model/lượt chạy trước, không mô tả cấu hình hiện tại.

## Outcome and evidence

**R0: PARTIAL. R1: PARTIAL.** The executed live subset passes **9 cases**;
**3 additional cases remain NOT_RUN**. This accepts selected adapter behavior on
fixed synthetic inputs, not model quality, financial analysis, production security,
a task-wide budget, complete G1 acceptance or complete R0/R1 acceptance.

Final run: `b4c437b4f98d4329b40f3f433a25cb4d`, recorded at
`2026-12-20T17:45:57.882860+00:00` (21 December in Asia/Bangkok).
Baseline: `e6a030aa9ace7182a965693ed2662d17649eb6a3` plus the uncommitted
implementation; relevant source bytes and `uv.lock` are hashed separately.

Local evidence: [final JSON](../evals/runs/ollama-live-r01-acceptance.json), SHA-256
`93da9557b78f033aecfb74267fd3cf7f5184dac7b4dd007d85983682bfe23ef1`.
Reports remain ignored under `evals/runs/`, outside distributions; the link needs
that retained local file. Hashes detect byte differences, not authenticity.

## Environment observed

| Item | Observation |
| --- | --- |
| Host | Windows 11 Pro, build 10.0.26300, AMD64 |
| Python / uv | 3.12.0 / 0.9.5 |
| Physical memory visible to OS | 33,392,404 KiB; free memory recorded per run |
| GPU inventory | NVIDIA RTX 4060, 8,188 MiB, driver 617.14 |
| Endpoint / final server | `http://127.0.0.1:11434` / Ollama 0.40.25 |
| Generation | `qwen2.5:7b-instruct`, Q4_K_M, 4,683,087,332 bytes |
| Generation digest | `845dbda0ea48ed749caafd9e6037047aa19acfcfd82e704d7ca97d631a0b697e` |
| Embedding | `embeddinggemma:300m`, BF16, 621,875,917 bytes, 768 native dimensions |
| Embedding digest | `85462619ee721b466c5927d109d4cb765861907d5417b9109caebc4e614679f1` |
| Observed libraries | HTTPX 0.29.0, Pydantic 2.14.4; lockfile hash in JSON |

Only the chat model was initially installed. EmbeddingGemma was explicitly pulled
once during this task; the application/runner never pulls automatically.
The first server reported 0.30.8; following an unavailable-server observation and
explicit headless restart, it reported 0.40.25. No updater command was issued by
this implementation. The final run verifies the newer environment; do not combine
these versions into a performance comparison.

GPU availability does not establish GPU inference. Final `/api/ps` reported
`size_vram=0` for both loaded models: hardware acceleration is not accepted by
this evidence. CPU inference is still genuine inference. A loaded model also
does not identify whether a particular request is still executing.

## Implementation and architecture

- [Runner](../apps/ollama_live.py): application-layer composition of native
  generation/embedding adapters, real HTTP transport, zero retries, no proxy
  environment, no redirects and explicit loopback IP origins. Prompts are fixed
  synthetic strings. Existing `.env`, fake smoke and retry composition stay separate.
- Preflight checks installed local models, optional expected digests, capabilities
  and native dimensions. Model system/template data, settings dumps, credentials
  and raw HTTP trace payloads are not serialized. Metadata fields are whitelisted.
- Digests are observed before/after the suite, not attested on each inference
  response. Changing tags concurrently is unsupported; point-in-time observations
  do not prevent tag drift between checks.
- Trace records method/path/body-transmission completion only. Cancellation waits
  for body transmission; completed-before-cancel is NOT_RUN, never PASS. Tiny
  client deadlines may expire before dispatch, explicitly shown in the ledger.
- [Manual workflow](../.github/workflows/ollama-live.yml) is separate from PR CI.
  It requires a trusted Linux self-hosted runner labelled `ollama-live`, installed
  models and explicit digests. No remote workflow run occurred. Do not execute
  untrusted PR code on that runner.
- [Runner tests](../tests/unit/test_ollama_live.py) use `offline-test` evidence and
  MockTransport. Their success is not counted as live-model evidence.

### Live-discovered schema fix

Ollama 0.30.8 rejected the canonical action schema with HTTP 400 because its grammar
converter required anchored patterns; nonblank Content uses `\S`.
The failed action is retained in [initial evidence](../evals/runs/ollama-live-initial.json).

The [native adapter](../apps/adapters/ollama.py) copies its wire schema and removes
only that specific pattern. Other schema constraints stay present. The canonical
schema remains in the instruction and the original Pydantic contract remains
mandatory when normalizing output. Whitespace-only STOP reasons/RUN_CODE contents
remain rejected, including Unicode whitespace; rejected usage is retained. Schema
mutation and these failure cases have regression tests. No tool/code is executed.
The final STOP action passed on 0.40.25; the patched adapter was not rerun on the
older server after the version change.

## R0 acceptance matrix

| Requirement | Status | Evidence or remaining work |
| --- | --- | --- |
| Environment/config/source/model inventory | PASS, local scope | JSON: OS/Python/GPU/memory/disk/dependencies, source hashes, endpoint, model digests/dimensions |
| Reproducible bounded command | PASS | Command/caps below; direct single-attempt adapters and request ledger |
| Separate live/offline evidence and honest statuses | PASS locally | Tests labelled offline; CLI retains FAIL/BLOCKED/NOT_RUN and safe errors |
| Fixed non-sensitive inputs | PASS for this scope | No private dataset, arbitrary prompts, `.env` dump or provider exception bodies |
| Full staging/identity/dependency inventory | OPEN | Approved BNPL schema/endpoint, production identity and sandbox VM not accepted here |
| 120 cases, 80/40 split and quality/latency/cost thresholds | OPEN | Connectivity fixtures are not the benchmark; thresholds remain to be ratified |
| Production rollout/rollback, spending/recovery controls | OPEN | No paid route/deployment; durable task accounting and operational recovery remain future work |
| Remote live CI | NOT_RUN | Workflow supplied; runner provisioning and actual CI execution remain required |

## R1 live case results

| Case | Status | Observation |
| --- | --- | --- |
| Generation text | PASS | Exact `AEGIS_LIVE_OK`; 47 input / 7 output / 54 total reported tokens |
| Structured action | PASS | STOP / `synthetic-live-check`; 612 input / 27 output / 639 total; no execution |
| Embedding batch/order | PASS | Two finite nonzero 768D vectors; deltas against reversed batch and independent single-input calls all 0.0; different inputs have different vectors |
| Missing generation model | PASS | Real loopback request gives typed INVALID_INPUT; no pull/retry/fallback |
| Missing embedding model | PASS | Real request gives typed INVALID_INPUT; no chat-model substitution |
| Generation client deadline | PASS, client boundary | TIMEOUT; trace shows body not sent, so this does not test post-dispatch slow inference |
| Embedding client deadline | PASS, client boundary | TIMEOUT; same pre-transmission limitation |
| Generation client cancellation | PASS, client boundary | Body sent, then CancelledError; server execution and usage remain unknown |
| Embedding client cancellation | PASS, client boundary | Body sent, then CancelledError; server execution and usage remain unknown |
| Controlled real daemon stop/restart | NOT_RUN | Actual endpoint failure/startup was observed, but not a controlled lifecycle acceptance case |
| Malformed live model response | NOT_RUN | Local validation has offline failure tests; no malformed final live response was forced/observed |
| Server-side inference termination | NOT_RUN | Client cancellation and loaded-model inventory do not prove termination/resource release |

Both digests stayed unchanged across the final suite. To close full failure gates,
add an isolated daemon lifecycle case, bounded post-dispatch slow-response tests,
separately labelled wire-fault evidence and authoritative server-side request/
resource observations. Do not stop shared services merely to obtain a PASS.

## Bounds and usage

| Bound | Setting |
| --- | --- |
| Model HTTP request entries | Maximum 12, including single-input reference calls and negative probes |
| Metadata HTTP entries | Maximum 8; final run used 6 |
| Concurrency / retries | One operation at a time / zero retries |
| Output | Maximum 64 requested tokens per generation |
| Generation / embedding request deadline | 90 / 30 seconds |
| Complete HTTP suite | 240-second deadline; final elapsed 8.125 seconds |
| Inputs | Fixed synthetic prompts and two embedding strings, also tested in reverse |

Twelve model request entries were recorded; ten reached body-transmission completion.
This is not ten successful/billed inferences. There is no hard total-token
reservation or shared task ledger. Input tokens are provider measurements, not
trusted tokenizer bounds. Client deadlines do not forcibly preempt server work.
Concurrency is bounded at the client; cancelled requests can leave server work
active while a later client operation starts.

USD measurements remain null. Total suite tokens/USD remain null because negative,
cancelled or timed-out work can have unknown usage; per-completion values remain
available. Null does not mean zero. These timings are not a benchmark, and vector
equality across different runtime versions has not been established.

## Reproduce and stop

Final local quality checks pass: `uv run ruff check .`,
`uv run ruff format --check .`, `uv run mypy aegis apps` (125 source files) and
`uv run pytest -q` (**3,079 passed**). The 40 new offline cases consist of 34 runner
cases and six adapter nonblank regressions. The focused runner/native-adapter suite
passes 82 cases. These counts are separate from the nine live cases above.

Caller cancellation and consistently reversed vector batches both reproduced
runner false-success paths before their fixes. Cancellation now propagates when
the suite caller is cancelled; embedding order is checked against single-input
vectors as well as reversed batches. Neither regression is represented as a live
server fault or an inference-quality benchmark.

Ollama must already serve both installed models. This command does not start/stop/
update services, pull models or send cloud requests. Pin the observed server
version when reproducing the exact environment; other versions are separate runs.

```powershell
uv run python -m apps.ollama_live --generation-model qwen2.5:7b-instruct --embedding-model embeddinggemma:300m --embedding-dimensions 768 --expected-generation-digest 845dbda0ea48ed749caafd9e6037047aa19acfcfd82e704d7ca97d631a0b697e --expected-embedding-digest 85462619ee721b466c5927d109d4cb765861907d5417b9109caebc4e614679f1 --output evals/runs/ollama-live-recheck.json
```

Exit 0 means the nine requested cases passed, not full R0/R1 acceptance; the three
pending cases remain NOT_RUN. Exit 1 means failure/blocked prerequisite. Exit 2
means invalid configuration or a required case that could not be exercised.
Missing services/models are not silently skipped or replaced by fake results.

Ctrl+C cancels the client; investigate server work independently. Models may stay
loaded until normal keep-alive expiry. Use `ollama stop` for an explicit unused
model only after checking other users. Do not kill shared services or delete models
as automatic cleanup. Rollback the application composition separately from runtime
installation; it must not disable policy or relabel fake evidence as live.

See [migration plan](real-runtime-migration-plan.md), [providers](providers.md) and
[test plan](test-plan.md). Generated evidence must be retained separately from code.
