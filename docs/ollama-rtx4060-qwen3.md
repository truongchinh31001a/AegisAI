# Ollama RTX 4060 — Qwen3 generation và embedding live

Cập nhật sau báo cáo này: [R1 lifecycle và server cancellation](ollama-r1-lifecycle.md)
đã kiểm ba mục còn NOT_RUN trong daemon cô lập; có 12 PASS và probe cancel/release riêng.
Kết quả bên dưới được giữ theo đúng phạm vi/lượt chạy lịch sử.

Cập nhật hiện tại: [Qwen3 mặc định, warm-up/readiness và R1](ollama-warmup-readiness.md).
Các run và caps bên dưới được giữ làm lịch sử trước thay đổi warm-up.

## Kết quả

Đã cấu hình và quan sát inference qua **CUDA trên NVIDIA GeForce RTX 4060 8 GB**,
Ollama **0.40.25**, driver NVIDIA **617.14**, Windows 11. Hai model đều được
`ollama ps` báo **100% GPU**, context 4096, runner `llamacpp`.

R1 với cặp mới đạt **9 PASS, 0 FAIL, 3 NOT_RUN** ở lượt warm và lượt nạp lại sau
khi unload model. R0/R1 tổng thể vẫn PARTIAL theo các gate còn mở bên dưới.
Lượt GPU đầu có một TIMEOUT được giữ nguyên trong evidence, không đổi thành PASS.

| Vai trò | Model | Model tải về | Resident VRAM ở lượt cuối |
| --- | --- | --- | --- |
| Chat | `qwen3:4b-instruct-2507-q4_K_M` | 2,497,293,803 bytes | 3,175,004,241 bytes, khoảng 3.2 GB |
| Embedding | `qwen3-embedding:0.6b` | 639,150,858 bytes | 1,220,458,577 bytes, khoảng 1.2 GB |

Resident memory bao gồm runtime/context, không chỉ weights tải về. Hai giá trị
resident cộng khoảng 4.09 GiB; số đo GPU toàn máy còn bao gồm desktop và ứng dụng
khác. Không dùng tổng utilization để gán toàn bộ hoạt động GPU cho Ollama.

Digest đã pin và không đổi qua các lượt:

- Chat: `0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0`.
- Embedding: `ac6da0dfba84a81fdbfbaf330198c33cd77c4cdfc53e8bc50eb581914a15621d`.
- Embedding native/output: **1024 chiều**, khác space 768 chiều của EmbeddingGemma.

## Chẩn đoán và cấu hình đã áp dụng

Trước thay đổi, `nvidia-smi` nhận RTX 4060, cả hai DLL CUDA v12/v13 nạp được,
không có override ép CPU trong các biến GPU đã kiểm tra. Nhưng daemon cũ chỉ ghi
`inference compute id=cpu library=cpu`.

Đã dừng đúng daemon `ollama.exe serve` có PID/path được xác minh, rồi khởi động
lại từ thư mục cài đặt với profile bên dưới. Daemon mới tự phát hiện CUDA v13,
compute capability 8.9 và đúng RTX 4060; các bước init GPU đều đạt. Không đủ bằng
chứng để quy nguyên nhân gốc cho driver hay một DLL cụ thể: điều được xác nhận là
discovery CPU-only của tiến trình cũ và CUDA discovery thành công của tiến trình mới.

Các thiết lập sau đã lưu vào **User environment** trên máy này:

```text
OLLAMA_HOST=127.0.0.1:11434
OLLAMA_CONTEXT_LENGTH=4096
OLLAMA_NUM_PARALLEL=1
OLLAMA_MAX_LOADED_MODELS=2
```

Tiến trình phục vụ hiện tại cũng nhận trực tiếp các giá trị này. Các tiến trình
Ollama đang chạy trước khi thay User environment cần restart để đọc cấu hình mới.
Daemon được chạy hidden, working directory là thư mục chứa `ollama.exe`; API chỉ
lắng nghe loopback. Các tham số này là cấu hình Ollama, không phải Settings của AegisAI.

GPU được giới hạn bằng `CUDA_VISIBLE_DEVICES` theo UUID ở **riêng tiến trình daemon**;
không ghi biến CUDA toàn cục để tác động ứng dụng GPU khác. Backend CUDA được tự
phát hiện, không đặt override `OLLAMA_LLM_LIBRARY`. Log chẩn đoán dùng DEBUG rồi
daemon được khởi động lại ở chế độ bình thường trước các lượt R1 được ghi nhận.

