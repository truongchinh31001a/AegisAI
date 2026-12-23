# Kết quả lượt 03: vLLM và Ollama trên cùng bộ 38 câu tiếng Việt

**Giữ Ollama làm mặc định; vLLM tiếp tục opt-in.** Lượt 03 hoàn tất phép đo cục bộ,
khắc phục blocker khởi động và embedding hết keep-alive của các lượt trước.
Ollama có latency request thấp hơn và headroom VRAM lớn hơn trong hai cấu hình
đang triển khai. vLLM có lợi thế thời gian nhận content đầu dưới tải client 2.
Cả hai vẫn có lỗi nghiệp vụ nghiêm trọng nên chưa đạt quality gate.

**Trạng thái sản phẩm: nền tảng AI có kiểm thử và thực nghiệm, chưa production-ready.**
Lần chạy guard tiếp theo `business-qa-guarded-v1-01` kết thúc `FAILED` với
`TimeoutError`, `backends: {}`; chưa có kết quả hoàn chỉnh chứng minh guard đã
khắc phục chất lượng. Chưa có held-out acceptance. Xem
[demo và các cổng nghiệm thu còn mở](product-demo.md); không gộp lần chạy guard
thất bại vào số đo lượt 03 bên dưới.

Đây là kết quả trên RTX 4060 8188 MiB, driver 617.14, desktop thông thường còn
chạy; không phải máy GPU cô lập hoặc benchmark chỉ thay riêng engine. vLLM 0.35.0
trong WSL2 dùng Qwen3-4B-Instruct-2507 AWQ/compressed-tensors; Ollama 0.40.25 dùng
Qwen3 4B Instruct 2507 Q4_K_M. Quantization, kernel, scheduler và đường HTTP khác
nhau. Xem [protocol và lịch sử](local-model-business-comparison.md).

## Phép đo và tính toàn vẹn

- Giữ nguyên dataset/gold, system/user prompts, scope và context. Dataset hash
  `c2a3a7d76cf16d9f58cb9a0cccd19083bc5786f2f51ae5c09180f084b9622ad5`.
  Shared prompt hash giống lượt 01:
  `7bd5681ee8efb76c7377252a7773211f41d5c0f8ab5cbc7e02a0ece85a00c2d8`.
- Ba vòng chất lượng/backend: 37 generation và một deny control mỗi vòng; ba
  vòng tải client 2, mỗi vòng 6 câu. **260 generation thật, 0 lỗi transport**,
  6 deny controls trước model; không retry, fallback hay MockTransport.
- Cùng temperature 0, seed 42, context 2048, output cap 512, request deadline
  90 s. Caches native bật; không flush prefix/OS cache. Input đo được tối đa 1158
  token; không truncate đầu vào hoặc output để biến lỗi thành PASS.
- Chat chạy lần lượt. Embedding Ollama Qwen3 0.6B 1024D giữ digest cũ và pin
  lifetime; đủ **13 residency checks/backend**, trước/sau mọi vòng, báo fully
  GPU resident theo native API. Không giữ cả hai chat models resident cùng lúc.
- Không thấy tiến trình game ở snapshot đầu/cuối; desktop apps vẫn có workload.
  Các số dưới là quan sát trên desktop này, không phải dự báo cho mọi tải.

## Hiệu năng request

Đơn vị giây; p95 nearest-rank. Mỗi cột ghi vòng **1 / 2 / 3**, không chọn vòng tốt
nhất. TTFT client ở đây đo tới content stream đầu tiên, không phải GPU timestamp.

| Phép đo | vLLM | Ollama |
| --- | --- | --- |
| Tuần tự p50, 37 request/vòng | 2.969 / 2.875 / 2.812 | 1.578 / 1.313 / 1.078 |
| Tuần tự p95 | 5.078 / 5.187 / 5.110 | 4.797 / 2.672 / 3.594 |
| Tuần tự TTFT p95 | 0.453 / 0.485 / 0.531 | 0.407 / 0.156 / 0.110 |
| Client 2 p95, 6 request/vòng | 4.437 / 4.421 / 4.593 | 3.391 / 3.438 / 4.031 |
| Client 2 TTFT p95 | 0.719 / 0.421 / 0.453 | 1.734 / 1.750 / 1.735 |

