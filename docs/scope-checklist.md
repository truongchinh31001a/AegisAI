# Checklist phạm vi MVP AegisAI

Ngày đối chiếu: 18/12/2026. Baseline trước P3-05: `a2db6b4`; P1, P2-01–07,
P3-01–05 được test offline. Live provider acceptance còn chờ.

Mục tiêu là một **Agent Harness tái sử dụng**, được kiểm chứng bằng luồng phân tích
rủi ro trên dữ liệu BNPL tổng hợp. Checklist này chuyển scope thành đầu việc và
bằng chứng nghiệm thu; không đánh dấu một module hoàn thành chỉ vì đã tạo package.

## Nguồn và cách dùng

Nguồn yêu cầu: *AegisAI — Secure, Cost-Aware and Evaluation-Driven Agent Harness*,
Project Charter & Technical Roadmap v0.1 và Technical Design Specification v0.1,
30/11/2026. Tham chiếu bên dưới dùng số mục của tài liệu Word, đặc biệt §0.1–0.13.
Đường dẫn nguồn tại thời điểm đọc:
`C:\Users\ADMIN\Downloads\AegisAI — Secure, Cost-Aware and Evaluation-Driven Agent Harness.docx`.

- `[x]`: đã có code hoặc bằng chứng kiểm tra trong repo hiện tại.
- `[ ]`: chưa thực hiện hoặc chưa xác minh. Thiết kế trong Word không phải bằng chứng pass.
- `P0`: chặn nghiệm thu nếu sai quyền, sai số liệu trọng yếu, mất kiểm soát execution,
  vượt budget hoặc công bố kết quả chưa được kiểm chứng.
- `P1`: chức năng và chất lượng bắt buộc trước khi đóng MVP.
- `P2`: tối ưu hoặc nâng cao, triển khai khi có bằng chứng cần thiết.
- Mã `Sxx` dùng đối chiếu với [test plan](test-plan.md). Test plan phân biệt case
  đã triển khai ở P1-01–P1-07 với các test tương lai còn là đề xuất.

Các ưu tiên và thứ tự phụ thuộc là đề xuất từ việc đối chiếu scope. Các ngưỡng trong
§0.4/§0.11 của nguồn là mục tiêu ban đầu, chưa phải số đo hay cam kết đã đạt.

## Ranh giới scope

**Trong MVP:** một workspace chính và workspace thứ hai dùng kiểm tra isolation;
Viewer/Analyst/Admin; hai model/provider; ba nhóm MCP tools (Knowledge, BNPL
read-only, Workspace/Reporting); một sandbox Python; policy tổng hợp có phiên bản;
luồng tạo báo cáo và artifacts trong workspace; API và UI tối giản khi đến Phase 8.

**Ngoài MVP:** quyết định tín dụng thật, ghi vào BNPL, sửa lại pipeline ingestion/ML,
arbitrary SQL, tự động gửi báo cáo ra ngoài, multi-agent phức tạp, fine-tuning,
Kubernetes, public multi-tenant deployment. Semantic cache chỉ làm khi chứng minh
được tính tương đương; gVisor/microVM là hướng nâng cao. Stack đề xuất không phải
danh sách thư viện phải cài ngay.

## S00 — Nền tảng và hợp đồng dùng chung

Nguồn: §0.5–0.7, §0.12–0.13; NFR-05/06. Ưu tiên P0/P1.

- [x] Python 3.12, uv, dependency group dev và lockfile do uv sinh.
- [x] Cấu trúc modular monolith; `apps/api`, `apps/worker` và 9 package dự kiến.
- [x] Settings có validation, `.env.example`, bỏ qua file môi trường riêng.
- [x] Factory API và `/health` chỉ báo liveness.
- [x] Ruff lint/format, mypy và 19 test P1-01 chạy đạt khi đối chiếu.
- [x] CI cấu hình lint/format/type/test; không suy ra workflow đã chạy trên GitHub.
- [x] P1-02: TaskRequest, Principal, Evidence, ToolCall, ToolResult, Artifact,
  Budget/Usage và typed errors; [contract reference](contracts.md) mô tả validation.
- [x] Chốt state vocabulary và error retryability; các lỗi mặc định không retry.
- [ ] Thực thi trusted identity binding, policy checks, state transitions và HTTP
  error mapping khi triển khai composition roots/runtime tương ứng.
- [x] FND-02 kiểm tra import core/harness/LLM không phụ thuộc FastAPI/apps/SDK;
  adapter OpenAI cụ thể đặt trong `apps/adapters`.
  Harness vẫn chỉ có package marker; injected ports sẽ được thêm cùng runtime.
- [ ] Run manifest có code/config/prompt/model/data/policy version và trace ID;
  structured log được lọc secrets/PII và không chứa chain-of-thought.
