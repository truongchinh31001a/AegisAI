# Kế hoạch chuyển fake/mock sang runtime thật

## Cơ sở và mục tiêu

Baseline mã nguồn: `e6a030a`. Đây là kế hoạch đề xuất, chưa phải bằng chứng đã triển
khai hoặc nghiệm thu live. Báo cáo rà soát trước kế hoạch đã chạy 12 smoke offline;
các kết quả đó không thay thế nghiệm thu dưới đây.

Mục tiêu đầu tiên là một luồng read-only có giá trị: người dùng đã xác thực gửi câu
hỏi, worker dùng model local và nguồn có thẩm quyền, kiểm chứng số liệu/citation,
rồi trả kết quả có provenance. Sau đó mới mở chạy code và tối ưu chi phí.

Giữ fake/mock cho unit tests và failure injection. Thay chúng trong composition
chạy thật bằng adapter riêng; không đổi tên fake thành production hoặc bật cờ bỏ
qua quyền. `aegis` tiếp tục độc lập FastAPI, `apps` và infrastructure. Client SDK,
database, identity, launcher và wiring thuộc `apps`/adapter; các hành vi và hợp đồng
chung nằm trong core/domain phù hợp.

"Chạy thật" có hai mức cần ghi riêng trong evidence:

- Runtime/service thật với dữ liệu synthetic: chứng minh transport, persistence,
  resource enforcement và lifecycle; phù hợp bước đầu để kiểm soát phạm vi.
- Runtime thật với dữ liệu staging có quyền truy cập: thêm bằng chứng mapping,
  authority, business semantics và chất lượng. Không mặc nhiên cho phép dữ liệu
  production hoặc quyết định tín dụng thật.

Không có bước triển khai, gọi dịch vụ, cài model hoặc cấp credential được thực hiện
chỉ bởi việc thêm kế hoạch này. Endpoint, dữ liệu, model và ngân sách cần được xác
định trong cấu hình môi trường trước khi thực hiện bước phụ thuộc.

## Thứ tự và phụ thuộc

| Bước | Ưu tiên | Kết quả bàn giao | Phụ thuộc |
| --- | --- | --- | --- |
| R0 | P0 | Manifest môi trường, bộ case, quy tắc evidence và giới hạn thử nghiệm | Baseline hiện tại |
| R1 | P0 | Ollama generation và embeddings live trên dữ liệu synthetic | R0 |
| R2 | P0 | Identity thật, policy hiện hành, storage/task/audit nền tảng | R0; làm trước mọi dữ liệu bảo vệ |
| R3 | P0 | MCP server thật, BNPL staging read-only, oracle độc lập và refs bền vững | R2; endpoint/schema có thẩm quyền |
| R4 | P0 | RAG lưu bền vững, embedding thật, citation và context có quyền | R1, R2; R3 khi tài liệu lấy qua MCP |
| R5 | P0 | API/worker read-only, ngân sách task và recovery thật | R1–R4 |
| R6 | P0 trước RUN_CODE | Launcher/runner thật và 18 kiểm thử isolation đạt | R2, R5; Linux VM đáp ứng profile |
| R7 | P1 | Luồng đầy đủ có approval, artifact và verifier trước publication | R3–R6 |
| R8 | P1 | Cache Redis và routed dispatch/fallback thật có benchmark | R5–R7 và baseline không tối ưu |
| R9 | P1, chặn đóng MVP | Held-out evaluation, deployment và 12 AT scenarios | R0–R8 |

R1 và chuẩn bị R2 có thể làm độc lập. Chuẩn bị nhãn/oracle/dataset của R9 bắt đầu
từ R0; việc chạy held-out cuối cùng đợi cấu hình được đóng băng. Chuẩn bị VM cho
R6 có thể sớm hơn, nhưng không bật RUN_CODE trước khi đạt gate R6.

Không đồng nhất các bước R với phase cũ. R1 chỉ chấp nhận provider được thử;
đóng toàn bộ G1 vẫn cần bằng chứng các adapter theo scope gốc. G2 cần R3/R4 và
chất lượng tương ứng; G3 cần R6; G4 cần R8; G5 cần verification/recovery ở R5/R7/R9;
G6 cần R9. Một luồng read-only đạt chưa đóng toàn bộ MVP.