Giá trị User environment trước thay đổi và giá trị mới được giữ trong
[configuration backup](../evals/runs/ollama-rtx4060-user-settings.json).
Tất cả bốn giá trị trước thay đổi đều null trên máy này.

## Bằng chứng GPU

Log daemon ghi:

```text
library=CUDA compute=8.9 description="NVIDIA GeForce RTX 4060" libdirs=ollama,cuda_v13
offloaded 37/37 layers to GPU
offloaded 29/29 layers to GPU
```

Các dòng offload lần lượt tương ứng chat và embedding khi load, và lặp lại sau
khi model được unload/reload. `/api/ps` trả `size_vram == size` cho cả hai model;
CLI cũng báo `100% GPU` cho từng model. NVIDIA compute-process inventory quan sát
các `llama-server.exe` tương ứng đang có CUDA context. Đây là bằng chứng model
offload; không có nghĩa tokenization hoặc mọi công việc của tiến trình đều ở GPU.

Observer chỉ gọi metadata và `nvidia-smi`, không tạo inference. Windows WDDM trả
`[N/A]` cho bộ nhớ từng compute process; giá trị này giữ nguyên, không quy thành 0.
Các request metadata của observer tách khỏi ledger/caps của CLI R1.

Evidence chính:

- [R1 sau unload/reload](../evals/runs/ollama-qwen3-rtx4060-r1-reload.json):
  SHA-256 `3a6d94350b0a2f4409281e5062bd893814bd49ff72c905faf5569c1694c9cf89`.
- [GPU samples sau unload/reload](../evals/runs/ollama-qwen3-rtx4060-gpu-reload.json):
  SHA-256 `7ac3e66e150fc584255e719a414bd8cbdd10f1cf4ffcdf12c3f2ed112f6984a1`.
- [Operational observer](../evals/runs/run_qwen3_gpu_probe_reload.py): source hash
  ghi trong JSON GPU; script chỉ bao quanh CLI hiện có, giới hạn thời gian 300 giây.
- [Download inventory](../evals/runs/qwen3-gpu-pull.json) ghi model/digest/bytes.

Các file ở `evals/runs/` là evidence local được Git ignore, không đi vào package.
Retain chúng cùng báo cáo nếu cần kiểm tra lại; checksum không phải chữ ký chứng
thực nguồn. Source adapter/runner không đổi so với lần nghiệm thu R0/R1 trước.

## R1: giữ riêng lần đầu, warm và reload

| Điều kiện | Kết quả | Thời gian suite được quan sát | Evidence |
| --- | --- | --- | --- |
| Lượt GPU đầu sau tải model/restart daemon | 8 PASS, 1 FAIL, 3 NOT_RUN; embedding TIMEOUT | 115.640 s | [initial](../evals/runs/ollama-qwen3-rtx4060-r1.json) |
| Model đã nạp; sau một embedding warm-up thành công | 9 PASS, 0 FAIL, 3 NOT_RUN | 0.922 s | [warm](../evals/runs/ollama-qwen3-rtx4060-r1-warm.json) |
| Unload cả hai, xác nhận `/api/ps` trống, rồi load lại; cache CUDA/driver không bị xóa | 9 PASS, 0 FAIL, 3 NOT_RUN | 4.469 s | [reload](../evals/runs/ollama-qwen3-rtx4060-r1-reload.json) |

Lượt cuối: `4a11126299404348866682bcb2d2e4d4`, thời điểm
`2026-12-20T18:38:46.660588+00:00` (21/12/2026 tại Asia/Bangkok).

Lượt đầu text mất 84.985 s; embedding chạm deadline sau 30.015 s. Đây là failure
thực tế của run đó. Sau đó embedding đã trả đúng 1024 chiều và các lượt sau đạt
trong cùng giới hạn. Chưa xác minh cơ chế cache/JIT nào gây khác biệt; các thời gian
trên là quan sát chẩn đoán, không phải benchmark speedup so với cặp model cũ.

Không tăng timeout hoặc thêm retry để biến run lỗi thành PASS. Cả ba lượt dùng
single-attempt adapters, tối đa 12 model request entries, 8 metadata entries,
64 output tokens/request, generation timeout 90 s, embedding timeout 30 s và suite
deadline 240 s. Warm-up ngoài suite được ghi nhận riêng, không tính vào mẫu số R1.
Mốc 4.469 s không bao gồm inventory ngoài suite hay thời gian observer.

