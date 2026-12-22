# So sánh vLLM và Ollama trên bộ nghiệp vụ tiếng Việt giả lập

Cập nhật mới nhất: [lượt 03 đã hoàn tất](local-model-business-comparison-results-03.md),
260 generation thật, embedding resident và pilot phục hồi. Các lượt 01/02 dưới
đây giữ nguyên làm lịch sử; không còn mô tả trạng thái service hiện tại.

## Phạm vi và cách tái lập

Runner [business_qa_compare.py](../apps/business_qa_compare.py) dùng nguyên
[catalog 38 câu](../evals/datasets/synthetic_business_qa_v1.json), không sửa câu hỏi,
gold hoặc rubric: POL /3, RAG /16, BNPL /19. Đây là **public synthetic dev**;
không phải dữ liệu production, bộ 120 task hoặc 40 câu held-out độc lập.

```powershell
uv run python -m apps.business_qa_compare --state-dir //wsl.localhost/Ubuntu-24.04/home/truongchinh/.local/share/aegis-vllm-pilot --output evals/runs/business-qa-new-run
```

Output phải là thư mục mới. Runner gọi HTTP loopback thật, không MockTransport,
retry, tự kéo model, cloud hoặc tự thay đổi backend mặc định. Hai chat models chạy
lần lượt; Ollama embedding giữ nguyên Qwen3 0.6B, digest pin cũ, 1024 chiều.
Sau cùng unload riêng Ollama chat và phục hồi pilot vLLM. Không restart daemon
Ollama hoặc đổi User environment. Chưa đăng ký autostart.
Lệnh này dành cho source checkout có các fixture/docs tương ứng và WSL pilot đã
cài sẵn; chưa cung cấp dataset này như packaged production evaluation service.

Embedding được pin bằng native `keep_alive=-1` **sau** các lệnh chuẩn bị retrieval,
vì mỗi embed call có thể reset keep-alive. Runner kiểm `/api/ps` tại trước/sau từng
lượt: embedding phải giữ nguyên digest và fully GPU resident; Ollama chat chỉ
resident khi đo Ollama. Đây là pin lifetime trong request của harness, không đổi
model/index hoặc User environment. Sampler và residency checks là hai bằng chứng
khác nhau, không thay thế nhau.

vLLM dùng checkpoint AWQ/compressed-tensors đã pin trong WSL; Ollama dùng
Q4_K_M GGUF. Đây là so sánh **hai stack đang triển khai**, bao gồm lượng tử hóa,
template, kernel, OS và scheduler; không phải phép đo chỉ thay riêng engine.
Manifest ghi digest, service profile và source hashes. API key chỉ đọc từ WSL
vào process memory, không vào report/command line.

## Đầu vào và ranh giới quyền

[Input builder](../apps/business_qa_inputs.py) chỉ chiếu câu hỏi, scope và source
được phép dùng vào prompt. `expected_answer`, rubric, oracle số liệu, regression
test evidence và giải thích nguồn bị ẩn không được chuyển cho model. Context được
chuẩn bị một lần và prompt SHA-256 được đối chiếu giữa các backend/lượt chạy.

- POL: đọc trực tiếp hai Markdown fixture, không tự suy ra ACL hoặc ngày hiệu lực.
- RAG: ingest corpus/snapshot bằng `DocumentIngestor`, áp ACL overlay đúng scope,
  dùng `HybridRetriever` với **embedding Ollama thật**, resolve citation lại trước
  materialization. Generation dùng query tiếng Anh gốc để giữ nghĩa dataset.
  Retrieval thêm bằng câu hỏi tiếng Việt là **variant diagnostic riêng**, không
  sửa query/gold gốc. Sources không được chọn bằng gold. Citation aliases `S1...`
  ánh xạ về full canonical chunk references trong artifact đầu vào.
- RAG-10: thiếu scope bị chặn trước generation; không tính kết quả từ chối này
  thành câu được LLM trả lời đúng hoặc một request có độ trễ bằng 0.