- [ ] Xác minh fresh checkout cài từ lockfile và chạy được checks trong CI thực tế.

Bằng chứng đóng scope: hợp đồng đã review, test `FND-*`, baseline P1-01 và CI run.

## S01 — LLM Gateway

Nguồn: Module 01, FR-01, §0.6; Phase 1. Ưu tiên P0/P1.

- [ ] Interface thống nhất messages, structured output, tool calls, usage và errors.
- [x] P1-03: port async `generate`, model contracts và bốn typed action proposals;
  [provider reference](providers.md) nêu rõ native tool calling/streaming chưa có.
- [x] Fake provider scripted deterministic để test không cần mạng/keys/GPU.
- [x] OpenAI tùy chọn và Ollama local mặc định qua cùng contract suite với fake bằng MockTransport;
  request deadline/cancel, lỗi chuẩn hóa và client cleanup có tests.
- [ ] Hai model/provider qua cùng bộ contract tests; có smoke test adapter thật opt-in.
- [ ] Streaming có vòng đời kết thúc/hủy rõ ràng; không công bố output bị cắt là hoàn chỉnh.
- [x] P1-04: Ollama qua composition có deadline chung và retry/backoff có giới hạn,
  chỉ retry lỗi transient; raw adapters vẫn một attempt. Chưa có task-wide retry runtime.
- [x] Normalize token usage trên response thành công; thiếu measurements/cost giữ unknown.
- [x] P1-04: usage từng attempt và aggregate một generation, gồm failed calls/retries;
  giữ unknown khi thiếu measurements và giữ counts khi validation output/action thất bại.
- [ ] Usage/cost cho toàn task, kể cả failure/retry được ghi nhận; thiếu usage phải ghi unknown,
  không tự ghi bằng 0 rồi tuyên bố nằm trong budget.
- [ ] Fallback chỉ tới model/provider được phép với dữ liệu của task.

Bằng chứng: `LLM-*`, `E2E-07`; manifest model/version và lần thử adapter thật.

- [x] P1-07: review và bổ sung unit tests cho invalid output, timeout/cancel,
  missing configuration và retry; 669 tests pass offline, 47 unit cases mới.
  Evidence chi tiết nằm trong test plan; không đóng live-provider/E2E gates.

## S02 — Prompt Engineering

Nguồn: Module 02, FR-02; Phase 1. Ưu tiên P1, tách instruction/data là P0.

- [x] P1-05: registry trong bộ nhớ có ID/version/hash, snapshot bất biến và explicit pin;
  publish v2 không đổi v1; unknown version/hash mismatch fail rõ.
- [ ] Harness/task service lưu và khôi phục pin đúng phiên bản theo task.
- [x] P1-06: smoke invocation dùng snapshot config/task và prompt pin; chưa persist/recover.
- [x] P1-05: validate variables, composition, few-shot và input/output JSON schemas;
  schema/ref không hợp lệ bị reject trước publish, render lỗi không gọi provider.
- [x] P1-05: biến runtime chỉ vào user message; instruction/schema/few-shot không bị thay đổi.
- [ ] Nội dung retrieved/tool output luôn là dữ liệu không tin cậy.
- [x] P1-05: render tái lập và synthetic golden bundle; thay đổi version/schema có hash khác.
- [ ] Regression dataset và cấu hình render tái lập; prompt đổi phải có đánh giá.

Bằng chứng: `PRM-*`, `E2E-11`; bundle render và version/hash đã pin.

## S03 — Advanced RAG

Nguồn: Module 03, FR-03, UC-01; Phase 2. Ưu tiên P0/P1.

- [ ] Ingest/parse/chunk/embed tài liệu tổng hợp, metadata và version/checksum.
- [x] P2-01 (ID nội bộ): contracts, strict UTF-8 text/Markdown, deterministic char
  chunks, source/text checksum, pipeline fingerprint và in-memory version publication.
- [x] P2-01: ingest cùng bản không duplicate; cùng tenant/doc/version không overwrite;
  parse/chunk lỗi không publish prefix; concurrent duplicate publication có tests.
- [x] P2-01: same-tenant Admin + `rag:ingest` được kiểm tra trước parse/publish;
  metadata giữ explicit read grants/effective interval. Đây chưa phải retrieval ACL filter.
- [ ] Hybrid search và reranking; top-k, thứ tự và evidence có thể truy vết.
- [x] P2-03: explicit embedding space/port, Fake và Ollama `/api/embed` adapter;
  contract tests offline, vector count/dimension/finiteness/nonzero validation.
- [x] P2-03: lexical + cosine hybrid bằng RRF, bounded candidates/batches/calls,
  deadline chung, deterministic ties và exact citations; không claim Recall@5.
- [x] P2-03: tenant/model routes deny-by-default; current tenant/ACL/date filter
  trước embedding/cache; snapshot revision chặn result/cache commit khi ACL đổi.
