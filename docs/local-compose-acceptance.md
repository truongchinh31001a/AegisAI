# Local Compose: smoke và rollback thật

Ngày chạy: **2026-12-24 UTC**. Source commit:
`be68148ffead778445c6aed10298941c93f6aabc`.

Đã chạy API và Ollama bằng Docker Compose trên máy local, hoàn thành smoke
inference thật, rollback thủ công và tự rollback sau khi smoke từ chối release.
Không sửa application code, không nới readiness/model pin và không dùng fake
provider cho các lượt kiểm tra này.

## Môi trường và pins

- Windows, Docker Desktop 4.40.0, Linux Engine 28.0.4 trên WSL2.
- NVIDIA GeForce RTX 4060, 8 GB VRAM; GPU được cấp cho service Ollama.
- Ollama 0.40.13, image
  `ollama/ollama@sha256:b2f0122c476bc9fe7ce679d8bb4bd555351e25e2554eefb156f61cb0a89cf429`.
- Generation: `qwen3:4b-instruct-2507-q4_K_M`, digest
  `0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0`.
- Embedding: `qwen3-embedding:0.6b`, digest
  `ac6da0dfba84a81fdbfbaf330198c33cd77c4cdfc53e8bc50eb581914a15621d`, 1024 chiều.
- Registry nội bộ: `127.0.0.1:15000`, chỉ dùng để push/pull image pin trong lượt
  thử local; không publish image lên registry bên ngoài.

Model được sao chép từ kho Ollama native qua bind mount read-only vào volume mới,
sau đó `ollama pull` xác nhận nội dung và lấy digest từ `/api/tags`. Hash hai
manifest native được kiểm tra không đổi sau toàn bộ lượt chạy. Các container
và volume của dự án khác được giữ nguyên.

Release A: `local-20261224-060713-a`, API image:

```text
localhost:15000/aegis-api@sha256:01af0713427aab2c243a75638bd23ff18f7297be79051f47f18086882a0b2089
```

Release B: `local-20261224-060713-b`, API image:

```text
localhost:15000/aegis-api@sha256:8c507858e16cebc3fc183ef487125f9e183aed6d2dfeabc0f66d7283f0406c5f
```

Hai image dùng cùng source commit; B thêm label để tạo image configuration/digest
khác. Mỗi release dùng volume model riêng. Việc chuyển release vì vậy kiểm tra
được lựa chọn image và volume thực tế, cùng warm-up và inference sau khi recreate.

## Kết quả thực thi

Các lệnh deploy, rollback và smoke đều gọi trực tiếp `python -m apps.staging`.
Harness chỉ chuẩn bị tài nguyên, gọi subprocess thật và kiểm tra evidence.

| Trường hợp | CLI exit | Kết quả quan sát |
| --- | --- | --- |
| Deploy A | 0 | `/health` đúng release ID; `/ready` qua warm-up; `/ask` hợp lệ; current=A |
| Deploy B | 0 | Chạy image B và volume B; smoke đạt; current=B, previous=A |
| Rollback thủ công B → A | 0 | Image A được khôi phục; model warm-up/inference đạt; current=A, previous=B |
| Deploy release có cấu hình sai | 1, đúng dự kiến | Smoke từ chối version sai; tự khôi phục A; current/previous giữ nguyên, pending=null |
| Smoke và gọi `/ask` sau phục hồi | 0 | API ready, trả `Xin chào!`, provider=ollama, đúng model và nhãn unverified |

Fault injection nằm trong bản sao Compose của release
`local-20261224-060713-bad`: đổi `APP_VERSION` thành
`injected-smoke-failure`. Container vẫn qua liveness nhưng `/health` không khớp
manifest, nên smoke thất bại. HTTP observer đã thấy version lỗi rồi thấy version
A trở lại. CLI deploy vẫn báo failed sau khi rollback thành công.

Không chỉnh `state.json`, không gọi rollback thủ công để cứu ca tự rollback,
và không thay smoke check bằng callback giả. Volume của release lỗi đã được xóa
sau khi kiểm tra nó không còn được container nào sử dụng; manifests/logs vẫn giữ.

## Trạng thái để lại

- API: [http://127.0.0.1:18000/demo](http://127.0.0.1:18000/demo).
- `/health`: 200, version=`local-20261224-060713-a`.
- `/ready`: 200, status=`ready`.
- `current=A`, `previous=B`, `pending=null`; không còn deployment lock.
- Image API A, UID `10001:10001`, filesystem read-only.
- Volume active: `aegis-staging-models-local-20261224-060713-a`.
- Ollama không publish cổng ra host. Cả hai model được `/api/ps` xác nhận đúng
  digest, `size_vram == size`; CLI báo 100% GPU. Generation context là 8192.

API, Ollama và registry được để chạy để tiếp tục dùng thử. Hai volume A/B được
giữ cho rollback; model đang resident sử dụng GPU memory. Khi dùng xong có thể dừng:

```powershell
docker stop aegis-staging-api-1 aegis-staging-ollama-1 aegis-local-registry
```

## Evidence và lệnh kiểm tra lại

Evidence local, Git-ignored: [summary.json](../.staging/compose-local-live/summary.json).
Thư mục `.staging/compose-local-live/` giữ release manifests, bản sao Compose,
journal, kết quả từng case, stdout/stderr và scripts chuẩn bị/chạy thử. Retain
thư mục đó cùng Docker images/volumes nếu cần tái kiểm tra trên máy này.

```powershell
uv run python -m apps.staging smoke --release .staging/compose-local-live/release-a.json
uv run python -m apps.staging rollback --state-dir .staging/compose-local-live/state
```

Lệnh rollback trên sẽ chuyển A → B khi đang ở trạng thái cuối báo cáo; mỗi lần
rollback thành công sẽ đổi current/previous. Không chạy đồng thời với deploy.

Các kiểm tra repository đã chạy và đạt:

```text
uv run ruff check .
uv run ruff format --check .
uv run mypy aegis apps
uv run pytest -q                 # 3451 passed, 1 skipped
```

Test image opt-in trong pytest mặc định được skip khi không đặt
`STAGING_TEST_IMAGE`; các ca live Compose ở báo cáo này đã chạy riêng như bảng trên.
Phạm vi nghiệm thu là vận hành local và recovery. GitHub Actions deployment trên
runner staging riêng, held-out/business quality và production security vẫn có
gate riêng; lượt chạy này chưa nghiệm thu các phạm vi đó.
