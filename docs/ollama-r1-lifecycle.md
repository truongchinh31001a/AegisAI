# R1 — Daemon lifecycle, malformed output và server termination

Cập nhật tiếp theo: [Active-request drain và giới hạn kernel preemption](ollama-r1-active-drain.md)
đã triển khai Aegis admission/drain; vẫn giữ capability native chưa hỗ trợ riêng.

Cập nhật tiếp theo: [R1 technical probes](ollama-r1-technical.md) kiểm graceful shutdown,
embedding/concurrent cancellation và HTTP/vector fault injection; xem scope và giới hạn mới.

## Kết quả hiện tại

Đã chạy Ollama **0.40.25** thật trên Windows/RTX 4060, dùng hai model Qwen3 đã
pin digest. Bộ kiểm tra mở rộng đạt **12 PASS, 0 FAIL, 0 NOT_RUN**. Có thêm một
probe cancellation độc lập xác nhận runner nhận cancel và nhả slot. R1 tổng thể
vẫn **PARTIAL** vì các gate dataset, chất lượng, ngân sách và production còn mở.

| Mục từng NOT_RUN | Bằng chứng và điều kiện đã đạt | Phạm vi còn thiếu |
| --- | --- | --- |
| Stop/restart daemon | Daemon riêng đã warm-up; stop cây tiến trình; cả hai adapter trả `PROVIDER_UNAVAILABLE`, readiness false; restart PID mới và warm-up chat/embedding thành công | Graceful shutdown hoặc recovery dưới tải đồng thời chưa đo |
| Phản hồi sai định dạng | Model thật trả `{"action":{"reason":" ","type":"STOP"}}`, `done=true`, `done_reason=stop`; native adapter từ chối bằng `VERIFICATION_FAILED`; không thực thi action | Đã kiểm malformed structured action; HTTP JSON envelope hỏng hoặc vector payload hỏng chỉ có regression offline |
| Dừng inference phía server | Stream thực đang sinh nội dung bị buộc dừng cùng daemon/runner; không có normal done; xác minh toàn bộ PID trong cây đã biến mất; restart rồi chạy lại 9 ca core | Không suy ra từ forced stop rằng mọi client cancellation đều giải phóng compute |
| Cancellation tự giải phóng runner | Probe riêng đóng stream sau 4 chunk nội dung, quan sát `cancel task` và `release` cùng task 8, sau đó tất cả slot idle; không kill daemon trước quan sát | Chưa kiểm embedding đang chạy hoặc nhiều request đồng thời; thời gian là một quan sát, không phải SLA |

Không dùng MockTransport hoặc sửa response để tạo bằng chứng live. Probe malformed
giữ `output_mode=action` và schema wire của adapter. Input tổng hợp yêu cầu reason
chỉ có whitespace; model phát ra đúng giá trị không hợp lệ với canonical contract.
Wire grammar thiếu unanchored nonblank regex theo fix trước, nên local validation
vẫn cần thiết. Raw response có usage 628 input / 15 output tokens được giữ trong
JSON để xác định đúng nguyên nhân, không tính mọi lỗi adapter là malformed PASS.

## Cách cô lập và giới hạn

`apps/ollama_acceptance.py` là composition root opt-in, chỉ hỗ trợ Windows với
đường dẫn `ollama.exe` rõ ràng. Nó tạo daemon ở port loopback riêng, context 4096,
parallel 1, tối đa hai model resident. Không stop daemon chính tại port 11434;
PID daemon chính sau kiểm tra vẫn **20296**. Các model dùng chung weights đã cài;
probe vẫn tiêu thụ GPU/RAM của máy trong thời gian chạy.

Các thao tác process/console riêng của Windows từ chối chạy trên nền tảng khác
bằng `ValueError` trước khi gọi API Windows. CI Ubuntu kiểm tra kiểu cho cả Linux
và Windows (`mypy --platform win32`) để kiểm tra cả các nhánh Windows được bảo vệ
bằng `sys.platform`; việc này không chạy các probe live.

Chỉ stop PID lấy từ handle `Popen` do runner tạo, dùng `taskkill /T /F` cho cây
tiến trình thuộc daemon đó. Đây là forced shutdown/crash-recovery profile, không
gọi là graceful shutdown. Sau probe, các daemon kiểm thử đều được dọn dẹp.