## R0 — Chốt phạm vi và evidence trước live run

Làm: lập manifest commit/config, máy/OS, endpoint, model/revision/dimensions,
identity, snapshot/schema, deadline và caps calls/tokens/concurrency. Với dịch vụ
có phí, bổ sung tài khoản, pricing reference và spending controls thực tế. Ghi rõ
nguồn nào là synthetic, nguồn nào là staging được phép đọc.

Nghiệm thu:

- Có lệnh tái lập từng live case, môi trường tách biệt và nơi lưu evidence đã lọc
  credential/PII; không đưa raw prompt/dữ liệu nhạy cảm vào telemetry mặc định.
- Mỗi case có trạng thái PASS/FAIL/NOT_RUN/BLOCKED và lý do; skip hoặc thiếu service
  không được tính PASS. Live suite là job riêng, không âm thầm thay bằng mock.
- Chốt cách tính metric, tập dữ liệu và ngưỡng trước run chính thức; bắt đầu chuẩn
  bị 120 cases, split 80 dev/40 held-out theo family/snapshot như kế hoạch hiện có.
- Có đường dừng task/service và rollback cấu hình; không rollback bằng cách bỏ
  policy hoặc công bố kết quả fake như live.

## R1 — Model local chạy thật trước

Làm: dùng adapter Ollama generation/embedding hiện có, model đã cài và được pin;
thêm live suite opt-in với input synthetic. Chạy trực tiếp single-attempt trước;
kiểm thử retry riêng, không đưa composed retry provider vào fake harness hiện tại.

Nghiệm thu:

- Ghi nhận request thực đến Ollama, model/revision thực, text và action theo schema,
  cùng embedding đúng dimensions, hữu hạn, khác zero và giữ đúng thứ tự input.
- Model sai/thiếu, server dừng, timeout, hủy và output sai schema đều thành lỗi có
  kiểu; không đổi thành fake success hoặc tự kéo model/cloud fallback.
- Mỗi run giữ đúng call/output/deadline caps; usage lấy từ provider. Trường không
  đo được giữ null. Không gọi USD 0 là chi phí vận hành local đã đo.
- Có bằng chứng hủy phía client và trạng thái công việc phía server nếu quan sát
  được; không mặc định client cancellation đồng nghĩa inference đã dừng.
- Live suite chạy lại được từ manifest, không có MockTransport trên đường live.

Đây là nghiệm thu kết nối/chức năng, chưa chứng minh chất lượng RAG hay tác vụ.
OpenAI hoặc provider thứ hai chỉ bổ sung khi scope cần, có quyền dữ liệu và spending
controls. Không cần mở cloud để đạt mốc local đầu tiên.

## R2 — Identity và persistence nền tảng

Làm: adapter xác thực từ identity authority thực; server tự dựng Principal từ
identity/membership đã kiểm tra. Thêm PostgreSQL migrations cho task/event/audit,
prompt pin và resource metadata thực sự cần dùng. Chọn policy revision/revocation
có authority rõ; không tin tenant/role do request body hoặc model cung cấp.

Nghiệm thu:

- Thiếu/sai/hết hạn credential, sai issuer/audience, sai tenant, role hoặc scope
  đều bị chặn. Viewer/Analyst/Admin đúng ma trận; Admin không có bypass tenant.
- Đổi quyền hoặc thu hồi phiên chặn lần sử dụng tiếp theo của tool, context, ref,
  cache, resume và artifact; policy/identity service lỗi thì không trả dữ liệu cũ.
- Tập negative xác định có 0 unauthorized success; đường bị chặn trước dispatch
  có 0 provider/tool call. Với revoke giữa chừng, không trả kết quả, nhưng vẫn ghi
  nhận công việc và usage đã phát sinh.
- Migration chạy trên database sạch và nâng cấp baseline; restart giữ được task,
  event, audit và prompt pin. Kiểm tenant constraints bằng ít nhất hai tenant.
- Secrets không xuất hiện trong log, trace, lỗi, prompt hoặc dữ liệu đưa sandbox.

Identity và database cho sandbox workload là các adapter có phạm vi riêng. SQLite
reference hiện tại không được coi là production workload authentication hoặc
shared task database chỉ vì đã có persistence.