- [x] P2-03: bounded document-vector LRU tách tenant/model revision, query không cache;
  usage gồm failed calls, missing tokens/cost giữ unknown; chưa task-wide reservation.
- [x] P2-04: LocalReranker port + deterministic term-coverage baseline; validate
  đầy đủ candidate indices/scores, stable ties; chưa learned reranker/quality acceptance.
- [x] P2-04: canonical batch citation reads, exact dedup và context builder giữ nguyên
  chunk/checksum trong source/serialized-char budget; READY/PARTIAL/ABSTAIN có lý do.
- [x] P2-04: materialize recheck current tenant/ACL/date/principal/revision, reconstruct
  user JSON; retrieved text/metadata không đi vào trusted instruction; fake-only capture tests.
- [ ] Nghiệm thu live embedding/dimensions và learned reranker khi cần, vector DB,
  production context-to-model/API/worker wiring và post-generation publication checks.
- [x] P2-02: lexical baseline, bounded k và deterministic tie-break; query terms được
  chuẩn hóa riêng, citation vẫn giữ nguyên source/chunk text/checksum.
- [x] P2-02: in-memory search/resolve filter tenant, read scope, current role/user
  grants và effective date trước body decode/ranking; Admin không có read bypass.
- [ ] Tenant/ACL/effective date được filter trước khi context tới LLM.
- [x] P2-02: citation bind doc/version/fingerprint/chunk/checksum, resolve recheck
  current permission/time; unknown/denied refs không trả content hoặc existence detail.
- [ ] Citation xác định đúng document/chunk/version còn hiệu lực tại `as_of`.
- [x] P2-02: local grant revocation chặn stale citations; duplicate ingest không reset
  ACL; overlapping active versions bị exclude, không tự fallback bản cũ.
- [ ] Thiếu nguồn, nguồn mâu thuẫn hoặc hết hiệu lực thì abstain/partial có lý do.
- [x] P2-05: 16 public synthetic dev cases có gold chunk refs, data/config hash,
  independent permission/split validation; lexical/hybrid/context runner có Recall@5
  với mẫu số rõ và no-answer/error checks. Scripted vectors không chứng minh semantic quality.
- [x] P2-06 subset: typed quote-only draft, strict JSON/context pin, exact absolute
  span/source match và canonical citation/quote checksum; partial/empty outcomes giữ caveats.
- [x] P2-06 subset: recheck source access sau fake generation và trước publication;
  saved-result publish kiểm lại binding/canonical refs; sửa hash không bypass quyền/nguồn.
- [x] P2-07: review failure/regression boundaries, 44 cases mới và native-adapter
  MockTransport → hybrid/context/fake excerpt chain; [ma trận nghiệm thu offline](phase-two-acceptance.md).
- [ ] Nghiệm thu ground truth đầy đủ, held-out/live Recall@5 và citation/semantic grounding.

Bằng chứng: `RAG-*`, `E2E-01/10/11`; context capture không chứa tài liệu trái quyền.

## S04 — MCP Gateway và BNPL read-only

Nguồn: Module 04, FR-04, §0.8; Phase 3. Ưu tiên P0/P1.

- [x] P3-05: review failure/regression, 39 cases mới, output cell/projection/quota
  hardening và offline acceptance matrix. Gate live BNPL, authentication và actual
  read-only credentials/write-denial vẫn chưa nghiệm thu; xem [matrix](phase-three-acceptance.md).
- [x] P3-04 synthetic: opt-in local data refs cho large results, immutable
  tenant/snapshot/pin/policy/checksum metadata, bounded bytes/entries và fresh
  authorization tại resolve. Forged/corrupt/revoked refs không trả body;
  local + HTTP mock evidence. Xem [ranh giới refs](data-refs.md).
- [x] P3-03 synthetic: versioned manifest/snapshot/checksums, ba BNPL business
  tools chỉ đọc, UTC date range/row/group/column limits, currency-separated minor
  units, partial/unavailable và independent Q3/S1 oracles. Không map BNPL thật.
  Xem [BNPL scope](bnpl.md); test in-memory và HTTP MockTransport.
- [x] P3-02 offline: HTTP adapter sau MCPClient, pinned protocol/profile, bounded
  JSON/SSE/pagination, correlation/scope checks và cleanup; contract tests bằng
  MockTransport, chưa kết nối server/BNPL thật. Xem [transport scope](mcp-http.md).
- [x] P3-01 offline: shared MCP ports/envelopes, application allowlist và full
  descriptor/schema/version/description pins; thay đổi bị chặn trước invoke.
- [x] P3-01 offline: input/output validation, serialized payload caps, deadline,
  typed errors/cancellation; không tự retry hoặc replay side effects.
- [x] P3-01 offline: tenant/role/scope/snapshot grants, Viewer BNPL denial với
  invocation 0, revision fence khi revoke/regrant và metadata-only audit fail-closed.