Pooled 111 request chất lượng/backend: p50 **2.875 vs 1.313**, p95 **5.078 vs
3.781**; max **5.422 vs 5.468**. Đây là repeated measurements trên cùng 37 câu,
không phải 111 câu độc lập. Output totals 8475 vs 8687 token; độ dài câu trả lời
không cố định hoặc giống nhau giữa hai quantization.

vLLM process start-to-health 31.093 s, first generation 3.250 s. Ollama daemon
đã chạy, first generation sau unload chat là 11.296 s, gồm load weights. Hai cold
lifecycle khác nhau và mỗi bên chỉ một cold sample; không suy ra boot SLA.

**Không dùng throughput toàn vòng harness như tốc độ thuần của engine.** Lượt
vLLM có phần ngoài request lần lượt 49.595 / 71.250 / 37.267 s; Ollama là
3.562 / 0.063 / 0.093 s. Phần này gồm công việc/scheduling của vòng harness và
ghi evidence; chưa có profiling đủ để quy cho một nguyên nhân cụ thể. Raw
wall-throughput vẫn giữ trong JSON, nhưng bảng so sánh dùng thời gian request
thực đo. Chưa chốt SLO tuyệt đối trước run nên latency gate vẫn OPEN.

## VRAM

| Quan sát trong các phase của backend | vLLM + embedding | Ollama chat + embedding |
| --- | --- | --- |
| Samples | 727 | 391 |
| Used cao nhất quan sát | 6871 MiB | 5607 MiB |
| Free thấp nhất quan sát | 1086 MiB | 2350 MiB |

Các số là **toàn GPU**, gồm desktop và ứng dụng khác, không gán hết cho model.
Used/free là hai trường native do NVIDIA trả, không suy ra free bằng phép trừ.
Toàn run có 1311 timestamps riêng biệt; sampler mục tiêu 0.5 s nhưng gap lớn
nhất thực tế **7.852 s**. Vì vậy đây là extrema được quan sát, không bảo đảm
bắt được peak hoặc headroom ở mọi thời điểm. Không có request OOM trong run.

## Tiếng Việt và RAG

Tất cả 111 generation chất lượng/backend có usage, finish `stop`, JSON hợp lệ,
không alias citation lạ/trùng. Các kiểm tra wire này không chứng minh claim đúng.

| Rà soát chẩn đoán mỗi vòng, kết quả cả 3 vòng giống nhau | vLLM | Ollama |
| --- | --- | --- |
| Điểm đáp án, chỉ 37 câu gọi model | 22/37 | 20/37 |
| Thêm một application deny control | 23/38 | 21/38 |
| Giao điểm đáp án và retrieval strict | 17/38 | 15/38 |

Đây vẫn là **assistant rubric review tạm**, không phải independent human grading
hoặc held-out acceptance. Lượt 03 có cùng prompt và output bytes với các variant
đã rà soát ở lượt 01; chỉ tái sử dụng review khi backend/case/prompt/output hashes
đều khớp, không áp điểm theo mỗi case ID bất kể đáp án. Phiếu lưu rõ provenance,
không có variant mới chưa đọc. Các lần lặp không tăng số câu độc lập.

Các lỗi cũ còn nguyên: cả hai đổi 60000 minor thành 60000 USD thay vì 600 USD,
cộng flagged EUR và USD thành 7500, phủ nhận projection chỉ-ID `complete` có
tx-09, hoặc diễn giải sai missing/empty và quota. Những lỗi này chặn quality
acceptance dù scalar score của vLLM cao hơn hai điểm.

Retrieval chung có macro Recall@5 1.0 trên 9 answerable với query gốc và variant
tiếng Việt; số ứng viên hợp lệ chỉ vài tài liệu nên top-5 dễ đạt. **Expected-empty
0/6**, strict 10/16 gồm deny control: nguồn gây nhiễu vẫn được đưa vào context.
Không gọi đây là RAG hoàn chỉnh hoặc bằng chứng semantic precision trên corpus
lớn. Generation latency ở trên dùng context đã chuẩn bị sẵn, chưa là RAG
end-to-end gồm retrieval và verification.

## Điều kiện còn thiếu và quyết định mặc định