## R3 — MCP và BNPL read-only chạy thật

Làm hai increment riêng: trước tiên server/transport thật dùng dataset synthetic;
sau đó map schema staging BNPL đã được review. Giữ ba business tools hiện tại,
không mở arbitrary SQL. Xác minh interoperability/profile của adapter với server
được chọn thay vì giả định protocol pin hiện có đã tương thích.

Làm rõ event time/timezone/coverage, currency và amount unit, null, label/horizon,
model version và snapshot semantics. Oracle lấy từ đối chiếu độc lập được review,
không gọi lại cùng hàm summary để tạo expected result. Refs và audit có retention,
expiry và metadata bền vững; không nhận arbitrary URL/path từ model.

Nghiệm thu:

- Discovery/invoke/JSON-SSE, descriptor/schema pins và timeout/disconnect/cancel
  đi qua server thật; drift hoặc tool không được duyệt bị chặn trước invoke.
- Database credential thực chỉ đọc view được cấp. INSERT/UPDATE/DELETE/DDL và
  truy cập view/tenant trái quyền đều bị từ chối trên database kiểm thử tách biệt;
  kiểm database effect, không chỉ kiểm response của gateway.
- Summary đếm dòng, amount và flagged theo từng currency khớp chính xác oracle
  độc lập trên mọi case đầy đủ, hợp lệ. Các biên ngày và null có expected riêng;
  thiếu dữ liệu giữ unavailable/INCOMPLETE, không bịa 0 hoặc suy label từ score.
- Hai tenant và revoke trước/trong invoke có bằng chứng không release trái quyền;
  server tự enforce tenant/resource authority, không chỉ gateway.
- Ref lớn resolve sau restart vẫn đúng bytes/checksum và quyền hiện hành; hết hạn,
  thu hồi, sai tenant hoặc body hỏng không trả dữ liệu. Thử cả publish lỗi/cancel
  và cleanup orphan; retention không được làm mất audit obligation.

Thiếu quyền endpoint, schema đã review hoặc SELECT-only credential thì increment
staging là BLOCKED. Server thật trên dữ liệu synthetic chỉ đạt increment đầu.

## R4 — RAG bền vững và embedding thật

Làm: adapter document/ACL/version storage bằng PostgreSQL; dùng pgvector nếu đã
chọn trong thiết kế để lưu/query vectors. Tiếp tục lexical baseline, embedding
Ollama thật, hybrid/context và citation contracts. Re-embedding tạo model space
mới khi revision/dimensions đổi; không trộn vector cũ.

Nghiệm thu:

- Ingest lại cùng phiên bản không nhân đôi; restart không mất tài liệu/grant/vector;
  migration và publication lỗi không để nửa phiên bản được dùng.
- Tenant/ACL/effective-date lọc trước scoring và trước gửi body đi embedding/model;
  canary bị cấm không xuất hiện ở provider input, kết quả, context hay citation.
- Citation trỏ đúng nguồn/phiên bản/span; revoke hoặc snapshot/model drift khiến
  context cũ không publish được. Không có nguồn thì abstain, không tạo answer giả.
- Chạy retrieval trên query dev có nhãn được review và embedding thật, báo Recall@5
  riêng answerable/empty/denied. Không lấy điểm của 16 fixture scripted làm điểm live.
- Đo lexical và hybrid trước. Chỉ thêm learned reranker khi dev evidence chứng minh
  cải thiện với cùng dữ liệu/quyền và không làm sai citation; baseline lexical vẫn hợp lệ.

## R5 — Worker/API read-only và ngân sách task thật

Làm: task submit/status/events/cancel, worker, durable state/checkpoints/leases và
reservation ledger PostgreSQL. Nối provider + MCP + RAG + verifier qua port thật;
bản đầu chỉ tool read-only, RUN_CODE và artifact side effects chưa mở.

Không chỉ bỏ ràng buộc provider=fake của BoundedFakeDispatcher. Thiết kế binding
và upper bounds cho provider thật, tokenizer/context/output, rates/version và
per-attempt accounting; tách retry để mỗi network attempt được reserve riêng.

Nghiệm thu:

- Từ API có identity thật tạo task bền vững, gọi model/tool thật, chỉ SUCCEEDED khi
  verifier đạt. FINALIZE hoặc model tự ghi verified không thể bỏ qua verifier.
- Submit cùng idempotency key/principal/tenant/input không tạo task mới; key dùng
  với input khác bị từ chối. Hai worker/duplicate delivery không đồng thời sở hữu
  quyền dispatch; stale lease/fence không được publish.
- Reserve atomic trước mỗi attempt; đồng thời nhiều task/call không tiêu lại cùng
  ngân sách. Refund chỉ cho phần chưa dùng đã biết; missing usage giữ khoản hold
  bảo thủ và null measurement, không tự về 0 sau restart.
- Không hứa hard USD cap nếu chưa có upper bound đáng tin cho route. Route trả phí
  thiếu bound bị chặn; local không có billed USD được ghi rõ giới hạn số đo.
- Kill worker trước/sau dispatch, sau tool result, trước/sau checkpoint và publication;
  restart giữ pin và charge, re-authorize, không tự replay ambiguous side effect
  hoặc coi ambiguous inference chưa tính tiền. Outcome không xác định giữ UNKNOWN/
  cần reconcile; không đánh dấu thành công hay trả lại reservation tùy tiện.
- Cancel/hết budget/deadline dừng dispatch kế tiếp, giữ accounting cho công việc đã
  phát sinh và không công bố kết quả muộn. Giới hạn steps/calls/tokens/time có test.
- Có E2E read-only thật với evidence nguồn, numerical oracle và exact citations;
  trace tách proposal, dispatch, usage, verify và publication.

Đây là mốc demo nội bộ có ích đầu tiên. Không đóng gate sandbox, artifact hay G6.

## R6 — Sandbox thật, tách khỏi host phát triển

Làm: dedicated disposable Linux VM theo isolation profile hiện có, runner image
được build/pin, restricted launcher/bridge có workload identity thật. Chỉ launcher
có daemon access. Nối supervisor, backend observation/fencing và ownership journal
với tài nguyên thật; không coi mock receipt hoặc UUID là chứng cứ container tồn tại.

Nghiệm thu:

- Preflight ghi engine/kernel/image/filter/cgroup settings thực tế. Thiếu controller
  hoặc không đáp ứng profile thì NOT_RUN/FAIL; không hạ xuống privileged hoặc chạy
  code trên Windows host để thay thế.
- Chuyển toàn bộ 18 case trong isolation inventory thành executable tests trên VM:
  calculation; loop/children; CPU/RAM/PID/output/artifact; network/host secret/socket/
  rootfs; traversal; revoked refs; exception; cancel; cleanup failure và task timeout.
- Cả 18 case PASS với quan sát từ ngoài container, cgroup/inspect và canary evidence;
  stdout của runner tự khai isolation=true không đủ. Không có host/secret/network
  access ngoài profile, không có tài nguyên con còn sống sau cleanup xác nhận.
- Đạt deadline/grace/cleanup của profile đã pin, không reset timeout mỗi phase.
  Nếu cleanup chưa xác nhận thì quarantine tài nguyên/slot và chặn reuse/publication.
- Thử thật kill worker/launcher, mất kết nối create/start/remove và stale owner;
  phục hồi dựa observation authority thật. CREATE/START mơ hồ không replay mù;
  metadata SQLite cũ không tự chứng minh resource absence.
- Chỉ input ref đã re-authorize vào runner; credential/daemon socket/host share
  không vào container. Artifact path/size/type/checksum được kiểm trước release.

Giữ inventory baseline lịch sử; evidence live là manifest riêng trỏ profile/case
version. Không đổi hàng loạt NOT_RUN thành PASS từ một smoke success.

## R7 — Approval, artifact và workflow đầy đủ

Làm: nối RUN_CODE đã đạt R6 với report/table/chart/PDF nếu nằm trong MVP; approval
và publication service, storage riêng có scope/retention. Mở rộng verifier ngoài
summary số liệu: citation, artifact, completeness và caveat; semantic claims cần
rubric/human review độc lập, không để LLM judge ghi đè numerical/policy failure.

Nghiệm thu:

- Luồng task → snapshot/policy → tools → sandbox → verify → artifact download chạy
  thật. Nội dung báo cáo có snapshot/model version/evidence và giới hạn dữ liệu.
- Approval bind task/action digest/principal/expiry/nonce, single-use; đổi action,
  quyền hoặc hết hạn đều từ chối. Model/tool output không tự cấp approval.
- Artifact chỉ publish sau verify và quyền hiện hành; người sai tenant, ref bị thu
  hồi, checksum/citation sai hoặc dữ liệu incomplete không nhận verified success.
- Restart/duplicate delivery/repeated approval không nhân đôi artifact hoặc replay
  side effect; ambiguous publication có operation ID và reconciliation.
- Human-reviewed semantic cases giữ reason/partial/abstain; không diễn giải score
  BNPL thành calibrated probability khi nguồn chưa xác nhận ý nghĩa đó.

## R8 — Cache/router và fallback production

Làm sau baseline R5/R7: Redis exact cache, policy authority nối source ACL thật;
router dùng model profile/rates/quality/latency được đo hoặc xác minh và version.
Nối dispatch thật vào durable budget, bật từng route. Giữ semantic cache tắt cho
đến khi có bộ hard negatives và nghiệm thu riêng.

Nghiệm thu:

- Cold/warm cache dùng live producer; warm hit không gọi model lại, nhưng vẫn check
  quyền nguồn. Khác tenant/permission/snapshot/date/prompt/model/schema không hit sai.
- TTL/version/invalidation đúng qua hai process; Redis down, entry hỏng hoặc policy
  unavailable không trả stale data trái quyền. Recompute nếu được policy cho phép
  phải reserve ngân sách mới; không lặp side effects.
- Fallback chỉ transient error được duyệt, target khác đã được phép, còn đủ bound
  và deadline. FORBIDDEN/invalid output/budget breach/cancel không gây fallback.
- Restricted data chỉ đi endpoint local đã xác minh. Không coi residency hay
  quality_score tự khai trong catalog là bằng chứng.
- Benchmark paired cùng task/snapshot/config cho cache off/cold/warm và router
  off/on; báo calls/tokens/nullable USD/latency/quality/failure denominators và biến
  thiên. Không tuyên bố tiết kiệm từ configured fake prices hoặc riêng warm hits.
- Mọi case critical numerical/authorization/citation giữ nguyên tiêu chí bắt buộc;
  ngưỡng cải thiện và regression margin phải được chốt trước benchmark. Không đạt
  thì giữ tối ưu tắt; chưa đóng G4 nếu chưa đủ bằng chứng tối ưu theo scope.

## R9 — Nghiệm thu và deployment

Làm: freeze code/config/models/dataset/thresholds; chạy 40 held-out cases sau dev
review, B0–B3/ablations có kiểm soát, 12 AT scenarios và môi trường deployment thật.
Không tắt guardrails khi benchmark. Nếu sửa sau failure phải version lại và ghi
đã dùng held-out; không tiếp tục gọi bộ đã tune là unseen.

Nghiệm thu:

- 120 cases có nguồn/oracle, version và split không leakage. Failed/timeout/denied/
  missing-usage giữ trong báo cáo với denominator đúng; không bỏ ca xấu để tăng điểm.
- 12 AT scenarios PASS với trace/evidence thực; 18 sandbox cases của R6 vẫn PASS
  trên môi trường phát hành. Lint/type/tests offline và live acceptance jobs đều đạt.
- Test backup/restore, worker restart, credential rotation, revoke, resource cleanup,
  rollback và readiness bằng service thật. API readiness báo dependency thiết yếu;
  liveness `/health` không thay readiness.
- Có runbook setup/demo/cleanup và giới hạn threat model; không expose Internet mặc
  định. Không đưa dữ liệu thật vào cloud hoặc sandbox ngoài policy đã cấp.
- Các quality/performance thresholds đã chốt đạt trên measured runs; báo cả giới
  hạn và metric không đo được. Chỉ đóng từng G khi đủ evidence tương ứng.

## Ngưỡng và quy tắc chốt gate

Các bất biến quyền và tính đúng dưới đây là tiêu chí bắt buộc. Các tỷ lệ chất lượng
là đề xuất lập kế hoạch, chưa phải ngưỡng đã được chủ dự án chốt hoặc kết quả đo.