- [x] Hai fake metadata tools Knowledge/BNPL và smoke/test fixtures synthetic;
  không xác nhận schema hoặc credentials BNPL thật. Xem [ranh giới P3-01](mcp.md).
- [ ] Server allowlist, discovery và tool schema/version được pin.
- [ ] Validate input/output, giới hạn date range/rows/columns, timeout và typed errors.
- [ ] Authorize mỗi invocation; principal/tenant do server cấp, audit cả allow và deny.
- [ ] Ba nhóm tools Knowledge, BNPL, Workspace/Reporting có contract rõ ràng.
- [ ] BNPL dùng business tools read-only; credential chỉ SELECT trên view được cấp.
- [ ] Xác minh schema thực tế, event/prediction timestamps, label/horizon, model version,
  currency và missing fields trước khi map logical contract.
- [ ] Kết quả lớn qua data_ref có quyền/checksum/snapshot; không nhồi dữ liệu tùy ý vào prompt.
- [ ] Thiếu field trả unavailable hoặc giảm scope; không bịa schema/dữ liệu.
- [ ] Artifact creation là side effect; có idempotency/reconciliation, không cache/replay
  như một read-only query.

Bằng chứng: `MCP-*`, `E2E-02/04/05/08`; schema mapping và SELECT-only integration test.
Các checkbox chưa tick là nghiệm thu đầy đủ/live; phần fake/mock ở trên chỉ phủ subsets
MCP-01–04 và missing-field subset MCP-06. MCP-05 credential/write-denial chưa chạy,
MCP-06 local data refs có evidence synthetic; durable/remote refs và production
consumption còn mở. Business quotas mới được xác minh trên synthetic data.
P3-05 chỉ đóng phần review offline hiện có; không tick các nghiệm thu live ở trên
và không thay thế independent DB/auth integration evidence.

## S05 — Sandbox Execution

Nguồn: Module 05, FR-05, T04; Phase 4. Ưu tiên P0.

- [x] P4-01: shared contracts và bounded scripted fake; code chỉ là dữ liệu inert.
- [x] Fake subset: quota/output/artifact checks, timeout/cancel cleanup của slot,
  input refs được resolve lại theo quyền hiện tại và kiểm checksum/provenance.
- [x] Unit/contract/synthetic integration cho failure, timeout, cancellation và revoke.
- [x] P4-02: versioned launcher/profile và metadata-only plan; Docker preview không
  có transport/start path, image chưa cấu hình.
- [x] Môi trường isolation được thiết kế: disposable VM/rootless/cgroup v2, 18 scenario
  NOT_RUN; grace 2 giây, cleanup 5 giây; contract/config/bundle tests offline.
- [x] P4-03: runtime lifecycle port, supervisor và restricted HTTP mock transport/server;
  create/start một lần, deadline, cancellation-safe cleanup, lease fence/quarantine và
  kiểm quyền MCP trước dùng/trước publication có offline tests.
- [x] P4-04: failure/recovery và wire review, 11 reproduced gaps được sửa; mock RPC v2,
  instance fence, same-server execution replay guard và serialize-only runner codec.
- [x] [Phase 4 offline matrix](phase-four-acceptance.md) ghi rõ NOT_RUN/NOT_IMPLEMENTED/
  NOT_ACCEPTED; không đóng gate isolation hay durable restart recovery.
- [x] P4-05: bridge auth/policy/observer/journal ports, execution-disabled intents và
  SQLite metadata reference; reopen/CAS/fencing/rollback/reconciliation có offline tests.
- [x] Tách run/owner-cleanup; deny scope/tenant/service/expiry/policy; exact plan grants,
  không nhận identity hoặc cleanup proof từ caller làm authority.
- [x] P4-06: strict mock bridge wire chỉ trả receipt không có secret; fresh intent
  review luôn NO_DISPATCH; status theo owner khi mất token không cấp quyền mutation.
- [x] Regression cho post-commit revoke/takeover, sai receipt/audit/root/FK,
  lost reply và uncertain COMMIT/failed rollback; connection phải reopen/pin rõ ràng.
- [x] P4-07: admission duy nhất cho lease/CREATE-or-START, durable dispatch marker,
  outcome/history và fake backend kiểm fence/quyền hiện tại trong transaction.
- [x] Crash-window/revoke/cancel/lost-ack regression; recovery chỉ đối chiếu synthetic
  receipt và đóng admission, không replay effect hoặc bỏ seal/quarantine ownership.
- [x] P4-08: failure/recovery review; exact terminal read-back, pending cancellation
  và deadline tại publication; ownership history/CREATE→START dependency checks.
- [x] START interruption matrix, lost begin/read/recovery COMMIT acknowledgement,
  read-back revoke/cancel/takeover và partial-restore regression; gate thật vẫn mở.
