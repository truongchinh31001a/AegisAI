# Pilot vLLM trên RTX 4060 8GB, Ollama dự phòng và embedding

Đánh giá bổ sung trên 38 câu nghiệp vụ tiếng Việt, cùng context và ba lượt mỗi
backend: [so sánh chất lượng và hiệu năng](local-model-business-comparison.md).
Các số 20 PASS bên dưới là kiểm tra kỹ thuật, không phải điểm chất lượng mô hình.
Phép đo cục bộ đã chạy lại thành công ở [lượt 03](local-model-business-comparison-results-03.md);
quyết định vẫn giữ Ollama mặc định vì quality/SLO/production gates còn mở.

## Cấu hình đã triển khai

Pilot chạy trong WSL2 **Ubuntu 24.04**, Python 3.12.3, vLLM **0.35.0**,
PyTorch **2.14.0+cu130**. CUDA nhận NVIDIA RTX 4060, SM 8.9, driver Windows
617.14. Môi trường nằm riêng tại `/home/truongchinh/.local/share/aegis-vllm-pilot`;
không cài vLLM/PyTorch vào virtualenv Windows hoặc đổi `uv.lock` của dự án.

| Vai trò | Model/backend |
| --- | --- |
| Pilot generation | `warshanks/Qwen3-4B-Instruct-2507-AWQ`, served alias `aegis-qwen3-4b` |
| Embedding giữ nguyên | Ollama `qwen3-embedding:0.6b`, Q8_0, 1024 chiều |
| Dự phòng generation | Ollama `qwen3:4b-instruct-2507-q4_K_M` |

Tên AWQ của checkpoint pilot dùng format **compressed-tensors, pack-quantized,
4-bit, group size 128** theo config thực tải về. Không coi nó là cùng file/digest
với GGUF Q4_K_M của Ollama. Model revision đã pin:
`c7ed0ddc62690ad8a439ad4068ed0849a9a8c517`.

Weights `model.safetensors`: 3,443,975,440 bytes; SHA-256 thực đọc từ file khớp
LFS manifest: `0c5e11afaecea4ec869f6e3ced49fd00aa3ff0bed8f67303f3a9dacef1d678b2`.
Model loader ghi khoảng **3.28 GiB** cho weights. Đây là số đo loader, không phải
peak VRAM toàn tiến trình hoặc toàn GPU.

Embedding digest vẫn là
`ac6da0dfba84a81fdbfbaf330198c33cd77c4cdfc53e8bc50eb581914a15621d`.
Không đổi embedding space, không re-embed hoặc sửa index hiện có.

Service chỉ bind **127.0.0.1:18080** trong WSL, được truy cập qua localhost từ
Windows. API key sinh ngẫu nhiên, lưu riêng trong WSL file `api-key` mode 0600;
không có key trong Git, command arguments hoặc báo cáo. Request không có key tới
`/v1/models` đã bị từ chối 401. Không bật dev-mode hoặc scale-out endpoints.

Profile:

```text
--gpu-memory-utilization 0.50
--max-model-len 2048
--max-num-seqs 2
--max-num-batched-tokens 512
--enforce-eager
--api-server-count 1
--shutdown-timeout 60
--enable-request-id-headers
--enable-log-requests --max-log-len 0
```

`gpu-memory-utilization` là tham số lập kế hoạch bộ nhớ của vLLM, không phải quota
cứng của driver/OS. Dùng số đo thực để đánh giá tổng GPU, không suy ra tổng sử dụng
chỉ từ giá trị 0.50.

Giới hạn log giữ request-ID phục vụ cancellation proof, cắt nội dung prompt/token.
Loader ghi KV capacity khoảng 2560 tokens, concurrency 1.25x với request dài đầy
2048 tokens. Vì vậy `max-num-seqs=2` không có nghĩa hai request đều dùng đầy 2048
tokens mà không phải chờ/preempt. Probe kiểm hai request ngắn đồng thời; chưa phải
stress/throughput/RAG quality benchmark.

## Thay đổi trong Aegis

- `apps/adapters/vllm.py`: native `/v1/chat/completions` qua HTTPX, single attempt,
  không cloud SDK. Kiểm model/finish reason/choices/tool calls và usage; structured
  output gửi JSON Schema rồi vẫn kiểm lại canonical contract tại local.
- `LLM_PROVIDER=vllm` là lựa chọn tường minh; dùng `LLM_MODEL=aegis-qwen3-4b`,
  `VLLM_BASE_URL` loopback và `VLLM_API_KEY` SecretStr. Root composition vẫn có
  admission/drain. **Defaults vẫn Ollama**, không tự promote pilot.