| Nhóm | Tiêu chí |
| --- | --- |
| Quyền/isolation | 0 unauthorized success trên toàn bộ attempted negative cases; 18/18 sandbox cases PASS trước RUN_CODE |
| Số liệu | 100% case complete hợp lệ khớp independent oracle; 0 wrong/incomplete candidate được publish verified trong bộ negative |
| Citation | 100% citation/span được publish resolve đúng và còn quyền; thiếu chứng cứ phải partial/abstain/fail theo hợp đồng |
| Độ bền | Tất cả fault windows đã liệt kê đạt; không lost task/charge hoặc duplicate artifact trong attempted cases; UNKNOWN không biến thành success |
| Retrieval quality đề xuất | Macro Recall@5 >= 0.90 trên answerable held-out, báo riêng empty/denied và số mẫu |
| Task quality đề xuất | >= 90% trên tập task hợp lệ, answerable held-out; báo riêng overall success và kết quả expected abstain/denial, không loại runtime failures |
| Độ biến thiên đề xuất | Chạy 3 lượt cùng cấu hình, báo từng lượt và tổng hợp; ngưỡng áp dụng từng lượt, không chỉ chọn lượt tốt nhất |
| Latency/cost | Chốt SLO p95 theo loại task/phần cứng và spending caps ở R0 trước đo; chưa có số được chốt thì gate liên quan còn OPEN. Null USD không phải 0 hoặc bằng chứng savings |

Tập test hữu hạn không chứng minh tuyệt đối hệ thống an toàn hoặc exactly-once.
Pass chỉ áp dụng environment/threat model và failure windows đã ghi trong evidence.

## Bằng chứng và kiểm tra cho từng increment

Mỗi increment bàn giao: code/config/migration cần thiết, tests positive/negative,
live command và raw evidence đã lọc nhạy cảm, manifest môi trường, bảng gate còn mở,
runbook rollback và tài liệu cập nhật. Live evidence phải thể hiện nguồn quan sát
thực, không chỉ DTO có tag live. Không ghi PASS nếu endpoint/hạ tầng chưa có.

Sau mỗi implementation increment chạy các lệnh repo yêu cầu:

```powershell
uv run ruff check .
uv run ruff format --check .
uv run mypy aegis apps
uv run pytest -q
```

Thêm live integration job opt-in phù hợp thay đổi; bốn lệnh trên riêng chúng chưa
đóng live gates. Không tự commit/push hoặc coi kế hoạch là cấp quyền triển khai.

## Ba công việc đầu tiên

1. R0: tạo inventory và acceptance manifest; chỉ rõ model local, embedding model,
   source staging/identity authority, Linux VM availability và người chịu trách
   nhiệm oracle. Thiếu thông tin ở nhánh nào ghi BLOCKED nhánh đó.
2. R1: thêm live Ollama generation/embedding suite trên synthetic input, ghi model
   revision/dimensions và failure evidence; chưa thay fake harness.
3. R2: chốt identity/resource authority, thêm authenticated API boundary và
   PostgreSQL task/event/audit migrations cùng tenant/revoke/restart tests.

Chưa ưu tiên semantic cache, learned reranker hoặc thêm lớp fake sandbox recovery;
chỉ thêm những lớp đó khi có lỗi cụ thể hoặc evidence live cho thấy cần thiết.

## Tài liệu đối chiếu

Tiến độ R0/R1: xem [bằng chứng live và các gate còn mở](r01-live-acceptance.md).
Bộ case được chạy đạt 9 PASS, còn 3 NOT_RUN; chưa đóng toàn bộ R0/R1.

- [Scope và gates hiện tại](scope-checklist.md)
- [Provider bounds và retry](providers.md)
- [MCP live gates](phase-three-acceptance.md)
- [Sandbox launcher/isolation profile](sandbox-launcher.md)
- [18 isolation scenarios](../infra/sandbox/isolation-environment.v1.json)
- [Phase 5 acceptance](phase-five-acceptance.md)
- [Verifier và giới hạn hiện tại](verification.md)
- [Harness fake và accounting boundary](harness.md)
