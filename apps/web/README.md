# AegisAI frontend

Giao diện tiếng Việt dùng Next.js App Router, React và TypeScript. Đây là client
cho demo Ollama hiện có, không mở thêm khả năng RAG, BNPL, agent hoặc xác minh.

Giao diện dùng design system [Minimalism & Swiss workspace](../../design-system/aegisai/MASTER.md),
được xây dựng với UI/UX Pro Max: sidebar thích ứng sáng/tối, điểm nhấn xanh dương và typography
thống nhất cho trang hỏi đáp, trạng thái hệ thống và hướng dẫn.

Bộ chọn giao diện trên thanh đầu trang có **Sáng**, **Tối** và **Hệ thống**.
Mặc định theo hệ điều hành; lựa chọn được nhớ qua reload, điều hướng và đồng bộ
giữa các tab. Trên mobile, bộ chọn hiển thị bằng biểu tượng mặt trời/trăng/màn hình.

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

Câu hỏi dài 1–4.000 Unicode code points sau trim. Sidebar có lịch sử, nút **Hội
thoại mới**, mở lại, ghim/bỏ ghim, đổi tên và xóa từng hội thoại (có xác nhận). Câu hỏi, câu trả lời,
model/usage và bản nháp được lưu vào localStorage `aegis-conversations-v1`, giữ
qua điều hướng/reload; lựa chọn sáng/tối dùng key riêng `aegis-theme`.
Lưu tối đa 30 hội thoại, 100 lượt mỗi hội thoại và 2 triệu ký tự UTF-16 cho toàn
bộ JSON. Khi chạm giới hạn hoặc storage bị chặn/đầy, UI cảnh báo; nội dung mới
vẫn có trong bộ nhớ tab, không âm thầm xóa hội thoại cũ. Bản nháp lưu sau 300 ms
hoặc khi rời trang. Dữ liệu là văn bản thuần trên trình duyệt/origin hiện tại,
không mã hóa và không đồng bộ tài khoản/thiết bị; xóa dữ liệu site sẽ mất lịch sử.
Không dùng analytics. Hai tab sửa cùng hội thoại có thể ghi đè nhau.

Ô **Tìm kiếm hội thoại** lọc theo cụm từ trong tên, câu hỏi, câu trả lời hoặc bản
nháp; không phân biệt hoa/thường và dấu tiếng Việt (`đ` tương đương `d`). Tìm kiếm
hoàn toàn cục bộ, không gọi Ollama và không thay đổi hội thoại đang mở. Nút xóa
tìm kiếm hiện lại toàn bộ danh sách. Từ khóa tìm kiếm không lưu sau reload.

Bấm biểu tượng bút chì để đổi tên ngay trong sidebar, **Lưu**/Enter để xác nhận,
**Hủy**/Escape để bỏ thay đổi. Tên sau trim dài 1–80 Unicode code points, lỗi
hiển thị tại ô nhập. Tên tùy chỉnh được lưu ở field `title` tùy chọn trong document
v1, nên lịch sử cũ vẫn đọc được và tên mới giữ sau reload/các lượt hỏi tiếp theo.
Đổi tên chỉ cập nhật metadata, giữ nguyên ID, thứ tự theo lần hỏi gần nhất,
nội dung/ngữ cảnh và yêu cầu Ollama đang chạy; tên không được gửi cho mô hình.

Nút biểu tượng ghim là nút bật/tắt: bấm để **ghim**, bấm lại để **bỏ ghim**.
Hội thoại đã ghim nằm trước các hội thoại còn lại; mỗi nhóm vẫn xếp theo lần hỏi
gần nhất. Bỏ ghim trả hội thoại về thứ tự thời gian, không đổi thời điểm cập nhật.
Trạng thái lưu ở field `pinned` tùy chọn trong document v1, giữ sau reload; lịch
sử cũ thiếu field này được coi là chưa ghim. Tìm kiếm vẫn lọc cả hội thoại đã ghim.
Thao tác ghim chỉ đổi metadata cục bộ, không chuyển hội thoại, gọi/hủy Ollama hoặc
thay đổi ngữ cảnh. Lỗi lưu dùng cùng cảnh báo và nút thử lưu lại của lịch sử.