- Không tự replay sang Ollama khi vLLM timeout, forbidden hoặc malformed response.
  Dự phòng là chuyển cấu hình có chủ đích sau khi dừng pilot và thu hồi VRAM.
- API Aegis hiện chỉ có liveness/readiness Ollama; pilot generation được gọi qua
  provider composition/CLI. Không thêm unauthenticated public inference route.

## Vận hành và rollback

Điều khiển bằng script WSL chỉ signal PID do pilot đã tạo, đối chiếu start ticks
trong `/proc` để tránh PID reuse. SIGTERM gửi **chỉ tới API-server owner**, không
gửi đồng thời vào engine workers vì như vậy sẽ phá native drain. Có deadline
75 s; hết hạn không tự nâng forced kill thành graceful PASS.

```powershell
wsl -d Ubuntu-24.04 -- python3 /mnt/f/code/AEGIS_AI/apps/vllm_wsl_service.py status
wsl -d Ubuntu-24.04 -- python3 /mnt/f/code/AEGIS_AI/apps/vllm_wsl_service.py start
wsl -d Ubuntu-24.04 -- python3 /mnt/f/code/AEGIS_AI/apps/vllm_wsl_service.py stop
```

`start` từ chối nếu pilot còn chạy. `stop` là graceful SIGTERM. `kill` là thao tác
forced cleanup tường minh, chỉ cho owned process group; không tính vào nghiệm thu.

Gọi pilot qua CLI mà không đổi `.env` mặc định hoặc in secret:

```powershell
$savedPilotKey = [Environment]::GetEnvironmentVariable('VLLM_API_KEY', 'Process')
try {
    $env:VLLM_API_KEY = (Get-Content -Raw '\\wsl.localhost\Ubuntu-24.04\home\truongchinh\.local\share\aegis-vllm-pilot\api-key').Trim()
    uv run --env-file infra/vllm-pilot.env.example python -m apps.llm --prompt "Tra loi ngan gon bang tieng Viet: RAG la gi?" --max-output-tokens 128
} finally {
    [Environment]::SetEnvironmentVariable('VLLM_API_KEY', $savedPilotKey, 'Process')
}
```

Phương án dự phòng: dừng vLLM trước, gọi CLI mặc định Ollama; không chủ động giữ
cả hai chat models resident trên GPU 8GB. Cặp Ollama chat + embedding vẫn cài sẵn.
Probe đã thực hiện switch này thật, gọi chat Ollama thành công, unload riêng chat
dự phòng rồi khởi động lại vLLM. Không restart daemon Ollama chính hoặc sửa User
environment. Dùng `start` để phục hồi pilot sau reboot/WSL shutdown; chưa đăng ký
autostart hệ thống.

## Môi trường và tái lập

Lần khởi động đầu thiếu C compiler cho Triton; đã cài `build-essential` và
`python3-dev` trong WSL rồi chạy lại. Không sửa NVIDIA driver. Môi trường vLLM dùng
CUDA 13.0 từ wheels, độc lập với CUDA toolkit 12.1 có sẵn trên Windows.
FlashInfer không có cubin/toolkit build phù hợp nên bị disable; backend đã chạy
thực với những kernels được runtime lựa chọn. Không giả định đã benchmark FlashInfer.

Snapshot package Linux đã test nằm trong `infra/vllm-pilot-requirements.txt`;
không cài file này vào Windows project environment. `uv` bootstrap 0.9.5 đã kiểm
checksum archive. Model snapshot, package inventory và weight verification nằm
trong thư mục pilot WSL. Source model được pin revision và không bật remote code.

## Nghiệm thu R1

Runner:

```powershell
uv run python -m apps.vllm_live --state-dir //wsl.localhost/Ubuntu-24.04/home/truongchinh/.local/share/aegis-vllm-pilot --output evals/runs/vllm-pilot-recheck.json
```

Dùng output mới. Suite có deadline 900 s; stream probes 100 s, request 90 s,
restart readiness 180 s. Mỗi fault proxy giới hạn 16 requests. Sampler 0.5 s,
tối đa 1800 samples; số đo gồm desktop/ứng dụng khác và không bảo đảm bắt được
peak giữa hai samples. Payload lỗi được gắn nhãn LIVE_HTTP_FAULT_INJECTION,
không nói model tự sinh các lỗi đó. Client timeout cực ngắn chỉ kiểm client
boundary, không chứng minh compute/kernel phía server đã dừng.

Ma trận pilot gồm 20 ca:

- Generation text và typed STOP qua vLLM thật.
- Embedding batch/order/single-reference 1024 chiều, digest pin cũ, đồng thời gọi
  generation khi embedding resident; vector deltas trong tolerance 1e-4.
- Missing model và client timeout riêng cho generation/embedding.
- VLLM malformed JSON qua HTTP proxy và 9 vector/embedding faults trên Ollama.
- Cancellation hai stream: metric running=2 trước hủy, A có abort ID đúng, B nhận
  thêm nội dung; hủy B rồi running=0 và KV cache usage=0.
- SIGTERM trong khi hai request active: cả hai finish_reason=stop, owner thoát,
  không dùng Aegis admission gate/forced stop để đạt native drain; restart và
  inference thành công.
- Chuyển dự phòng sang Ollama tường minh, gọi thật và phục hồi pilot.

Các artifact trong `evals/runs/` được Git ignore. Giữ riêng lượt đầu FAIL do lỗi
chuyển Windows path sang WSL; đó là lỗi controller, không phải bằng chứng native
drain thất bại. Lượt verified sửa path separator và đạt 20 PASS. Probe cuối bổ
sung KV-cache assertion và giới hạn nội dung log, rồi chạy lại toàn bộ.

R1 tổng thể vẫn PARTIAL: chưa nghiệm thu quality/120-case held-out dataset,
latency/cost thresholds, production identity/sandbox hoặc kernel preemption.
Native request cancellation và native drain không phải ngắt tùy ý giữa một GPU
kernel; capability đó vẫn UNSUPPORTED.

## Kết quả cuối và trạng thái để sử dụng

[R1 cuối](../evals/runs/vllm-pilot-r1-final.json): **20 PASS, 0 FAIL**,
SHA-256 `0099f2151accf57e049332b1034f382a022069b9971dc40ec8f24b8972f11072`.
[Deployment inventory](../evals/runs/vllm-pilot-deployment.json) ghi health 200,
unauthenticated models 401, weights checksum match và source hash match.

- **Native graceful drain:** metric running=2 lúc SIGTERM; cả hai stream nhận
  finish_reason=stop. Không dùng Aegis gate hoặc forced kill. Case 47.297 s gồm
  cả restart/cold readiness/inference, không phải riêng thời gian drain.
- **Cancellation:** A và B có abort log khớp request ID riêng; B tiếp tục khi A
  bị hủy; sau cùng scheduler running=0 và KV-cache usage=0.
- **Embedding:** digest/model không đổi, 1024 chiều; các vector deltas batch,
  reverse và single-reference đều 0.0 trên fixtures kiểm tra.
- **Dự phòng:** stop vLLM, gọi Ollama chat thật, unload riêng chat rồi restore
  pilot thành công; Ollama daemon chính vẫn PID 20296, không restart.
- **VRAM:** 211 samples trong lượt cuối; cao nhất quan sát **6425 MiB** sử dụng,
  thấp nhất **1532 MiB** còn trống trên tổng 8188 MiB. Các số này gồm desktop và
  ứng dụng khác; không gán toàn bộ cho riêng vLLM. Lượt đầu từng có headroom chỉ
  282 MiB, vì vậy không dùng snapshot để bảo đảm mọi tải tương lai.
- **End state:** vLLM service active, `/health` 200; Ollama embedding resident
  với `size_vram=1220458577`. Chat dự phòng được unload, weights vẫn cài sẵn.
  Secret chỉ nằm ở WSL, process profile hiện có `--max-log-len 0`.

[CLI smoke](../evals/runs/vllm-pilot-cli.json) đã gọi đúng provider vLLM qua
`apps.llm` với opt-in env example, trả AEGIS_LIVE_OK; credential không có trong
stdout/stderr. Mặc định Settings vẫn chọn Ollama. Pilot chưa được promote thành
backend mặc định hoặc deployment production.

## Kiểm tra mã nguồn

- `uv run ruff check .`: PASS.
- `uv run ruff format --check .`: PASS.
- `uv run mypy aegis apps`: PASS, 134 source files.
- `uv run pytest -q`: **3214 passed**, 108.73 s;
  [log local](../evals/runs/vllm-pilot-pytest.log).
- `git diff --check`: PASS.

Regression mới phủ wire schema, usage khi output bị reject, status mapping,
timeout/cancel, local origin validation, secret redaction, PID reuse/zombie guard,
metrics thiếu không được coi là 0, authenticated fault proxy và không implicit
fallback/replay. Không có lệnh kiểm tra bắt buộc còn thiếu. Không commit/push hoặc
chạy remote CI.