Ở lượt reload:

- Text đúng `AEGIS_LIVE_OK`, 26 input / 7 output / 33 total tokens.
- Structured STOP đúng schema/reason, 612 input / 19 output / 631 total tokens.
- Embedding finite/nonzero, đúng 1024 chiều. Batch đảo thứ tự và từng input độc
  lập đều khớp vector tương ứng, max coordinate deltas 0.0 trên các input này.
- Missing generation/embedding model trả typed INVALID_INPUT.
- Client timeout/cancel đạt trong phạm vi đã nêu ở báo cáo R0/R1 gốc. Client
  cancellation không xác nhận inference phía server đã dừng.
- Model digests không đổi trước/sau run; USD và total usage chưa đo đủ giữ null.

## Điều kiện nghiệm thu còn mở

- R1 vẫn giữ 3 NOT_RUN: daemon stop/restart acceptance có kiểm soát, malformed
  response live và authoritative server-side termination. Việc restart để cấu
  hình hoặc unload model ở đây không thay toàn bộ lifecycle/recovery test đó.
- Lượt timeout client có thể dừng trước body transmission; post-dispatch slow-server
  timeout vẫn cần kiểm riêng.
- Startup từ môi trường/cache thật sự mới chưa được nghiệm thu trong 30 giây cho
  embedding. Cần readiness/warm-up rõ ràng hoặc acceptance profile cold-start
  được chốt trước production; không coi cache reload này là clean-machine test.
- Chưa đo chất lượng tiếng Việt/Recall@5, chưa có 120 cases/80–40 split và chưa
  nghiệm thu ngân sách task, BNPL, identity, sandbox hay CI live.

GPU execution cho cặp model này đã được quan sát; các gate chất lượng và production
khác giữ trạng thái riêng. Không đổi nhãn toàn bộ R0/R1 thành hoàn thành.

## Chạy lại và rollback

Kiểm tra local sau thay đổi đạt: `uv run ruff check .`,
`uv run ruff format --check .`, `uv run mypy aegis apps` (125 source files) và
`uv run pytest -q` (**3,079 passed**). Links, model offload, source/evidence hashes
và điều kiện model đã unload trước lượt reload cũng đã được đối chiếu. Không suy
ra remote CI hoặc quality benchmark từ kết quả local này.

```powershell
uv run python -m apps.ollama_live --generation-model qwen3:4b-instruct-2507-q4_K_M --embedding-model qwen3-embedding:0.6b --embedding-dimensions 1024 --expected-generation-digest 0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0 --expected-embedding-digest ac6da0dfba84a81fdbfbaf330198c33cd77c4cdfc53e8bc50eb581914a15621d --output evals/runs/ollama-qwen3-rtx4060-recheck.json
ollama ps
```

Lệnh trên chọn cặp mới tường minh; model trong `.env`/Settings là cấu hình riêng.
Không trộn vector 1024 chiều với index EmbeddingGemma 768 chiều: re-embed thành
space mới khi chuyển RAG.

Để tái lập User environment, áp dụng đúng bốn key trong bảng profile rồi restart
Ollama từ phiên terminal/app đã nhận biến mới. Để rollback các key này trên máy
hiện tại, phục hồi giá trị `before` trong backup local; không thay key khác:

```powershell
$savedGpuConfig = Get-Content -Raw evals/runs/ollama-rtx4060-user-settings.json | ConvertFrom-Json
foreach ($gpuConfigKey in @('OLLAMA_HOST','OLLAMA_CONTEXT_LENGTH','OLLAMA_NUM_PARALLEL','OLLAMA_MAX_LOADED_MODELS')) {
    [Environment]::SetEnvironmentVariable($gpuConfigKey, $savedGpuConfig.before.$gpuConfigKey, 'User')
}
```

Sau rollback cần restart daemon để thay môi trường hiện tại; không kill tiến trình
khác theo tên hoặc xóa weights để rollback tuning. Mọi restart cần xác minh đúng
PID/executable `ollama.exe serve` đang sở hữu listener và phạm vi công việc được dừng.

Tham chiếu: [Ollama GPU support](https://docs.ollama.com/gpu),
[context và offloading](https://docs.ollama.com/context-length),
[R0/R1 trước đó](r01-live-acceptance.md).
