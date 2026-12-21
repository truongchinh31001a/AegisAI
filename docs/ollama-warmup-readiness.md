# Qwen3 mặc định, warm-up và nghiệm thu R1

Cập nhật tiếp theo: [R1 technical probes](ollama-r1-technical.md) kiểm graceful shutdown,
embedding/concurrent cancellation và HTTP/vector fault injection; xem scope và giới hạn mới.

Cập nhật sau báo cáo này: [R1 lifecycle và server cancellation](ollama-r1-lifecycle.md)
đã kiểm ba mục còn NOT_RUN trong daemon cô lập; có 12 PASS và probe cancel/release riêng.
Kết quả bên dưới được giữ theo đúng phạm vi/lượt chạy lịch sử.

## Thay đổi và điều kiện nghiệm thu

Mặc định trong Settings, `.env.example` và workflow live:

- Chat: `qwen3:4b-instruct-2507-q4_K_M`.
- Embedding: `qwen3-embedding:0.6b`, **1024 chiều**.

Máy này không có `.env` hoặc process override cho các model khi kiểm tra. Có thể
đổi bằng `LLM_MODEL`, `OLLAMA_EMBEDDING_MODEL`, `OLLAMA_EMBEDDING_DIMENSIONS`.
RAG dùng index cũ 768 chiều cần re-embed sang space mới; thay mặc định không tự
migrate dữ liệu. Revision embedding được lấy từ digest model đã cài, không giả
định hai tag hoặc hai revision dùng chung vector space.

| Điều kiện | Kết quả |
| --- | --- |
| Mặc định chọn đúng hai Qwen3 và output embedding 1024 chiều | Đạt: R1 chạy không truyền model/dimensions, có pin digest |
| Warm-up gọi generation và embedding thật trước inference | Đạt: hai native adapter calls, không retry hoặc tải model |
| Cold-start có deadline riêng, không tăng timeout inference | Đạt: 180 s/call, 300 s tổng warm-up; R1 giữ generation 90 s, embedding 30 s |
| Warm-up lỗi/timeout/cancel không báo ready | Đạt qua regression offline, gồm lỗi embedding sau generation thành công |
| `/health` sống khi đang warm-up; `/ready` 503 rồi 200 | Đạt qua HTTP loopback thật: 64 samples |
| Readiness mất hiệu lực khi model unload, digest đổi hoặc daemon lỗi | Đạt qua regression offline; kiểm `/api/ps` mỗi lần gọi `/ready` |
| R1 generation, structured STOP, embeddings/order, missing-model, client timeout/cancel | Đạt: 9 PASS, 0 FAIL |
| Daemon lifecycle, malformed response live, server-side termination | Chưa đạt nghiệm thu: 3 NOT_RUN |

## Thiết kế và vận hành

`apps/ollama_runtime.py` điều phối warm-up, dùng nguyên native adapters và local
contract validation. Generation phải trả marker kiểm tra; embedding phải finite,
nonzero và đúng số chiều. Sau đó `/api/ps` phải có cả hai digest đã chọn. Metadata
model loaded đơn thuần không đủ để báo ready khi chưa inference thành công.
Warm-up dùng input tổng hợp cố định, cap 64 output tokens và hai inference calls
tuần tự. API resolves digest từ local inventory, từ chối missing/remote models.
R1 còn kiểm capability, native dimension và pin digest trước warm-up.

API tạo client và chạy warm-up nền trong lifespan, không gọi mạng khi import.
`/health` là liveness độc lập; `/ready` là readiness của cặp Ollama. Fake/OpenAI
trả `503 unsupported_provider` cho readiness này, không suy ra cloud readiness.
Shutdown hủy task warm-up rồi đóng client. Lỗi được trả bằng safe error code.
Core `aegis` chỉ chứa cấu hình; không import HTTPX, FastAPI hoặc `apps`.

Các biến giới hạn:

```text
OLLAMA_WARMUP_TIMEOUT_SECONDS=180
OLLAMA_WARMUP_TOTAL_SECONDS=300
```

Per-call tối đa 180 s, tổng tối đa 360 s; không retry ngầm. Khi timeout hoặc
model bị unload, API giữ `503 failed`; sau khi khắc phục phải restart API để
warm-up lại. Readiness không giữ model resident vô thời hạn: Ollama keep-alive
vẫn áp dụng. Không tự pull, restart daemon hay fallback cloud. Timeout/cancel
phía client không chứng minh compute phía server đã dừng.

Warm-up tự động áp dụng cho API startup và CLI R1. CLI generation `apps.llm`
giữ request deadline/retry hiện có; có thể warm-up tường minh trước khi dùng:

