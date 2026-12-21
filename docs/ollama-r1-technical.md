# R1 — Graceful shutdown, concurrent cancellation và payload faults

Cập nhật tiếp theo: [Active-request drain và giới hạn kernel preemption](ollama-r1-active-drain.md)
đã triển khai Aegis admission/drain; vẫn giữ capability native chưa hỗ trợ riêng.

## Phạm vi và điều kiện nghiệm thu

Runner mới `apps/ollama_r1_technical.py` chạy trên daemon Ollama riêng ở loopback,
dùng cùng weights Qwen3 đã cài. Profile kỹ thuật dùng context 4096, parallel 2;
daemon chính và User environment vẫn giữ nguyên. Sau các probe kỹ thuật, runner
chạy lại bộ core/lifecycle trước đó ở profile parallel 1. Không thay đổi domain
`aegis`, request contracts hoặc chính sách validation của native adapters.

| Nhóm | Điều kiện để tính đạt |
| --- | --- |
| Graceful shutdown | Gửi CTRL_BREAK vào process group của daemon qua console riêng ẩn; bridge ghi gửi signal thành công; exit code 0; toàn bộ cây PID đã thoát; endpoint không còn kết nối được; readiness false. Không dùng forced stop để đạt ca này |
| Embedding cancellation | Client hủy sau khi runner bắt đầu; có cancel/release đúng task, hoặc đối chứng cùng batch chứng minh phần chưa chạy bị hủy; mọi task đã start đều release và runner idle; request mới trả đúng 1024 chiều. Không suy ra kernel preemption |
| Concurrent cancellation | Hai stream thực cùng hoạt động trên hai slot; hủy A có cancel/release đúng task; B nhận thêm ít nhất 4 chunk và chưa done; hủy B có cancel/release riêng; runner idle |
| HTTP/vector faults | Native adapters qua HTTP thật tới fault proxy; proxy forward request tới Ollama thật, rồi sửa response; mỗi fault phải bị từ chối bằng VERIFICATION_FAILED với đúng một upstream request; positive controls trước/sau vẫn thành công |

`apps/ollama_console.py` giữ console riêng và process group của tiến trình do
runner tạo. Console mới được ẩn bằng STARTUPINFO; CTRL_BREAK chỉ gửi tới group
daemon trong console đó. `taskkill` chỉ là cleanup/fallback của runner và không
được tính là graceful shutdown. Bridge giữ sống nếu child quá hạn để chủ sở hữu
còn có thể dọn đúng cây tiến trình, tránh tự thoát rồi bỏ lại daemon con.