### Xuất một hội thoại ra Markdown

Mở hội thoại cần chia sẻ rồi bấm **Xuất Markdown** trên thanh đầu khung hỏi–đáp
(biểu tượng tải xuống trên mobile). Nút chỉ bật khi đã có lượt gửi, dùng được khi
Ollama đang trả lời và khi trình duyệt không lưu được localStorage. File `.md`
UTF-8 có tên hội thoại, thời gian tạo/cập nhật UTC, các lượt hỏi–đáp theo thứ tự,
model/usage đo được và trạng thái chưa xác minh. Câu lỗi/hủy được ghi đúng trạng
thái; lượt dở chỉ ghi chưa có câu trả lời tại thời điểm xuất.

Đây là bản chia sẻ các lượt đã gửi của **một** hội thoại: không kèm bản nháp chưa
gửi, không dùng để nhập/khôi phục. Nút JSON bên dưới sidebar vẫn dành cho sao lưu
toàn bộ dữ liệu. Nội dung và code giữ dạng văn bản trong fenced blocks có độ dài
phù hợp, để dấu backtick/HTML/ảnh/liên kết trong nội dung không thoát ra thành
nội dung nhúng. Thao tác tải file không gọi/hủy Ollama, đổi hội thoại hoặc giới
hạn lại nội dung theo ngân sách ngữ cảnh mô hình.

### Sao lưu và khôi phục JSON

Chọn **Xuất JSON** dưới danh sách để tải toàn bộ lịch sử, tên, ghim, usage, lỗi
và bản nháp mới nhất (kể cả phần chưa flush xuống localStorage). File UTF-8 tên
`aegis-history-<UTC>.json` dùng document v1 `{version, activeId, conversations}`;
không kèm trạng thái giao diện, theme hay cấu hình provider. Hội thoại rỗng chưa
được dùng không cần xuất. JSON là văn bản thuần chứa nội dung trò chuyện.

Chọn **Nhập JSON**, chọn file, xem số hội thoại rồi bấm **Nhập hội thoại**;
**Hủy nhập** giữ nguyên dữ liệu. Chỉ đọc file trong trình duyệt, không upload hoặc
gọi mô hình. Hỗ trợ file UTF-8 có BOM, giới hạn khoảng 6 MB và 2 triệu ký tự
UTF-16 JSON; kiểm tra schema v1 và giới hạn 30 hội thoại/100 lượt trước khi nhập.
Giới hạn lưu áp dụng cho cả dữ liệu đang có lẫn bản nhập. Nếu file sai/vượt giới
hạn, từ chối toàn bộ, không nhập dở hoặc xóa nội dung hiện tại.

Nhập bổ sung giữ nguyên hội thoại đang mở, bản nháp và yêu cầu Ollama đang chạy.
Bản trùng hoàn toàn được bỏ qua (bỏ qua khác biệt ID hội thoại và cờ false/rỗng);
trùng ID nhưng khác dữ liệu được cấp ID mới và giữ thành bản riêng. Khác tên,
ghim, bản nháp hoặc thời điểm cập nhật cũng được coi là khác dữ liệu. Có thông báo
số thêm/bỏ qua/bản riêng. Khi khôi phục trên trình duyệt trống, bỏ placeholder
rỗng và mở hội thoại active trong file nếu được nhập. Lượt dở trong bản nhập
được đánh dấu gián đoạn; không tự gửi lại. Nếu storage bị chặn/đầy, nội dung mới
vẫn có trong tab để xuất lại, UI báo rõ chưa lưu bền và có nút thử lưu lại.

### Giới hạn ngữ cảnh

