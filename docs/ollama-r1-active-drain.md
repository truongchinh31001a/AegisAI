# R1 — Active-request drain và giới hạn GPU kernel preemption

## Kết quả

Đã triển khai **admission/drain ở lớp Aegis** và chạy thật trên Ollama 0.40.25,
RTX 4060, hai model Qwen3. Bộ technical/core/lifecycle cũ chạy lại đạt **25 PASS**;
probe active drain mới đạt **1 PASS**. Hai capability native giữ **UNSUPPORTED**,
không tính thành PASS. R1 tổng thể vẫn PARTIAL, profile tổng hợp INCOMPLETE.

| Mục | Kết quả thực tế |
| --- | --- |
| Aegis graceful drain với request active | PASS: khi hai task ở hai slot đang chạy, đóng admission; hai request generation/embedding đến sau bị từ chối trước HTTP; hai request gốc hoàn tất; active count về 0 rồi mới signal dừng daemon; exit 0 và cây tiến trình thoát hết |
| Gửi signal trực tiếp Ollama khi stream active | UNSUPPORTED trong profile kiểm tra: sau 4 chunk, CTRL_BREAK làm stream kết thúc với RemoteProtocolError, không nhận done bình thường; daemon vẫn exit 0. Exit 0 không đồng nghĩa request đã drain |
| Ngắt một CUDA kernel đang chạy theo request | UNSUPPORTED ở interface/backend hiện tại: không có quyền điều khiển hoặc attestation kernel theo request qua native HTTP adapters. Không có phép đo mid-kernel abort để nghiệm thu |

Ở probe drain, task 8/slot 0 và task 9/slot 1 đều active khi đóng admission.
Cả hai completion trả về hợp lệ, lần lượt đo 535 và 532 output tokens. Các request
đến sau không được gửi tới Ollama; readiness của gate false trong lúc drain.
Sau khi nhận đủ hai kết quả, `active_before_signal=0`, console signal dừng daemon
với exit 0 và không cần forced stop để đạt ca này.

Đây là kết quả functional của một profile có giới hạn, không phải p95 shutdown
latency, stress benchmark hoặc bằng chứng hỗ trợ mọi phiên bản/backend.

## Thay đổi kiến trúc

`apps/ollama_drain.py` cung cấp `RequestDrain`, wrappers generation/embedding và
`drain_scope`. Condition bảo đảm việc đóng admission và nhận lease là atomic
trong cùng event loop. Request đã nhận lease được chờ hoàn tất; request mới nhận
safe `PROVIDER_UNAVAILABLE` trước khi tạo network operation. `is_ready()` kiểm
lại admission sau metadata await để không báo ready khi drain bắt đầu giữa chừng.

`apps/llm.py` bọc **bên ngoài** RetryingLLMProvider, nên lease bao trùm toàn bộ
logical generation, kể cả retry backoff. Context composition embedding cũng
drain trước khi đóng HTTP client. Native adapter classes vẫn single-attempt và
giữ local contract validation. Fake/OpenAI không bị đổi hành vi.

```text
admission mở → request active
shutdown → admission đóng / gate readiness false
         → chờ các lease active hoàn tất
         → đóng HTTP client / gửi signal dừng daemon do ứng dụng sở hữu
```

`OLLAMA_DRAIN_TIMEOUT_SECONDS=30` là mặc định, hợp lệ >0 và <=180 s. Deadline
hết hạn là typed TIMEOUT và không được ghi nhận là graceful success. Admission
vẫn đóng; context owner dùng `abort()` để hủy các client tasks còn lại và đóng
tài nguyên. Abort không cam kết GPU compute dừng giữa kernel. Probe live dùng
drain deadline 60 s, HTTP 60 s, cap 1024 output tokens cho mỗi request active.

Gate áp dụng cho những caller dùng wrappers/context composition của Aegis.
Caller HTTP gửi thẳng tới daemon bỏ qua gate; cần đóng admission và drain trước
khi gửi signal cho daemon. Probe readiness ở đây là `gate.is_ready(runtime.is_ready)`;
không thêm route generation không có authorization vào API và không giả định
endpoint `/ready` cũ tự quản lý các caller đi thẳng Ollama. API hiện vẫn chỉ có
liveness/readiness, không có public inference route.

