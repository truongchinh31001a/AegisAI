# AegisAI frontend

Giao diện tiếng Việt dùng Next.js App Router, React và TypeScript. Đây là client
cho demo Ollama hiện có, không mở thêm khả năng RAG, BNPL, agent hoặc xác minh.

## Chạy cục bộ

Yêu cầu Node.js 22.13+ và npm. Tại repository root, chạy backend theo
[hướng dẫn demo](../../docs/product-demo.md), giữ Ollama và các model đã cấu hình:

```powershell
uv run uvicorn apps.api.main:app --host 127.0.0.1 --port 8000
```

Trong terminal khác:

```powershell
cd apps/web
npm ci
Copy-Item .env.example .env.local
npm run dev
```

Mở [http://127.0.0.1:3000](http://127.0.0.1:3000). Nếu giữ backend ở cổng 8000,
không bắt buộc tạo `.env.local`. `AEGIS_API_URL` là origin của backend, chỉ dùng
phía server; không có prefix `NEXT_PUBLIC_`. Giá trị phải là HTTP(S) origin,
không kèm credentials, path, query hoặc fragment.

Hai tiến trình cần chạy đồng thời. Frontend vẫn hiển thị khi API hoặc Ollama
chưa chạy; nút gửi chỉ mở khi `/ready` xác nhận `ready`. API warm-up yêu cầu cả
generation và embedding theo cấu hình hiện tại. Khi backend báo `failed`, kiểm
tra Ollama đang hoạt động. API tự retry có backoff và warm-up lại; không cần
khởi động lại API khi daemon trở lại hoặc model bị evict. Frontend không tự tải
model hoặc đổi cấu hình.

Chạy bản production build cục bộ:

```powershell
npm run build
npm run start
```

`dev` và `start` bind `127.0.0.1`. Chỉ dùng demo cục bộ với dữ liệu thử nghiệm
không nhạy cảm: backend hiện chưa có production identity/authentication. Không
public frontend proxy ra mạng vì nó mở đường gọi API backend.

## Các trang và hành vi

- `/`: hỏi đáp, gợi ý điền câu hỏi, sao chép câu trả lời, hủy chờ, thử lại rõ ràng.
- `/demo`: cùng trợ lý và proxy thật như `/`, dùng để kiểm tra trọn luồng demo.
- `/system`: trạng thái thực từ `/health` và `/ready`, kiểm tra lại thủ công.
- `/guide`: hướng dẫn, phím tắt và phạm vi demo.

Mỗi lần gửi chỉ có `{question}`; không gửi lịch sử, model, tenant hoặc credentials.
Giới hạn 1–4.000 Unicode code points sau trim, giống endpoint Python. Mỗi câu là
độc lập; danh sách câu hỏi chỉ ở React memory, mất khi rời trang, reload hoặc chọn
“Câu hỏi mới”. Không dùng localStorage, analytics hoặc lưu trữ hội thoại.

Output render bằng React text, không parse HTML/Markdown từ model. Mọi câu trả
lời giữ nhãn `unverified` và notice của backend. Token `null` hiển thị là chưa có
số đo, không đổi thành 0. Không hiển thị benchmark hay số liệu tổng hợp giả.

Nút dừng abort yêu cầu trình duyệt; không bảo đảm server/model dừng inference.
Deadline backend 90 giây, proxy 100 giây, client 105 giây. Lỗi không tự retry
generation; người dùng chọn thử lại. Health/readiness tự kiểm tra mỗi 15 giây,
hoặc 3 giây khi model đang warm-up hoặc đang phục hồi (`failed`).

HTTP 503 `PROVIDER_UNAVAILABLE` hiển thị mô hình chưa sẵn sàng; giao diện kiểm
tra lại readiness và khóa gửi/thử lại khi model chưa ready. Sau khi Ollama và
API tự warm-up lại và phục hồi, bấm “Kiểm tra lại kết nối” hoặc chờ cập nhật rồi chọn “Thử lại câu
hỏi”. HTTP 504 `TIMEOUT` hiển thị mô hình phản hồi quá lâu và cho thử lại rõ ràng;
không tự gửi lại câu hỏi. Timeout khi đang đọc response body vẫn được phân loại
là timeout; thao tác dừng của người dùng vẫn là cancellation.

Khi backend cung cấp telemetry phục hồi, `/demo` và `/system` hiển thị
**Đang tự phục hồi**, số lượt thử lại đã bắt đầu trong đợt lỗi hiện tại và đếm
ngược đến lịch thử tiếp theo. Warm-up khởi động ban đầu không tính là retry;
sau khi ready, bộ đếm về 0 và thông tin phục hồi được ẩn. Khi warm-up đang chạy,
UI ghi “Đang warm-up lại…” thay vì dự đoán thời gian hoàn tất.

Đếm ngược dùng thời gian tương đối từ `/ready`, cập nhật cục bộ mỗi giây bằng
đồng hồ đơn điệu, không tạo thêm polling hoặc tự gửi câu hỏi. Số giây là ước
tính từ lần nhận telemetry gần nhất; khi về 0, UI chờ cập nhật tiếp theo, không
tự suy ra warm-up đã bắt đầu. Mất kết nối API sẽ xóa telemetry cũ. Backend cũ
chưa trả telemetry vẫn dùng được, nhưng UI không tự đặt số lần thử hoặc ETA.

API kiểm tra model nền mỗi 5 giây mặc định; các lần warm-up lỗi chờ 5, 10, 20,
40 rồi tối đa 60 giây trước khi thử tiếp. Warm-up mỗi lượt có deadline riêng,
không giữ model resident vô hạn hoặc tự khởi động daemon. Nếu digest model đã
đổi, API giữ trạng thái chưa sẵn sàng để tránh đổi embedding space âm thầm;
việc chủ động thay model/config vẫn cần vận hành và khởi động lại API.

## Kiến trúc

`apps/web` là ứng dụng độc lập; `aegis` không import hoặc phụ thuộc frontend.
Route handlers `/api/aegis/{health,ready,ask}` là proxy cùng origin, dùng origin
backend cố định từ môi trường server. Không cần sửa CORS hay mã Python hiện có.
Chỉ ba endpoint này được expose, không có proxy tùy ý do client cung cấp.
Proxy giữ HTTP status của backend, tắt cache và redirect, không chuyển cookie
hay Authorization của trình duyệt, không chuyển HTML lỗi hoặc hạ tầng headers.
POST khác origin bị từ chối. Đây không thay thế production authentication.
Kiểm tra origin dùng protocol của request và Host thực của trình duyệt, vì
Next.js có thể dựng URL nội bộ là `localhost` khi người dùng mở `127.0.0.1`.
Không dùng `X-Forwarded-Host`/`X-Forwarded-Proto` để cho phép origin khác, và Host
không quyết định backend đích; backend vẫn được pin bằng `AEGIS_API_URL`.

Zod kiểm tra request và response ở biên HTTP. Trạng thái readiness bị lỗi hoặc
response sai schema không được coi là model sẵn sàng. Không có secret trong bundle.
Python wheel loại `apps/web`; frontend được cài và build riêng bằng npm lockfile.

## Kiểm tra

```powershell
npm run lint
npm run format:check
npm run typecheck
npm test
npm run build
npx playwright install chromium
npm run test:e2e
```

Vitest kiểm tra hợp đồng, lỗi proxy, validation, cancellation, retry, safe text,
unknown usage và UI. Playwright chạy desktop/mobile với API mock xác định, gồm
điều hướng, offline và hỏi đáp. Ảnh trong `test-results` là artifact kiểm thử giao
diện. Các test này không gọi model thật và không nghiệm thu inference/chất lượng.

Backend vẫn được kiểm tra bằng bốn lệnh trong `AGENTS.md` ở repository root.