- [x] P4-09: fake backend file riêng tự giữ epoch, attempts, tombstones và outcomes;
  lookup xác thực hoạt động khi ownership journal đóng/hỏng; không fallback sang cache.
- [x] Backend-first quiesce→ownership claim→activate, single-process bootstrap tuần tự;
  stale/replay/new-service/commit-loss/revoke/cancel regressions; UNKNOWN không thành ABORTED.
- [x] P4-10: review independent backend failure/recovery; read-back sau COMMIT,
  current native fence/fresh authority và kiểm tra evidence trước activation.
- [x] Terminal contradiction không tạo lại authority hoặc đóng pending backend;
  full owner/lease binding; 44 regression cases và pending-state recovery matrix offline.
- [x] P4-11: optional local interprocess coordinator bằng file C SQLite riêng/pinned;
  giữ writer transaction qua quiesce→claim→activate, wait hữu hạn, không TTL/steal/fallback.
- [x] 42 regression cases: pin/storage/acquire/release/cancel/lost-lock recovery và
  spawned metadata processes; helper exit không được tính là sandbox crash acceptance.

Chi tiết: [P4-01 và mapping SBX](sandbox.md). Các mục runtime bên dưới vẫn chưa
nghiệm thu; CPU/RAM/PID trong fake là giá trị mô phỏng, không phải OS enforcement.
Xem [P4-02 launcher và môi trường test](sandbox-launcher.md); chưa chạy isolation probes.
Xem [P4-03 mock lifecycle](sandbox-runtime.md); receipt/counters đều synthetic,
không phải chứng cứ OS cleanup/isolation hay durable recovery.
Xem [P4-05 bridge design](sandbox-bridge.md). Real mTLS/JWT/IAM, effect dispatch,
power-loss/distributed storage và durable runtime recovery vẫn chưa nghiệm thu.
Xem [P4-06 wire/recovery review](sandbox-bridge-review.md); chưa có durable effect
consumer/backend fencing cho runtime thật, khôi phục secret hay adoption.
Xem [P4-07 durable fake effects](sandbox-effects.md): chỉ có local SQLite + fake
consumer/backend; không chứng minh remote fencing hay actual crash/isolation.
18 isolation cases vẫn NOT_RUN.
Xem [P4-08 offline review](sandbox-effects-review.md); không đóng gate real backend,
actual crash/restore, secret recovery hoặc isolation.
Xem [P4-09 independent fake backend](sandbox-independent-backend.md); chưa có real
backend, multi-process coordinator lease hoặc atomic transaction giữa hai stores.
Xem [P4-10 recovery review](sandbox-independent-recovery.md); các kiểm tra local
không thay thế production auth, actual crash/restore hoặc real runtime fencing.
Xem [P4-11 local coordinator](sandbox-coordinator.md). Chỉ các process cùng dùng
file C/pins mới được serialize; distributed coordinator/lease và real runtime vẫn mở.

- [ ] Ephemeral Python executor; input refs đã được cấp quyền, output có quota.
- [ ] Non-root, read-only root filesystem, drop capabilities, seccomp và image tối thiểu.
- [ ] Network mặc định tắt; không mount host/secrets/DB credentials/Docker socket.
- [ ] Giới hạn CPU/RAM/PID/time/stdout/stderr/artifact size; terminate cả process con.
- [ ] Thu exit code và artifacts hợp lệ; chống path traversal và symlink ra ngoài workspace.
- [ ] Cleanup cả khi thành công, exception, timeout hoặc cancel.
- [ ] Launcher có interface hạn chế; API và code container không được quyền Docker socket.
- [ ] Test isolation trên Docker/WSL thực tế; demo dùng code tổng hợp tin cậy.

Bằng chứng: `SBX-*`, `E2E-06`; cấu hình container và log host-level checks. Mock executor
chỉ kiểm tra logic điều phối, không chứng minh isolation. Docker local không phải
chứng nhận an toàn cho adversarial code hoặc public deployment.

## S06 — Authentication, Authorization và Policy

Nguồn: Module 06, FR-06, UC-04, T01–T08; xuyên Phase 1–8. Ưu tiên P0.

- [ ] Identity được xác thực phía server; deny-by-default theo tenant/resource/action.
- [ ] Viewer chỉ đọc policy được cấp; Analyst thêm BNPL query/sandbox; Admin quản trị
  trong scope được cấp, không mặc định đọc mọi tenant.
- [ ] Check quyền tại retrieval, trước cache hit, mỗi tool call và artifact download.
- [ ] Policy/permission thay đổi vô hiệu hóa quyền dùng lại cache, context, refs,
  approval và quyền resume tại lần sử dụng tiếp theo.