```powershell
uv run python -m apps.ollama_runtime
uv run python -m apps.llm --prompt "Tra loi ngan gon: 2 + 2 bang bao nhieu?"
uv run python -m apps.ollama_live --expected-generation-digest 0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0 --expected-embedding-digest ac6da0dfba84a81fdbfbaf330198c33cd77c4cdfc53e8bc50eb581914a15621d --output evals/runs/qwen3-readiness-recheck.json
```

R1 report `ollama-live-r01-v2` ghi riêng warm-up/usage và thời gian inference.
Caps mới: **14 model request entries** (2 warm-up + 12 core), 8 metadata entries;
lượt đo có 7 metadata entries. Deadline preflight 20 s, warm-up 300 s, core suite
240 s được tách riêng. Warm-up không thêm PASS vào mẫu số 9 case.

## Kết quả thực trên RTX 4060

Run `844716fa200b486293e389725d108339`, thời điểm
`2026-12-20T19:00:30.935833+00:00`, Ollama 0.40.25. Observer xác nhận `/api/ps`
trống trước khi chạy; không xóa cache CUDA/driver/disk. Đây là unload/reload,
không phải máy mới hoặc lần JIT đầu tiên.

| Phép đo | Thời gian quan sát |
| --- | --- |
| Warm-up chat | 2.391 s |
| Warm-up embedding | 1.125 s |
| Tổng warm-up | 3.516 s |
| Pha inference R1 | 0.625 s |
| Tổng preflight + warm-up + R1 | 4.203 s |

R1: **9 PASS, 0 FAIL, 3 NOT_RUN**, exit 0. Cả hai model được `ollama ps` báo
**100% GPU**, context 4096. `/api/ps` ghi VRAM chat 3,175,004,241 bytes và
embedding 1,220,458,577 bytes; bằng resident size của từng model. Các số trên là
một run chẩn đoán, không phải benchmark chất lượng tiếng Việt/RAG hoặc p95 latency.

HTTP API probe dùng tiến trình Uvicorn riêng tại loopback port 18081, với hai
model đã unload. `/ready` trả `503 warming` rồi `200 ready`; `/health` trả 200 ở
cả 64 samples. API probe được dừng sau kiểm tra. Lần chuẩn bị đầu gặp metadata
ReadTimeout 5 s ngay sau `ollama stop`, trước khi API được khởi động; sau khi xác
nhận `/api/ps` trống, probe chạy thành công. Không tính sự cố chuẩn bị đó thành
một ca R1 PASS hoặc bằng chứng server-side termination.

Evidence local được Git ignore, giữ riêng các run lỗi lịch sử:

- [R1 JSON](../evals/runs/ollama-qwen3-rtx4060-r1-readiness.json), SHA-256
  `7681d4e94627cc36e3fd157fb733774e6abcb8c428bcfe47011037dfaa86bfc2`.
- [GPU samples](../evals/runs/ollama-qwen3-rtx4060-gpu-readiness.json), SHA-256
  `42ba131b1eaf1bea90e4f0a654ac7c7e711429ae00dc1ed0083f1f8751ff8752`.
- [HTTP API readiness](../evals/runs/ollama-qwen3-api-readiness.json), SHA-256
  `70aae5ae72997b240cd6437edb2a3c244c56b0aac3b20317df2f2739b2d8ec29`.

R0/R1 tổng thể vẫn **PARTIAL**. Ngoài ba NOT_RUN, còn bộ 120 cases/80–40 split,
chất lượng tiếng Việt/Recall@5, latency/cost thresholds, post-dispatch timeout,
durable budgets và CI live. Lượt first-load timeout trước đây được giữ nguyên
trong [báo cáo GPU lịch sử](ollama-rtx4060-qwen3.md).

## Kiểm tra mã nguồn

- `uv run ruff check .`: PASS.
- `uv run ruff format --check .`: PASS.
- `uv run mypy aegis apps`: PASS, 126 source files.
- `uv run pytest -q`: **3111 passed**, 109.02 s;
  [log local](../evals/runs/qwen3-readiness-pytest.log).
- `git diff --check`: PASS. Source hashes trong R1 khớp mã hiện tại.

Lượt full-test trước bị ngắt nên đã chạy lại toàn bộ và giữ log. Không có lệnh
kiểm tra bắt buộc còn thiếu; remote CI chưa chạy. Không commit hoặc push.

Tham chiếu API: [Ollama chat](https://docs.ollama.com/api/chat),
[embedding](https://docs.ollama.com/api/embed),
[loaded model inventory](https://docs.ollama.com/api/ps).