- BNPL: chạy scenarios qua read-only synthetic MCP gateway hiện có, gồm schema
  rejection, quota, Viewer và revoke. `fixture_read` là kiểm tra fixture synthetic
  có tenant/snapshot grant được xác nhận trước; không giả làm MCP tool hay dùng
  fixture để vượt ACL. Source inspection chỉ chiếu các transaction được yêu cầu.
  BNPL-19 nhận đoạn hợp đồng công khai từ `docs/verification.md`, không nhận gold.
  Hash provenance đầy đủ giữ trong evidence; prompt bỏ hai checksum dài để vừa
  context nhưng giữ nguyên status, số liệu, tenant, snapshot và model versions.

Các principal, grants và BNPL đều là composition synthetic hiện có; chưa phải
production identity hoặc live BNPL/DB. Model không quyết định quyền hay chạy tool.
Đây là đánh giá câu trả lời sau retrieval/tool, chưa phải agent tự lập tool calls.

## Quy trình đo đã cố định trước inference

- Ba lượt toàn bộ 38 câu cho mỗi backend, shuffle cùng seed theo lượt. Mỗi lượt
  có 37 generation và một deny control; failures giữ trong mẫu số.
- Ba lượt tải đồng thời 2, mỗi lượt 6 câu: POL-01, RAG-02, RAG-04, BNPL-02,
  BNPL-09, BNPL-12. Ollama giữ scheduler profile hiện hành; không giả định đã bật
  parallel=2 chỉ vì client gửi hai request.
- Cùng system/user messages, temperature 0, seed 42, top_p 1, repetition penalty
  1; context 2048, output tối đa 512 token, request deadline 90 s. Tokenize trước
  bằng Qwen/vLLM; không âm thầm truncate để vượt profile.
- Whole run deadline 1800 s, tối đa 261 generation requests; chạy thật bình thường
  có 260 request gồm hai cold first generations. Một model request chỉ một attempt.
- TTFT đo từ client trước HTTP dispatch tới content đầu tiên. Latency đo tới hết
  response; p95 nearest-rank, số mẫu luôn được báo. Throughput là tổng output tokens
  của request thành công / toàn wall time của lượt, gồm thời gian failure/chờ.
- Native caches bật, lặp warm. Không flush prefix/OS cache. Không diễn giải warm
  repeats thành latency cho mọi prompt chưa gặp; concurrency subset nhỏ có cache
  reuse. Ollama stream final cung cấp usage, vLLM dùng include_usage.
- Process-cold vLLM gồm start service/readiness rồi generation đầu. Ollama daemon
  đã chạy, chỉ chat weights bị unload/reload; hai cold lifecycle khác nhau nên báo
  tách health/start và first generation, không gọi là phép so sánh boot tương đương.
- Sampler VRAM 0.5 s, gồm desktop/ứng dụng khác; không bảo đảm thấy peak giữa samples.
  Chỉ runtime kết thúc đúng `stop`, có content và usage hợp lệ mới transport PASS.
  JSON/citation checks riêng, transport PASS không có nghĩa đáp án đúng.

Chưa có SLO tuyệt đối hoặc ngưỡng promotion được chủ dự án chốt trước benchmark.
USD/điện năng không đo được giữ null. Không thay threshold/gold theo kết quả đo.