Runner giữ source hash, PID, usage, request paths và raw response tổng hợp.
Core vẫn có caps 14 model request entries, 8 metadata entries. Các bước lifecycle
có budget riêng tối đa 18 model entries, 82 HTTP entries; tổng quy trình tối đa
900 s. Stream termination cap 1024 output tokens, timeout 30 s, whole step 35 s;
trigger stop ở chunk thứ 4. JSON có thể ghi 5 chunk đã nhận do buffered chunk còn
được đọc sau stop; đó không phải đo chính xác token count tại thời điểm kill.
Usage của inference bị ngắt để null; không tự gán cost bằng 0.

Probe cooperative bổ sung dùng một daemon khác và đúng một stream đang chạy.
Sau đóng connection, quan sát tối đa 10 s, không gửi request inference khác và
không kill daemon trước khi đọc sự kiện runner. Log ghi:

```text
slot launch_slot_: id  0 | task 8 | processing task, is_child = 0
srv          stop: cancel task, id_task = 8
slot      release: id  0 | task 8 | stop processing: n_tokens = 37, truncated = 0
srv  update_slots: all slots are idle
```

Chuỗi này được quan sát sau **0.109 s** kể từ đóng stream. Đây là bằng chứng
runner kết thúc task cụ thể, mạnh hơn chỉ quan sát GPU thấp hoặc model loaded.
Không xác nhận latency percentile, tất cả workload hay mọi phiên bản Ollama.

## Evidence và chạy lại

Run core/lifecycle: `ecfd8b04f92149218811cacaa7f22e60`, tổng 38.969 s. Sau lần
restart thứ hai, chạy lại core và kiểm digests trước/sau không đổi. Hai model vẫn
offload GPU, `/api/ps` ghi VRAM chat 3,175,004,241 bytes và embedding 1,220,458,577
bytes, context 4096. Đây không phải benchmark tốc độ/chất lượng.

- [Bảng tổng hợp](../evals/runs/qwen3-r1-lifecycle-summary.json) liên kết hai artifact
  độc lập và giữ riêng scope/remaining gates.
- [Core + lifecycle JSON](../evals/runs/qwen3-r1-lifecycle-verified.json), giữ raw
  malformed response, stop/restart, forced termination và 9 ca core.
- [Cooperative disconnect JSON](../evals/runs/qwen3-cooperative-disconnect.json),
  giữ cancel/release/idle cùng task ID và source hash observer.
- [Lượt đầu](../evals/runs/qwen3-r1-lifecycle-initial.json) được giữ làm lịch sử;
  lượt verified bổ sung raw malformed proof và kiểm process-exit rõ ràng hơn.

Artifact/log local trong `evals/runs/` được Git ignore. Main JSON giữ
`cooperative_client_cancellation=NOT_ACCEPTED` vì main runner chỉ kiểm forced stop;
probe bổ sung phía trên mới cung cấp bằng chứng cooperative. Không sửa artifact
cũ để thay đổi kết quả quan sát của nó. CLI core `apps.ollama_live` vẫn không tự
dừng daemon và vẫn để ba placeholder NOT_RUN khi chạy riêng.

```powershell
uv run python -m apps.ollama_acceptance --ollama-executable C:/Users/ADMIN/AppData/Local/Programs/Ollama/ollama.exe --output evals/runs/qwen3-r1-lifecycle-recheck.json
uv run python evals/runs/check_ollama_cooperative.py
```

Chọn tên output mới; runner không ghi đè evidence. Observer cooperative hiện là
script local dùng đường dẫn/model của máy này và từ chối output đã tồn tại; muốn
chạy lại cần bản sao với tên output mới. Không sửa hoặc xóa evidence cũ.

Các gate còn mở: malformed HTTP/vector payload live, graceful daemon shutdown,
embedding/concurrent server cancellation, held-out dataset 120 cases/80–40 split,
quality/Recall@5, latency/cost thresholds, durable budgets, identity/sandbox và CI
live. Ba mục ban đầu đã có bằng chứng thực trong phạm vi mô tả; không nâng R1 tổng
thể lên COMPLETE.

## Kiểm tra mã nguồn

- `uv run ruff check .`: PASS.
- `uv run ruff format --check .`: PASS.
- `uv run mypy aegis apps`: PASS, 127 source files.
- `uv run pytest -q`: **3127 passed**, 126.74 s,
  [log local](../evals/runs/qwen3-r1-lifecycle-pytest.log).
- `git diff --check`: PASS. Không có lệnh kiểm tra bắt buộc bị bỏ lại.

Không commit/push hoặc chạy remote CI. Source hash của runner và artifact checksum
được lưu trong evidence; checksum chỉ kiểm tính toàn vẹn, không chứng thực nguồn.