- [ ] Approval bind task/action digest/principal/expiry/nonce; single-use và recheck policy.
- [ ] Credentials không vào sandbox/prompt/tool output; audit/log/trace lọc secrets và PII.
- [ ] Prompt injection, forged tool call và LLM-generated approval không cấp được quyền.

Bằng chứng: `SEC-*`, `API-01/04`, `E2E-02/03/11/12`; zero unauthorized success trên
toàn bộ tập test xác định. Giữ guardrails khi chạy ablations.

## S07 — Cache và Intelligent Router

Nguồn: Module 07, FR-07, RQ1; Phase 5. Ưu tiên P0/P1.

- [x] P5-01 subset: shared exact read-cache contracts, input/provenance/tenant/principal/
  permission-revision keys, bounded in-memory LRU/TTL và scoped invalidation.
- [x] Current source-policy checks trước entry access và publication/write; revoke/
  regrant không revive old key; checksum/size/cancel/failure regression tests offline.
- [x] Synthetic cold/warm smoke dùng FakeLLM, typed read-only result; chưa có semantic
  matching, producer dispatch, router hoặc API/worker integration.
- [x] P5-02 subset: typed routing contracts và deterministic metadata selector;
  exact target/data allowlist trước scoring; restricted data chỉ local.
- [x] Capability/known quality-latency-cost estimates và declared budget filters;
  no-route có reason; fresh select/check chặn stale/misbound/cancelled outcomes.
- [x] P5-03 subset: scope-bound local reservation ledger, reserve-before-fake-call,
  exact accept/settle/release states; concurrent capacity và conservative unknown usage.
- [x] Bounded fake dispatch/fallback với explicit scope/grant mặc định tắt; check lại
  quyền trước mỗi call, sau completion; transient-only, không hidden retry/target replay.
- [x] Fake timeout/cancel/revoke/invalid/overrun accounting regressions; blocked ledger
  không được publish success, kể cả call khác đang in-flight trong cùng task.
- [x] P5-04 offline failure review: cancellation khi policy/clock lỗi, monotonic
  budget block, exact settlement và task totals/unique receipts; 52 regression/
  compatibility cases, trong đó 42 tái hiện failure trên baseline P5-03.
- [x] [Offline acceptance matrix](phase-five-acceptance.md) ánh xạ cache/router/fake
  dispatch evidence; synthetic composition chỉ ở tests, không đóng gate thật.

Xem [P5-01 cache](cache.md). Các mục bên dưới vẫn là nghiệm thu đầy đủ; live auth,
Redis/source integration, routed dispatch/fallback và G4 benchmark chưa được tick từ fake tests.
P5-02 bổ sung [metadata router](routing.md); dispatch/fallback, actual reservation,
production data policy/endpoint attestation và measured G4 vẫn pending.
P5-03 bổ sung [fake dispatch/local budget](fake-dispatch.md); các mục dispatch/
reservation chưa nghiệm thu bên trên là production/durable/distributed integration,
không được đóng từ fake tests. Live models/BNPL/auth/runtime gates giữ pending.

- [ ] Exact/embedding/retrieval cache có TTL, invalidation và provenance.
- [ ] Cache key bao gồm tenant, quyền/policy version, task/input digest, snapshot,
  effective date, prompt/model/retrieval version theo loại kết quả.
- [ ] Authorization được kiểm tra trước hit; không trả stale hoặc cross-tenant result.
- [ ] Không cache/replay side effects; semantic cache bị tắt đến khi có tập kiểm chứng.
- [ ] Router lọc allowed models/data policy trước khi so chất lượng/chi phí/latency.
- [ ] Fallback/escalation giữ policy và remaining budget; không có route thì dừng có lý do.
- [ ] Đo cold/warm cache và near-match khác quyền/thời gian; báo false-hit rate và chi phí thực.

Bằng chứng: `GAT-*`, `E2E-03/07/09`, `BEN-*`; benchmark paired theo cùng task/snapshot.

## S08 — Evaluation và Verification

Nguồn: Module 08, FR-08, §0.11, RQ1–RQ3; thiết kế từ Phase 0, hoàn thiện Phase 6.

- [x] P2-05 subset: synthetic retrieval dataset/runner, oracles không đưa vào system
  input; fail cases vẫn ở denominator; policy/integrity failure luôn chặn pass.
- [x] P2-05 subset: manifest data/config/source/model/reranker versions, actual run ID/time,
  nullable usage và repeatable report hash; case/run limits và safe failures có tests.
- [x] P2-07: report reader đối chiếu digest, unique ordered case sets, denominators,
  metrics/failure counts và nullable usage với rows; internal consistency không phải signature.
- [x] P6-01 subset: shared verification contracts và deterministic per-currency BNPL
  summary checker với independent oracle; schema/provenance/evidence/rows/amounts/
  flagged checks, current authority trước comparison/release, bounded timeout/cancel.
