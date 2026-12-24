# Staging: API + Ollama

Bộ triển khai này dành cho một máy Linux x86-64 riêng, dùng Docker Compose và
GitHub Actions runner trên chính máy đó. Chưa có máy staging riêng được provision.
[Lượt kiểm tra local Compose](local-compose-acceptance.md) đã chạy API + Ollama
trên GPU, smoke inference thật, rollback thủ công và tự rollback khi smoke lỗi.
API image chạy UID 10001, filesystem read-only. GitHub Actions deployment trên
runner staging riêng vẫn chưa chạy. Pipeline
chỉ chạy khi người vận hành chọn **Run workflow**, trên nhánh `main`.

API hiện là demo sinh văn bản chưa xác minh, chưa có production authentication.
Compose chỉ publish API tại `127.0.0.1:18000`; Ollama không publish cổng ra host.
Truy cập từ máy khác bằng SSH tunnel. Không mở public cổng API hoặc Ollama.
Smoke test là kiểm tra kỹ thuật, không phải nghiệm thu chất lượng nghiệp vụ.

## Thành phần và quyết định kiến trúc

- `Dockerfile`: build từ `uv.lock`, chỉ cài runtime dependencies, đóng gói wheel,
  chạy một Uvicorn worker bằng UID 10001. Runtime không chứa source checkout,
  uv, frontend, `.env` hoặc dev dependencies. Compose đặt filesystem API read-only.
- `compose.staging.yaml`: API + Ollama, volume model riêng theo release, log rotation.
  File `compose.staging.gpu.yaml` bổ sung một NVIDIA GPU; manifest `gpu: false`
  bỏ override đó để chạy CPU. CPU có thể không đáp ứng deadline model hiện tại.
- `apps/staging.py`: composition/operations trong `apps`; không thêm Docker,
  HTTP framework hoặc dependency hạ tầng vào `aegis`.
- Release manifest pin Git commit, API/Ollama image digest, generation/embedding
  model digest, embedding dimensions, cổng API và lựa chọn GPU. Model tag vẫn
  cần thiết cho Ollama nhưng nội dung tải về bắt buộc khớp digest đã duyệt.
- Mỗi release có Compose files, manifest và env không chứa secret được lưu
  trong state directory. Rollback dùng các file đã lưu, không dùng Compose của
  release mới. Giữ volume model riêng để thay đổi tag không ghi đè bản cũ.
- Đây là cập nhật tại chỗ, **có downtime**, kể cả lúc tải model. Chưa có blue/green,
  load balancer, migration dữ liệu hoặc rollback ứng dụng frontend.

Readiness hiện cần **cả generation và embedding model** cùng được warm-up và
giữ loaded. Ollama được đặt `OLLAMA_MAX_LOADED_MODELS=2`, `OLLAMA_NUM_PARALLEL=1`,
`OLLAMA_KEEP_ALIVE=-1`. Máy phải đủ RAM/VRAM cho cả hai model và context;
không có cam kết hiệu năng chỉ dựa trên kích thước model. Không thay đổi hợp đồng
warm-up hay nới lỏng kiểm tra chất lượng hiện có để deployment thành công.

## Chuẩn bị máy staging

1. Cài Git, `uv`, Docker Engine và Docker Compose v2 có hỗ trợ `up --wait`,
   `run --pull never` và GPU reservations. Kiểm tra bằng `docker compose version`
   và `docker info`. Pipeline build image cho `linux/amd64`.