Lượt đầu gửi `{question}`. Lượt tiếp theo kèm `history` gồm tối đa 12 cặp
`user`/`assistant` hoàn chỉnh gần nhất của đúng hội thoại đang mở; lượt lỗi/hủy
không được gửi. Tổng câu hỏi hiện tại và nội dung history tối đa 12.000 Unicode
code points; bỏ nguyên cặp cũ khi quá giới hạn. Đây là giới hạn ký tự, không phải
bảo đảm số token hoặc khả năng nhớ toàn bộ hội thoại. API kiểm tra lại giới hạn
và thứ tự role; client không được gửi system role, model, tenant hay credentials.
Backend không lưu hội thoại: system instruction cố định → history → câu hỏi mới.
Giới hạn mỗi câu hỏi là 4.000 code points; output tối đa 512 token. API và warm-up
truyền `options.num_ctx=8192` cho native Ollama `/api/chat`, từ cấu hình server
`OLLAMA_CONTEXT_TOKENS` (mặc định 8192, giới hạn cấu hình 1024–262144). Giá trị
này không nhận từ browser và không thay model, embedding, timeout hoặc retry.
Nếu đổi biến môi trường, nạp lại API; không cần đổi model hay restart Ollama.
Đổi cửa sổ có thể cần Ollama nạp lại runner ở lượt đầu. Không sửa thiết lập toàn
cục hoặc các runner thử nghiệm tự quản lý context. `model_info.*.context_length` là khả năng mô hình khai
báo; xem `context_length` ở `/api/ps` để biết cửa sổ đang dùng. Số ký tự không đổi
trực tiếp thành số token; system instruction/template cũng dùng chỗ trong ngữ
cảnh. Các giới hạn này không giới hạn số lượt lưu/xuất; hội thoại vẫn lưu tối đa
100 lượt nhưng chỉ một phần gần nhất được gửi khi hỏi tiếp.
12.000 ký tự là ngân sách thực dụng, không phải tokenizer; không bảo đảm mọi
chuỗi Unicode đều vừa 8192 token. Cần tính thêm system/template và đầu ra;
cấu hình này không tuyên bố loại bỏ hoàn toàn khả năng mất ngữ cảnh dài.

```powershell
(Invoke-RestMethod http://127.0.0.1:11434/api/ps).models | Select-Object name,context_length
```

Trên ô nhập có chỉ báo context: cảnh báo từ **80%** (6.554 token) và mức cao
từ **95%** (7.783 token) của cửa sổ 8.192. Khi soạn/chờ câu hỏi, số có dấu `~`
là ước tính phần history thực sự gửi và dự phòng tối đa 512 token đầu ra; không
phải tokenizer. Khi hết nháp, số đo lấy đầu vào + đầu ra của lần gọi Ollama
thành công cuối cùng, không cộng retry. Nếu lượt trước gần đầy, cảnh báo vẫn
ghi rõ lượt trước dù ước tính mới thấp hơn ngưỡng.

Mở **Chi tiết context** để xem cách ước tính, số đo đầu vào/đầu ra và số lượt cũ
không gửi kèm. Thiếu số đo thì hiện chưa có số đo, thiếu riêng đầu ra thì hiện
cận dưới `≥`; lịch sử cũ vẫn mở được. Metadata mới được lưu qua reload và JSON.
Chỉ báo không khóa gửi hay đổi cách chọn history. Giới hạn do API cung cấp qua
`/ready.context_policy`, số đo riêng qua `/ask.context_usage`; tổng `usage` cũ
giữ nguyên. Xem [thiết kế và công thức ước tính](../../docs/frontend-ui.md#mức-sử-dụng-context).

Chuyển/xóa hội thoại hoặc rời trang hỏi đáp sẽ hủy chờ ở trình duyệt; tải lại
một lượt dở đánh dấu gián đoạn và không tự phát lại yêu cầu.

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
backend cố định từ môi trường server. Không cần sửa CORS.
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

Kiểm tra kết nối Ollama thật và cách dùng UI/UX Pro Max:
[hướng dẫn frontend](../../docs/frontend-ui.md). `npm run test:live` là lệnh
opt-in riêng, yêu cầu backend/Ollama/frontend đang chạy, không dùng mock.

Khi yêu cầu lỗi hoặc người dùng hủy chờ, câu hỏi được khôi phục vào ô nhập
nếu chưa có bản nháp mới. Nút “Chỉnh sửa câu hỏi” đưa câu đã lỗi về ô nhập
để sửa; chỉ gửi lại khi người dùng chọn gửi/thử lại.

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