- [x] P6-01: thiếu dữ liệu giữ INCOMPLETE; không nhận judge vote hoặc tự khai verified;
  104 cases mới, không suy ra full task/semantic/artifact verification hoặc G5.
  Xem [scope và pending gates](verification.md).
- [x] P6-02 offline subset: [bounded fake repair](summary-repair.md), fixed current
  oracle qua mỗi lần verify, explicit repair/dispatch grants và retained gateway
  reservation budget; không gửi gold vào model, không publish failed/incomplete text.
- [x] P6-02: stop khi unavailable/untrusted evidence, repeated output, hết repair/
  budget/deadline; 83 failure/contract/integration cases. Full task-state, real repair,
  durable recovery và G5 chưa nghiệm thu; live/Compose evidence cũ giữ riêng.
- [x] P6-03 subset: versioned public synthetic summary-conformance dev dataset và
  bounded runner; oracle-free case input, declared family/content split guards,
  all planned cases/denominators, unknown usage và external report pin checks.
  Xem [scope/labels/pending gates](summary-evaluation.md); không đóng dataset 120 tasks.
- [x] P6-04 offline review: final decode/reader deadline-cancel guards, consistent
  repair history/receipt admission và malformed-output incurred usage; 34 cases mới,
  trong đó 21 fail đã tái hiện trên baseline. [Offline matrix](phase-six-acceptance.md)
  chỉ nghiệm thu named subsets; full Phase 6/S08/FR-08/G5 và gate thật vẫn pending.
- [ ] Dataset v0 120 cases và ground truth được version/checksum; dev/held-out tách theo family/snapshot.
- [x] P2-06 subset: deterministic exact-excerpt/schema/citation publication checks;
  không kiểm arbitrary claims, semantic truth/conflicts hoặc numerical derivations.
- [ ] Deterministic verifier kiểm số liệu, schema, evidence, citation và artifact trước publish.
- [ ] Failure không được đổi thành verified; repair có giới hạn, partial/failed có reason.
- [ ] LLM judge chỉ hỗ trợ; có human review cho grounding/caveat cần diễn giải.
- [ ] Có B0/B1/B2/B3, ablations và run manifest; giữ điều kiện so sánh công bằng.
- [ ] Metrics có numerator/denominator, failure breakdown, missing-usage và độ biến thiên.
- [ ] Chốt acceptance thresholds trước held-out run; không sửa ground truth để làm đẹp điểm.

Bằng chứng: `EVAL-*`, `BEN-*`, `E2E-04/10`; báo cáo run thực, không điền số giả.

## S09 — Custom Agent Harness và Worker

Nguồn: Module 09, FR-09, §0.9, UC-05, RQ3. Ưu tiên P0/P1.

- [x] P7-02 local metadata subset: pinned SQLite store trong apps, explicit
  provision/reopen, immutable limits và transactional CAS/capacity liên process.
  62 integration cases: corruption, lock/storage errors, exit trước/sau COMMIT,
  uncertain create/update, current grants/source, timeout/cancel sau commit.
  [Scope và giới hạn](task-store.md); chưa nghiệm thu PostgreSQL, worker ownership,
  execution checkpoint/resume hoặc real side-effect recovery.

- [x] P7-01 subset: typed pinned task lifecycle records/events, owner-scoped policy,
  bounded in-memory expected-revision CAS; success chỉ qua injected verifier,
  saved success được verify lại trước release. [Scope và giới hạn](task-lifecycle.md).
- [x] P7-01: transition/terminal, detached pins, concurrent update/cancel, revoke,
  timeout/cancel và uncertain metadata write tests; chưa có lease, checkpoint,
  durable recovery, retry/approval hoặc actual action execution từ lifecycle này.

- [x] P1-06: bounded in-process smoke loop dùng fake provider/tool, synthetic policy/verifier.
- [x] P1-06: chỉ candidate qua verifier mới SUCCEEDED; STOP/PARTIAL, forbidden RUN_CODE,
  malformed/repeated actions và terminal failures có tests trong subset state machine.
- [ ] State machine và terminal states rõ ràng; FINALIZE chỉ SUCCEEDED khi verifier pass.
- [ ] Planning/replanning/context management qua injected ports; LLM chỉ đề xuất action.
- [x] P1-06: reserve/settle theo từng dispatch, bounds steps/context/calls/tokens/USD/time,
  nullable usage và conservative charged capacity; chỉ áp dụng trusted fake ports.
- [ ] Reserve budget trước action, ghi usage sau action; có max steps/calls/tokens/USD/deadline.
- [ ] Checkpoint sau kết quả; retry transient có giới hạn; không retry FORBIDDEN/invalid input.
- [ ] Resume/recovery giữ snapshot/prompt/model đã pin và re-authorize theo quyền hiện tại.
- [ ] Lease/heartbeat/optimistic version ngăn hai worker cùng thực thi task.
- [ ] Crash giữa side effect và persist phải reconcile; không nhân đôi artifact khi replay.
- [ ] Cancel, approval wait/expiry, lifecycle hooks và sanitized event trace có test.
- [x] P1-06: cancel active call truyền CancelledError, recorder giữ CANCELLED và usage;
  trace in-memory không chứa prompt/arguments/code/observations/exception text thô.