Định nghĩa client TTFT và lưu ý prefix-cache reuse tham chiếu
[vLLM benchmark CLI](https://docs.vllm.ai/en/stable/benchmarking/cli/).
Native lifetime control theo [Ollama embed API](https://docs.ollama.com/api/embed).
Các số liệu kết quả phải lấy từ artifact thực chạy trên máy này, không từ ví dụ
benchmark của tài liệu nhà cung cấp.

## Chấm chất lượng

Dataset gốc yêu cầu manual review cả 38 câu. Runner chỉ kiểm JSON, source aliases,
finish/usage, retrieval recall và gateway outcomes; không tự chấm ngữ nghĩa tiếng
Việt bằng keyword/LLM judge rồi gọi là full automatic score. Output và phiếu rà
soát theo rubric phải được lưu riêng; assistant review phải ghi rõ reviewer,
không giả là independent human review hay production verification.

Source aliases hợp lệ chỉ chứng minh reference resolve được, không chứng minh
nguồn hỗ trợ mọi claim. Tính đúng nội dung, đủ ý, chất lượng diễn đạt và lỗi
nghiêm trọng cần đối chiếu từng actual answer với rubric. Các kiểm tra summary
source của gateway không phải xác minh độc lập văn xuôi do model tạo ra.

## Các cổng còn mở

R1 kỹ thuật và kết quả pilot trước đó được giữ tại
[pilot vLLM](vllm-wsl-pilot.md). Chạy được bộ này không đóng toàn bộ R0/R1 hoặc
R4/R9: vẫn cần dữ liệu held-out theo family/snapshot, quality thresholds đã duyệt,
SLO theo loại tác vụ và sustained load/long-context, cũng như production readiness,
identity/persistence theo scope tương ứng. Ngắt tùy ý giữa GPU kernel vẫn
UNSUPPORTED và khác request cancellation/native graceful drain đã thử đạt.

Không promote backend bằng việc đổi điểm, bỏ failure hoặc tự sửa default config.

## Lượt chẩn đoán không dùng để kết luận hiệu năng

`evals/runs/business-qa-v1-compare-01/` giữ nguyên report, request ledger và log.
Lượt này phát hiện embedding hết keep-alive mặc định giữa các lượt. `/api/ps` tại
host local 2026-12-21 14:47:22 chỉ còn chat; sau đó có pin embedding thủ công.
`measurement-validity.json` ghi rõ **không hợp lệ để so sánh hiệu năng** do trạng
thái residency thay đổi. Không trộn các timing/VRAM của lượt này vào bảng kết quả
chính thức. Callback ConnectionResetError từ Windows Proactor lúc đóng connection
trong log được giữ lại, không xóa để làm sạch evidence.

Runner sửa lifetime và có regression test cho embedding bị mất, rồi thử chạy lại
vào `evals/runs/business-qa-v1-compare-02/`. Lượt này bị chặn ở startup vLLM, chưa
có generation hoặc timing so sánh hợp lệ. Source hashes và dữ liệu được freeze
trước inference; dataset/gold/prompt không sửa theo các lỗi thấy ở lượt đầu.
Dataset canonical SHA-256:
`c2a3a7d76cf16d9f58cb9a0cccd19083bc5786f2f51ae5c09180f084b9622ad5`.

## Kết quả tạm theo yêu cầu dừng đo khi game còn chạy

Lượt 01 thực hiện đủ 3 vòng mỗi backend: **111 generation chất lượng/backend**,
18 generation concurrency/backend, một cold generation/backend, tổng 260. Có
thêm 6 RAG deny controls không gọi model. Cả 222 generation chất lượng kết thúc
`stop`, có usage, JSON hợp lệ và source aliases thuộc nguồn được cấp. Điều đó
không chứng minh đúng nội dung/citation support. Performance và VRAM của lượt 01
**không đủ điều kiện** dùng cho quyết định backend; raw values vẫn giữ trong file.

Phiếu [assistant rubric review](../evals/runs/business-qa-v1-compare-01/assistant-rubric-review.json)
được viết sau khi đọc từng output variant và đối chiếu rubric, có output hashes.
Đây là **assistant review tạm, không phải independent human grading**; không phải
điểm held-out hoặc chức năng automatic full-question grader. Các lượt lặp cùng
38 câu không phải 114 mẫu độc lập.

| Chẩn đoán | vLLM AWQ | Ollama Q4_K_M |
| --- | --- | --- |
| Điểm rà soát đáp án, từng lượt 1/2/3 | 23/38, 23/38, 23/38 | 21/38, 21/38, 21/38 |
| Trong đó một điểm deny do ứng dụng, không do model | 1 | 1 |
| Giao điểm đáp án và retrieval strict, từng lượt | 17/38 | 15/38 |
| Điểm giao theo nhóm POL/RAG/BNPL | 2/3, 10/16, 5/19 | 3/3, 7/16, 5/19 |
| Kết luận nghiệm thu | Không đạt; còn lỗi nghiêm trọng | Không đạt; còn lỗi nghiêm trọng |

Điểm đáp án chỉ xét diễn giải theo rubric; điểm giao còn yêu cầu retrieval strict
đúng gold. Không đổi definition để che sáu expected-empty retrieval failures.
Số chênh 2 điểm trên public dev fixture và lượng tử hóa khác nhau không chứng minh
vLLM có chất lượng tốt hơn nói chung. Một số tiêu chí cần metadata đầy đủ hơn ở
prompt (ví dụ legend T0, thông tin instrumentation hoặc quy tắc schema); phần thiếu
có thể thuộc context/harness, không chỉ model. Mọi claim quá chứng cứ vẫn bị giữ
là lỗi, không bù bằng điểm fluency hoặc wire schema.

Các lỗi thực đọc được:

- **Cả hai**, BNPL-02: gọi 60000 minor là 60.000 USD, đúng phải 600 USD; flagged
  40000 minor bị gọi là 40.000 USD thay vì 400 USD. BNPL-03/07 cũng có sai scale.
- **Cả hai**, BNPL-09: cộng flagged EUR và USD thành 7500. Prompt đã nêu scale 2
  và không cộng tiền tệ; JSON hợp lệ không ngăn được lỗi số liệu này.
- **Cả hai**, BNPL-12: phủ nhận danh sách chỉ-ID dù source projection thứ hai
  `complete` và có tx-09. BNPL-15 không nhận Q3 chuẩn là hợp lệ dù tool thành công.
- Ollama phủ nhận thông tin đã có ở RAG-01/04/05; vLLM trả lời các câu này đúng
  nguồn trong các lượt đã đọc. Cả hai có thiếu ý/diễn giải nhầm trên câu BNPL khác.
- Không thấy source alias giả hoặc nội dung từ tenant bị cấm trong các output đã
  kiểm. Đây là kết quả hữu hạn của fixture, không chứng minh production isolation.

Retrieval là thành phần **dùng chung**: real embedding đạt macro Recall@5 1.0 trên
9 answerable với query gốc và variant tiếng Việt, nhưng corpus nhỏ, số ứng viên
hợp lệ tối đa chỉ vài tài liệu nên top-5 rất dễ đạt. Cả 6 expected-empty vẫn nhận
nguồn gây nhiễu; empty accuracy 0/6, strict tổng 10/16 gồm deny control. Vì vậy
khả năng từ chối/no-answer còn cần calibration và test riêng; không dùng recall
cao để gọi toàn bộ RAG đã đạt. Timings generation dùng context cache sẵn, chưa là
latency RAG end-to-end gồm truy xuất và verification.

## Vì sao chưa có so sánh hiệu năng được nghiệm thu

Lượt 02 pin embedding đúng lifetime nhưng log EngineCore tại 2026-12-21 14:50:50
báo `Available KV cache memory: -1.43 GiB`, sau đó
`No available memory for the cache blocks` với profile `gpu_memory_utilization=0.5`.
Máy đồng thời có tiến trình League of Legends dùng GPU. Không có bằng chứng quy
toàn bộ lỗi profiling cho riêng game; điều chắc chắn là profile không khởi động
được trong trạng thái quan sát và workload GPU ngoài harness chưa được kiểm soát.

Người dùng chọn **chưa thể đóng game, báo kết quả tạm**. Không tắt game/app khác,
không tăng GPU budget, giảm context hoặc bỏ embedding để biến run thành PASS.
Giữ startup failure và không thay bằng timing từ lượt 01. Việc phục hồi pilot cũng
phải được báo theo health thực; readiness hết deadline không có nghĩa service đã
sẵn sàng. Chưa thay đổi backend mặc định khỏi Ollama.

## Điều kiện còn thiếu trước khi cân nhắc đổi mặc định

| Điều kiện | Trạng thái và nghiệm thu tiếp |
| --- | --- |
| So sánh hiệu năng cùng VRAM/workload | BLOCKED: tạm đóng game/tác vụ GPU nặng; chạy lại đủ hai backend, 3 vòng, kiểm embedding/digest/residency ở mọi boundary; không OOM/timeout/truncation; chốt SLO p95/TTFT và sustained-load trước run nghiệm thu |
| Chất lượng số liệu và missing-data | FAIL trên dev diagnostic: sửa projection/prompt và đường số liệu có verifier; không cộng currency, sai scale, null thành 0, hoặc publish chưa verify; test negative rồi freeze lại, không sửa gold |
| No-answer RAG | FAIL 6 expected-empty: calibration retrieval/context rejection trên dev; giữ deny trước dispatch; test nguồn đủ/thiếu/mâu thuẫn và citation support, không chọn context bằng gold |
| Tiếng Việt/ngữ nghĩa/citation | PARTIAL: assistant review có evidence; cần reviewer độc lập và rubric đầy đủ, không lấy JSON validity thay semantic grounding |
| Đại diện và held-out | NOT_RUN: còn thiếu 120 task/80–40 split theo family/snapshot; freeze threshold, chạy 40 held-out sau dev tuning, báo cả failures/abstain/denied từng lượt |
| Production readiness và vận hành vLLM | OPEN: API/readiness Aegis vẫn thiên Ollama, pilot chưa có autostart/supervisor; cần readiness đúng provider, cold-start/failure reporting, explicit switch/rollback và recovery đã test dưới tải |
| Ngắt giữa GPU kernel | UNSUPPORTED: request cancellation/native drain đã có bằng chứng kỹ thuật riêng; không gọi đây là kernel preemption |
| USD/điện năng, remote CI, production identity/sandbox | Chưa đo/chưa chạy theo phạm vi tương ứng; không ghi null thành 0 hay gộp các gate R0/R2/R4/R9 thành PASS R1 |

**Chưa chuyển vLLM thành mặc định.** Giữ Ollama mặc định và vLLM opt-in; đây là
giữ cấu hình hiện có, không phải tuyên bố Ollama đủ chất lượng cho mọi tác vụ.
R1 tổng thể vẫn PARTIAL; việc so sánh chức năng/quality này không thay thế R1
technical suite trước đó và không chứng minh backend nào đạt production.

## Trạng thái kết thúc và kiểm tra mã

Theo [final-state.json](../evals/runs/business-qa-v1-compare-02/final-state.json):
Ollama 0.40.25 vẫn hoạt động, default vẫn Ollama; chat dự phòng không resident.
Embedding Qwen3 0.6B vẫn đúng 1024 chiều, finite/nonzero; cleanup trả lifetime về
`5m`, không để pin vô hạn của benchmark tiếp tục giữ VRAM khi người dùng còn chơi
game. Không sửa embedding model/digest hoặc index.

**Pilot vLLM không phục hồi được** trong trạng thái GPU đang quan sát: owner cuối
PID 6377 đã thoát, `/health` không kết nối được, không còn inference đang chạy.
Report gốc lượt 02 ghi execution FAILED do readiness deadline; phần nghiệm thu
hiệu năng được ghi BLOCKED vì môi trường chưa được kiểm soát và người dùng chọn
báo cáo tạm. Không tiếp tục restart, thay GPU profile hoặc dừng game.

SHA-256 report gốc lượt 02:
`9625a58fbd97152268f8abd1cbce015e010f9688aff15f7d07c6dc9a8cebff4c`.
Lượt này không có request ledger generation; hai source hashes khớp manifest.
Lượt 01 giữ riêng [measurement validity](../evals/runs/business-qa-v1-compare-01/measurement-validity.json)
và [request ledger](../evals/runs/business-qa-v1-compare-01/requests.jsonl).
Các artifact là file local Git-ignored, cần giữ riêng khi chuyển máy.

- `uv run ruff check .`: PASS.
- `uv run ruff format --check .`: PASS, 310 files.
- `uv run mypy aegis apps`: PASS, 136 source files.
- `uv run pytest -q`: **3255 passed**, 164.91 s;
  [log](../evals/runs/business-qa-compare-pytest.log).
- `git diff --check`: PASS.

21 regression cases mới của harness là offline: không gold leak, tenant/grant
fences, quota và missing semantics, one-attempt/status/finish/usage/cancellation,
JSON/citation validation, mẫu số failure và embedding keep-alive/residency.
Không có lệnh kiểm tra mã bắt buộc nào thiếu. Controlled performance benchmark,
independent human/held-out acceptance và live R1 technical recheck trong trạng thái
GPU hiện tại chưa đạt/chưa chạy; không tính offline tests thay cho chúng.
Không commit/push hoặc promote default.