## Vì sao kernel preemption chưa được nghiệm thu

Native HTTP [chat](https://docs.ollama.com/api/chat) và
[embedding](https://docs.ollama.com/api/embed) không trao CUDA context/kernel
handle hoặc một primitive abort kernel theo request cho Aegis. Context GPU thuộc
runner Ollama, không thuộc Python HTTP client. Trong kiến trúc đang kiểm tra,
không thể thêm khả năng ngắt một kernel đang chạy chỉ bằng thay timeout hoặc
đóng socket.

Theo [CUDA Stream Management](https://docs.nvidia.com/cuda/cuda-runtime-api/cuda_runtime_api/group__CUDART__STREAM.html),
destroy stream không có nghĩa abort công việc đang thực thi: tài nguyên chỉ được
giải phóng sau khi công việc trong stream hoàn tất. Điều này không phủ nhận khả
năng scheduling/preemption của phần cứng hoặc OS; nó giới hạn điều có thể kết luận
từ các thao tác đang dùng.

Row kernel trong JSON là **capability assessment của exposed backend**, không
phải một thí nghiệm đã phóng kernel rồi ngắt giữa chừng. Không dùng process kill,
runner idle, mức GPU thấp hoặc stream disconnect để nâng row này thành PASS.
Không reset GPU toàn máy hoặc sửa driver. Nghiệm thu yêu cầu backend có cơ chế
cancellation/control phù hợp và tracing liên kết request với kernel; phần đó chưa
có trong repository/native HTTP interface hiện tại.

## Evidence và chạy lại

- [Tổng hợp](../evals/runs/qwen3-r1-active-drain-summary.json): **26 functional PASS,
  0 functional FAIL, 2 UNSUPPORTED** trong hai profile, tổng thể INCOMPLETE.
- [Active shutdown JSON](../evals/runs/qwen3-r1-active-shutdown-final.json): giữ
  đối chứng native signal, drain gate và kernel capability assessment.
- [R1 technical/core/lifecycle chạy lại](../evals/runs/qwen3-r1-after-active-drain.json):
  25 PASS, không FAIL/NOT_RUN/INCONCLUSIVE.
- [Probe đầu](../evals/runs/qwen3-r1-active-shutdown-initial.json) giữ nguyên;
  probe cuối bổ sung readiness race guard và trạng thái exit INCOMPLETE rõ ràng.

Artifacts và logs local được Git ignore. Tổng hợp giữ checksum từng artifact và
source hashes. Daemon kiểm thử do runner sở hữu đều được dừng; daemon chính port
11434 không bị stop/restart trong các probe này.

```powershell
uv run python -m apps.ollama_r1_shutdown --ollama-executable C:/Users/ADMIN/AppData/Local/Programs/Ollama/ollama.exe --output evals/runs/qwen3-r1-active-shutdown-recheck.json
uv run python -m apps.ollama_r1_technical --ollama-executable C:/Users/ADMIN/AppData/Local/Programs/Ollama/ollama.exe --output evals/runs/qwen3-r1-after-drain-recheck.json
```

Dùng output mới. Shutdown runner trả Python exit 2 cho INCOMPLETE/UNSUPPORTED,
exit 1 cho lỗi probe hoặc FAIL, exit 0 khi toàn bộ scope PASS. Shell có thể chuẩn
hóa nonzero exit; đọc `executed_status`, `terminal_error` và từng case trong JSON.

## Kiểm tra mã nguồn

- `uv run ruff check .`: PASS.
- `uv run ruff format --check .`: PASS.
- `uv run mypy aegis apps`: PASS, 131 source files.
- `uv run pytest -q`: **3178 passed**, 92.27 s;
  [log local](../evals/runs/qwen3-r1-active-drain-pytest.log).
- `git diff --check`: PASS.

Regression phủ admission, late rejection không dispatch, chờ active work, deadline
không giả success, abort/caller cancellation/error cleanup, readiness race, và
composition context giữ HTTP client sống tới khi call hoàn tất. Không có lệnh
kiểm tra bắt buộc còn thiếu. Không commit/push hoặc chạy remote CI.