2. Nếu dùng GPU, cài NVIDIA driver và
   [NVIDIA Container Toolkit theo hướng dẫn Ollama](https://docs.ollama.com/docker).
   Compose GPU reservation dùng cấu hình của
   [Docker Compose](https://docs.docker.com/compose/how-tos/gpu-support/).
3. Tạo user runner riêng. Cấp quyền dùng Docker và state directory cho user đó.
   Docker access có quyền rất cao trên host; chỉ gắn runner vào repo/workflow tin cậy.
   Ví dụ thay `aegis-runner` bằng user thực tế:

   ```bash
   sudo install -d -m 0700 -o aegis-runner -g aegis-runner /var/lib/aegis-staging
   ```

4. Trong GitHub **Settings → Actions → Runners**, đăng ký Linux x64 runner với
   label `aegis-staging`, chạy service bằng user đã chuẩn bị. Giới hạn runner
   group vào workflow/repository tin cậy; không dùng runner này cho pull request
   hoặc checkout mã từ fork. Xem
   [hướng dẫn runner của GitHub](https://docs.github.com/en/actions/how-tos/manage-runners/self-hosted-runners/add-runners).
5. Tạo GitHub Environment tên `staging`, giới hạn deployment branch là `main`.
   Nếu tổ chức yêu cầu reviewer, cấu hình tại Environment này. Không thêm bước
   bỏ qua các rule sẵn có. Runner chỉ chạy sau khi các rule đó được đáp ứng.
6. Cho phép workflow publish package GHCR và cấp repo quyền đọc package API
   nếu package thuộc phạm vi private. Workflow dùng `GITHUB_TOKEN` ngắn hạn,
   không yêu cầu PAT/SSH secret. Cần network tới GitHub, GHCR, Python package
   index và Ollama model registry. State directory nằm ngoài checkout của runner.

Không dùng state directory này cho project khác. Compose project name cố định
`aegis-staging`; mỗi Docker host chỉ chạy một stack được quản lý bằng bộ này.

## Chuẩn bị image và model pins

Chọn một Ollama image version đã kiểm tra, pull trên máy Linux rồi lấy digest:

```bash
# Thay bằng tag đã được bạn kiểm tra, không dùng nguyên placeholder.
export OLLAMA_TAG='ollama/ollama:<reviewed-version>'
docker pull "$OLLAMA_TAG"
docker image inspect "$OLLAMA_TAG" --format '{{index .RepoDigests 0}}'
```

Kết quả `ollama/ollama@sha256:...` là workflow input `ollama_image`.
Để xác định đầy đủ model digest, dùng Ollama inventory đã tin cậy, hoặc tạo
container chuẩn bị riêng (không dùng volume của một release đang chạy):

```bash
export OLLAMA_IMAGE='ollama/ollama@sha256:<full-reviewed-digest>'
docker run -d --name aegis-model-inventory \
  -p 127.0.0.1:11435:11434 -v aegis-model-inventory:/root/.ollama "$OLLAMA_IMAGE"
# Chờ `docker exec aegis-model-inventory ollama list` thành công trước khi pull.
docker exec aegis-model-inventory ollama pull qwen3:4b-instruct-2507-q4_K_M
docker exec aegis-model-inventory ollama pull qwen3-embedding:0.6b
curl --fail http://127.0.0.1:11435/api/tags
docker stop aegis-model-inventory
```

Lấy **64 ký tự hex đầy đủ** của trường `digest` theo đúng `name`, không lấy digest
rút gọn trong `ollama list`. Đây là
[hợp đồng inventory Ollama](https://docs.ollama.com/api/tags). Giữ generation
và embedding names có tag cụ thể. Xác nhận embedding dimensions đúng model.
Nếu registry đổi tag sau lúc duyệt, deploy sẽ thất bại khi digest không khớp;
không tự chấp nhận model mới. Container chuẩn bị trên chỉ tải model, chưa
chứng minh model chạy tốt trên phần cứng staging.

## Chạy pipeline

Sau khi thay đổi này được review và đưa lên `main`, vào **Actions → Staging
release → Run workflow**, chọn nhánh `main`, operation `deploy`, cung cấp
`ollama_image`, hai model digests, tên model và dimensions. `cpu` mặc định false.
API image và release ID được pipeline tạo tự động, không nhập tag tùy ý.

Luồng thực thi:

1. Runner GitHub-hosted chạy Ruff lint/format, mypy và pytest.
2. Build/push API image lên GHCR; chạy test trên đúng image digest để kiểm tra
   packaging, UID không phải root, filesystem read-only và `/health`. Lúc này
   chưa có model server nên `/ready` phải trả 503.
3. Tạo validated `release.json`; lưu artifact `staging-release` trong 90 ngày.
4. Runner staging lấy release, lưu snapshot Compose/env/manifest, kiểm tra Compose
   và pull các image đã pin trước khi thay đổi stack. Lỗi preflight không dừng API cũ.
5. Ghi `pending` journal, dừng API, chạy Ollama với volume của release mới,
   pull cả hai model (mỗi pull tối đa 30 phút) và kiểm tra digest. API runtime
   không tự pull; việc tải model chỉ thuộc deployment orchestration.
6. Chạy API, chờ liveness rồi smoke qua **cổng được publish trên host**: `/health`
   phải có đúng release ID; `/ready` phải qua warm-up thật; `POST /ask` phải trả
   câu trả lời không trắng, đúng provider/model và nhãn `unverified`. Không chấm
   nội dung dựa trên chuỗi model phải trả nguyên văn. Kiểm tra lại model digests
   sau smoke trước khi lưu release thành `current`.
7. Nếu deployment lỗi, khôi phục `current` trước đó, kiểm tra lại digests và smoke.
   Dù rollback thành công, workflow vẫn **failed** để không báo release lỗi là pass.
   Nếu release đầu tiên lỗi, dừng stack nhưng giữ volume để điều tra.

Readiness/generation smoke có ngân sách mặc định 480 giây, generation một lần
tối đa 95 giây ở HTTP client (API có deadline riêng 90 giây). Smoke không xuất
câu trả lời hoặc dữ liệu prompt vào CI log. State sau mỗi run được upload thành
artifact để review, kể cả khi job thất bại.

Truy cập thử bằng tunnel, thay SSH host/user thực tế:

```bash
ssh -L 18000:127.0.0.1:18000 aegis-runner@staging-host
# Mở http://127.0.0.1:18000/demo trên máy của bạn.
```

## Deploy thủ công từ manifest

`infra/staging/release.example.json` là template có placeholder **cố ý không hợp lệ**.
Không có image/model digest hoặc kết quả benchmark giả. Có thể tạo manifest bằng
CLI (các biến dưới đây phải chứa giá trị thực đã review):

```bash
uv sync --locked --no-dev
uv run python -m apps.staging manifest \
  --release-id "$RELEASE_ID" --git-commit "$GIT_COMMIT" \
  --api-image "$API_IMAGE" --ollama-image "$OLLAMA_IMAGE" \
  --generation-model "$GENERATION_MODEL" --generation-digest "$GENERATION_DIGEST" \
  --embedding-model "$EMBEDDING_MODEL" --embedding-digest "$EMBEDDING_DIGEST" \
  --embedding-dimensions 1024 --output release.json
uv run python -m apps.staging deploy \
  --state-dir /var/lib/aegis-staging --release release.json
```

Thêm `--cpu` vào lệnh `manifest` để bỏ yêu cầu NVIDIA GPU. Không chạy Compose
trực tiếp để deploy nếu muốn giữ journal, smoke và rollback. Release ID phải
duy nhất; không ghi đè snapshot cũ, kể cả release từng thất bại.

## Rollback và khôi phục sau gián đoạn

Trong workflow chọn operation `rollback`; không cần nhập image/digests.
Hoặc trên host, từ checkout tin cậy đã cài dependencies:

```bash
uv run python -m apps.staging rollback --state-dir /var/lib/aegis-staging
```

Khi không có pending, rollback về `previous` và chỉ đổi current/previous sau khi
kiểm tra thành công. Khi có pending, lệnh khôi phục `current` cuối cùng được
nghiệm thu; nếu chưa từng có current, dừng stack triển khai dở. Rollback không
pull lại model tag hay image, dùng image cache và volume cũ. Không chạy image
prune/volume prune trên host này; không xóa current/previous release snapshots.
Volume riêng làm tăng dung lượng đĩa; retention/cleanup tự động chưa được triển khai.

`state.json` được ghi qua temporary file rồi atomic replace. Lock độc quyền và
GitHub concurrency ngăn hai deployment cùng lúc. Khi process bị kill hoặc host
mất điện, lock có thể còn; không tự xóa lock hoặc suy ra deployment đã hoàn tất.
Người vận hành phải kiểm tra PID trong `deploy.lock`, workflow và Docker processes;
sau khi xác nhận không có deployment/Compose command nào còn chạy, mới gỡ lock
đó và chạy `rollback`. Không retry deploy mới khi journal vẫn pending.

Nếu rollback cũng lỗi, journal giữ `pending`, job fail và cố dừng API. Nếu Docker
daemon mất kết nối thì không thể đảm bảo việc dừng; operator phải kiểm tra host.
Sửa nguyên nhân rồi chạy lại rollback; không chỉnh state để giả lập thành công.
Nếu toàn bộ runner/host bị mất, cần khôi phục state directory, images và model
volumes từ backup của người vận hành; pipeline này chưa quản lý disaster recovery.

## Kiểm tra và giới hạn nghiệm thu

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy aegis apps
uv run pytest -q
```

Unit tests dùng fake command runner/HTTP transport để kiểm tra rollback, lỗi pull,
digest mismatch, lock, journal và smoke failure. Compose integration tests render
cả CPU/GPU profile bằng Docker CLI, không cần daemon. Test image thật cần daemon:

```bash
docker build -t aegis-api:check .
STAGING_TEST_IMAGE=aegis-api:check uv run pytest -q tests/integration/test_staging_image.py
```

CI có job `container` chạy build/image test trên GitHub-hosted Linux. Khi chưa
đặt `STAGING_TEST_IMAGE`, test này được skip rõ ràng. Live Ollama/GPU và failure
drill trên Docker Desktop local đã có [evidence riêng](local-compose-acceptance.md).
Registry credentials cho GHCR, GitHub environment, runner provisioning và deploy
trên máy staging riêng vẫn cần được xác minh sau khi có hạ tầng. Các test offline
không đóng các gate đó.