Phép thử graceful hiện áp dụng **sau khi các request đã hoàn tất hoặc được hủy**.
Không suy ra rằng native daemon tự drain mọi request đang chạy khi nhận signal.
Tham chiếu: [Windows GenerateConsoleCtrlEvent](https://learn.microsoft.com/en-us/windows/console/generateconsolectrlevent)
và [console process groups](https://learn.microsoft.com/en-us/windows/console/console-process-groups).

## Payload fault injection

Proxy chỉ bind loopback, chỉ forward `/api/chat` và `/api/embed` tới daemon riêng,
không cho origin có credentials/path/query. Mỗi proxy tối đa 16 request thành công,
body tối đa 256 KiB, upstream timeout 90 s. Không dùng MockTransport trong probe
live. Báo cáo gắn nhãn **LIVE_HTTP_FAULT_INJECTION**, giữ SHA-256 response trước và
sau sửa; không nói Ollama tự phát ra những payload này.

Mười faults được kiểm:

1. Chat response HTTP 200 nhưng JSON body bị cắt/sai cú pháp.
2. Embedding response HTTP 200 nhưng JSON body bị cắt/sai cú pháp.
3. Vector thiếu một chiều.
4. Vector toàn số 0.
5. Tọa độ string.
6. Tọa độ boolean.
7. NaN.
8. Infinity.
9. Thiếu vector so với số input.
10. Model name không khớp embedding space.

Đây là lỗi JSON payload qua HTTP hợp lệ, không phải mọi lỗi framing/TLS hoặc mọi
loại vector corruption. Usage chỉ giữ số đo có thể đọc/xác thực; JSON hỏng hoặc
nonfinite có thể làm usage không đọc được, khi đó giữ null thay vì đoán.

## Giới hạn và lịch sử kiểm tra

Các stream cancellation có cap 1024 output tokens, timeout HTTP 30 s; quan sát
runner release tối đa 10 s. Concurrent step có deadline 25 s. Embedding batch
vẫn tuân thủ contract: tối đa 32 inputs, 16384 ký tự/input và 131072 ký tự/batch.
Runner có deadline tổng 1200 s, gồm core/lifecycle rerun với caps riêng đã ghi
trong [báo cáo lifecycle](ollama-r1-lifecycle.md).

Không bỏ qua các lượt chưa đạt:

- [Initial](../evals/runs/qwen3-r1-technical-initial.json): 24 PASS và một embedding
  probe thiếu bằng chứng cancel; graceful lúc đó mới kiểm signal/exit, chưa đủ
  process-tree và endpoint assertions của bản cuối.
- [Long-prefill thử nghiệm](../evals/runs/qwen3-r1-technical-long-prefill.json): input
  vượt runtime context, Ollama trả 400 trước runner start; runner dừng ở deadline
  chờ start. Không tính lượt này là embedding cancellation PASS.
- [Lượt verified trung gian](../evals/runs/qwen3-r1-technical-verified.json): embedding
  có prefill thật nhưng không có cancel ack; endpoint probe sau graceful gặp
  ConnectTimeout trên Windows. Đã giữ artifact và bổ sung xử lý connect deadline,
  kèm regression, rồi chạy lại đầy đủ.

Các artifact/log dưới `evals/runs/` được Git ignore. Mã kiểm thử không commit/push
hoặc tự tải model. Dữ liệu gửi model đều tổng hợp.

## Chạy lại

```powershell
uv run python -m apps.ollama_r1_technical --ollama-executable C:/Users/ADMIN/AppData/Local/Programs/Ollama/ollama.exe --output evals/runs/qwen3-r1-technical-recheck.json
```

Dùng output mới; không ghi đè evidence cũ. Exit 0 nghĩa mọi ca trong profile PASS;
exit 1 có thể là FAIL hoặc INCOMPLETE, cần đọc `terminal_error`, `counts` và từng
case. INCONCLUSIVE nghĩa đã thử nhưng chưa đủ bằng chứng; không đổi thành PASS.

R1 tổng thể còn các gate dataset/chất lượng/latency/cost, durable budgets và
production identity/sandbox/CI. Không dùng kết quả functional probes này để chấp
nhận chất lượng tiếng Việt hoặc RAG.

## Kết quả cuối

Run `c10605234fcc45e4aecdc6757481dd27`, thời điểm
`2026-12-21T05:23:33.804487+00:00`, Ollama 0.40.25 trên RTX 4060:
**25 PASS, 0 FAIL, 0 NOT_RUN, 0 INCONCLUSIVE**, exit 0. Gồm 12 ca core/lifecycle
được chạy lại và 13 ca kỹ thuật mới (10 payload faults + embedding + concurrent
cancel + graceful shutdown). Đây là nghiệm thu functional trong các scope sau:

| Nhóm | Kết quả cuối và giới hạn |
| --- | --- |
| Graceful shutdown | PASS: CTRL_BREAK qua console riêng, exit 0, toàn bộ cây PID đã thoát, endpoint không kết nối được, readiness false. Quan sát 4.516 s gồm cả kiểm tra process/endpoint; không phải latency signal đơn thuần |
| Embedding batch cancel | PASS cho **hủy phần batch còn lại**: cùng 16 inputs/52198 ký tự, control trả 16 vectors và 16 task đã start/release; khi client hủy sau start chỉ 1 task chạy, rồi release/idle; recovery trả 1024 chiều |
| Chat concurrent cancel | PASS: task 11 ở slot 1 và task 17 ở slot 0 hoạt động đồng thời; mỗi task có cancel/release tương ứng; hủy A không làm B dừng, B nhận thêm ít nhất 4 chunk trước khi hủy riêng |
| HTTP/vector payload faults | Cả 10 PASS qua HTTP thật và fault injection có nhãn; positive controls trước/sau vẫn trả vector hợp lệ |

Embedding vẫn **không có dòng `cancel task` cho prefill đang chạy**. Báo cáo giữ
`matching_runner_cancel_release=false` và `inflight_kernel_preemption=NOT_PROVEN`.
Kết quả PASS cuối dựa vào đối chứng *cùng request/batch*: bình thường cả 16 input
được thực thi; sau hủy không tiếp tục 15 input còn lại và runner trở về idle.
Prefill đã bắt đầu được phép drain tới điểm an toàn. Không đổi bằng chứng thiếu
ack thành tuyên bố GPU đã ngắt tức thì. Tiêu chí batch cancel này khác tiêu chí
ack trực tiếp của các lượt đầu và được kiểm bằng regression riêng, gồm không
chấp nhận trường hợp mọi input vẫn chạy, chưa có start, thiếu control hoặc chưa idle.

[Lượt cuối trước đối chứng](../evals/runs/qwen3-r1-technical-final.json) giữ
24 PASS, 1 INCONCLUSIVE đúng tiêu chí ack cũ. Không sửa hoặc xóa artifact này.

Evidence chính: [JSON cuối](../evals/runs/qwen3-r1-technical-batch-control.json),
SHA-256 `cc82d10bda5661a2513b37ecca72ddeb2fee72bec354d77dae6a9fa100598961`.
Source hashes của runner/console bridge khớp mã hiện tại. Log daemon cùng prefix
được giữ local; các daemon kiểm thử đã dừng. Daemon chính port 11434 vẫn PID 20296.

R1 tổng thể vẫn PARTIAL. Các giới hạn kỹ thuật chưa được nghiệm thu: ngắt tức thì
prefill/GPU kernel, native graceful drain khi còn request active, mixed chat/embed
concurrency hoặc tải nhiều hơn hai stream, HTTP framing/TLS faults. Trường
`open_gates` kế thừa core/lifecycle là các gate rộng; không diễn giải nó thành
những ca NOT_RUN trong profile 25 ca đã mô tả.

## Kiểm tra mã nguồn cuối

- `uv run ruff check .`: PASS.
- `uv run ruff format --check .`: PASS.
- `uv run mypy aegis apps`: PASS, 129 source files.
- `uv run pytest -q`: **3160 passed**, 91.98 s;
  [log local](../evals/runs/qwen3-r1-technical-batch-pytest.log).
- `git diff --check`: PASS.

Không có lệnh kiểm tra bắt buộc còn thiếu. Không commit/push hoặc chạy remote CI.