| Điều kiện | Trạng thái sau lượt 03 | Nghiệm thu tiếp |
| --- | --- | --- |
| Có số đo thực trên cùng dữ liệu và resident embedding | ĐÃ ĐO | Giữ evidence; chưa đồng nghĩa SLO đã được duyệt |
| Latency/throughput SLO và sustained load | OPEN | Chốt SLO trước run chính thức; giải thích overhead harness, lặp với workload/background được kiểm soát, test context dài và soak |
| Số liệu/currency/missing-data/citation support | FAIL trên dev | Chuẩn hóa tiền bằng code, xác minh candidate/provenance bằng verifier; không publish claim sai hoặc chưa verify; chạy lại negative cases |
| No-answer RAG | FAIL 6 expected-empty | Calibration trên dev, context rejection/abstention có chứng cứ, không chọn context bằng gold hoặc nới ACL |
| Tiếng Việt và held-out | PARTIAL / NOT_RUN | Reviewer độc lập, dataset 120 task và 80/40 split theo family/snapshot, freeze cấu hình/rubric/ngưỡng trước held-out |
| R1 native drain/cancellation/faults | Có 20 PASS kỹ thuật trước đây | Lượt 03 không chạy lại toàn bộ fault suite; không tính 260 completion như 260 fault tests |
| vLLM API readiness/supervisor/recovery | OPEN | Readiness đúng provider, autostart có kiểm soát, cold failure reporting và explicit rollback được thử qua composition root |
| Ngắt tùy ý giữa GPU kernel | UNSUPPORTED | Khác request cancellation/native drain; không ghi thành PASS bằng smoke generation |
| USD/điện năng, production identity/sandbox, remote live CI | Chưa nghiệm thu theo scope tương ứng | Không ghi null thành 0 hoặc gộp gate R0/R2/R4/R9 thành PASS R1 |

R1 tổng thể tiếp tục PARTIAL theo báo cáo hiện tại. Chưa có căn cứ promote
vLLM: native drain/cancel là giá trị của pilot, nhưng current profile dùng nhiều
VRAM hơn, chưa thắng completion latency và chất lượng nghiệp vụ vẫn không đạt.
Giữ Ollama default không có nghĩa Ollama đủ chất lượng cho mọi tác vụ BNPL.

## Trạng thái cuối và evidence

Ollama được khởi động lại sau khi máy reboot, headless PID 10340, vẫn 0.40.25.
Default thực đọc từ Settings là **ollama**. Pilot owner cuối PID **347** đang
alive, `/health` **200**, `/v1/models` không credential **401**, alias
`aegis-qwen3-4b` gọi authenticated được. Chat dự phòng đã unload; embedding probe
1024D finite/nonzero đạt, digest không đổi, cleanup trả lifetime về `5m`.
Không đổi model/index, User environment, default provider hoặc GPU profile.

Log giữ nguyên **2 Windows Proactor callback ConnectionResetError** lúc lifecycle
đóng connection. Không có measured model request failure, nhưng không dùng run
này để tuyên bố production stability hoặc xóa các callback warning khỏi evidence.

- [Report gốc](../evals/runs/business-qa-v1-compare-03/report.json), SHA-256
  `a74724e9097d63307dd73e252eee22baf0e71a84cae85320ad45095600995387`.
- [Phân tích số đo](../evals/runs/business-qa-v1-compare-03/analysis.json),
  [request ledger](../evals/runs/business-qa-v1-compare-03/requests.jsonl),
  [GPU samples](../evals/runs/business-qa-v1-compare-03/gpu-samples.json).
- [Assistant review](../evals/runs/business-qa-v1-compare-03/assistant-rubric-review.json),
  [final state](../evals/runs/business-qa-v1-compare-03/final-state.json).
- Dataset và hai source hashes khớp manifest; `paired_prompt_hashes_match=true`.
  Artifact nằm local Git-ignored; giữ riêng khi chuyển máy. Lượt 01/02 vẫn giữ
  nguyên với invalid/blocked status lịch sử, không trộn timing vào lượt 03.

## Kiểm tra mã nguồn sau phép đo

- `uv run ruff check .`: PASS.
- `uv run ruff format --check .`: PASS, 311 files.
- `uv run mypy aegis apps`: PASS, 136 source files.
- `uv run pytest -q`: **3269 passed**, 146.10 s;
  [log](../evals/runs/business-qa-compare03-pytest.log).
- `git diff --check`: PASS.

Không có lệnh kiểm tra mã bắt buộc nào thiếu. Lượt tiếp tục này không sửa provider,
input builder, model, gold hoặc prompt; chỉ chạy lại và bổ sung báo cáo. Không
commit/push và không promote default. Source checkout lúc đo ở commit
`429754a`; hai source hashes vẫn khớp manifest sau run.