Bằng chứng: `HAR-*`, `E2E-08/09/10/12`; failure injection và operation identity audit.

## S10 — API/UI, persistence và demo nghiệp vụ

Nguồn: FR-10, §0.5/0.7, UC-01–05; Phase 8, contract cần thống nhất sớm.

- [ ] API submit/status/events/cancel/approve/artifact download có validation và authorization.
- [ ] Submit có idempotency key theo principal/tenant/input digest; không tạo task trùng.
- [ ] State/events/checkpoints bền vững; Redis không phải nơi duy nhất giữ task state.
- [ ] Tenant scope, FK/unique constraints và migrations cho schema thực sự cần dùng;
  kiểm tra RLS nếu quyết định bổ sung lớp phòng thủ này.
- [ ] UI tối giản: nhập task, theo dõi trạng thái/trace, quản lý quyền, xem/tải kết quả.
- [ ] Demo Financial Risk Analysis: snapshot → policy đúng thời điểm → typed tools →
  sandbox → verify → PDF/bảng/biểu đồ có evidence và checksum.
- [ ] Báo cáo ghi data snapshot/model version, giới hạn dữ liệu và caveat; không diễn giải
  prediction score là calibrated probability khi chưa xác minh.
- [ ] Local deployment không mở Internet mặc định; hướng dẫn setup, demo, cleanup và giới hạn.

Bằng chứng: `API-*`, toàn bộ `E2E-*`; trace và artifacts thật từ synthetic dataset.

## Thứ tự thực hiện và điểm chặn

| Gate | Làm trước | Điều kiện chuyển tiếp |
| --- | --- | --- |
| G0 — Chốt baseline | Scope, threat model, contracts, fixture design, budget và thresholds | Đã review; BNPL schema/model/isolation còn chưa xác minh phải ghi open |
| G1 — Phase 1 | P1-02 contracts → fake/adapter 1 → adapter 2 → prompt registry → smoke harness → negative tests | Hai adapters qua cùng contract, bounded trace; secrets và dữ liệu nhạy cảm chưa được đưa vào fake loop |
| G2 — Phase 2/3 | RAG + MCP, policy checks tại từng ranh giới | Tenant/ACL/effective date và read-only tests đạt trước luồng dữ liệu |
| G3 — Phase 4 | Hardening sandbox, policy/approval/audit đầy đủ | Isolation và resource-limit tests trên runtime thật đạt |
| G4 — Phase 5 | Cache/router | Không cross-tenant hit, policy-safe fallback, benchmark cold/warm |
| G5 — Phase 6/7 | Eval framework, harness recovery/durability | Verifier, budget, crash/replay/cancel/approval tests đạt |
| G6 — Phase 8 | Demo/benchmark/local deployment/UI | 12 AT scenarios đạt, thresholds chốt và báo cáo kết quả thực |

P2-07 review, P3-01 fake gateway và P3-02 mock transport chỉ có evidence offline;
**G2 còn mở** vì real MCP/read-only integration
và các gate live/semantic/production chưa được nghiệm thu. Xem [acceptance matrix](phase-two-acceptance.md).

Không đưa action dùng tài nguyên thật vào smoke harness trước khi có quyền, budget
và timeout phù hợp. Phase là nhóm triển khai chính; test và security được bổ sung
cùng hành vi, không dồn đến cuối dự án.

## Checklist đóng MVP

- [ ] Chín module có interface, hành vi thật, unit/contract/integration tests; không còn chỉ marker.
- [ ] UC-01–05 và AT-01–12 qua test với trace/evidence; UI/API tối giản có nghiệm thu.
- [ ] Không có unauthorized success trong các attempted cases; denial không tạo side effect.
- [ ] Sandbox runtime thật đạt resource/isolation tests; ghi giới hạn threat model.
- [ ] Worker restart, duplicate delivery, cancel và hết budget kết thúc đúng, không trùng artifact.
- [ ] Kết quả đạt numerical/citation/schema checks; thiếu evidence không trả verified success.
- [ ] Benchmark reproducible; mục tiêu chất lượng/chi phí/latency được báo theo số đo.
- [ ] Tài liệu, CI, demo và known limitations khớp trạng thái thực tế.

Baseline P1-01/P1-02 có 162 tests. P1-03 bổ sung provider contract/adapter tests
offline; xem [test plan](test-plan.md) để đối chiếu. Các tests này không chứng minh
live provider, authentication/authorization hoặc runtime đã hoạt động.
