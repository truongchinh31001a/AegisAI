# Frontend: Ollama và UI/UX

## Hỏi đáp Ollama thật

Kiểm tra hai dịch vụ trước khi thử câu hỏi:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/ready
Invoke-RestMethod http://127.0.0.1:3000/api/aegis/ready
```

Cả hai cần có `status: ready`. Nếu gặp `PROVIDER_UNAVAILABLE`, kiểm tra
`ollama list`, `ollama ps` và Ollama đang chạy ở `127.0.0.1:11434`. Các model
generation và embedding phải khớp cấu hình backend. Worker phục hồi hiện có
tự warm-up lại sau lỗi/eviction; không cần frontend tự gửi lại câu hỏi.
Không bỏ qua readiness hoặc thay câu trả lời bằng dữ liệu giả.

Trong lượt kiểm tra ngày 2026-12-23, API/proxy đang `ready` và yêu cầu thực qua
`POST /api/aegis/ask` trả HTTP 200 từ Ollama với model
`qwen3:4b-instruct-2507-q4_K_M`. Không tái hiện lỗi provider ở thời điểm kiểm tra;
không ghi nhận thay đổi backend mới là nguyên nhân khắc phục. Đây là xác nhận
kết nối/sinh văn bản, không phải nghiệm thu chất lượng nghiệp vụ.

Để kiểm tra lại toàn bộ thao tác trên trình duyệt, chạy API/Ollama và frontend,
sau đó chạy từ `apps/web`:

```powershell
npm run test:live
```

Lệnh riêng này chạy desktop và mobile, tối đa một câu hỏi tổng hợp mỗi project,
không mock, không retry generation và không tải model. Nó chờ readiness, điền
câu hỏi, bấm gửi và kiểm tra câu trả lời/metadata thực từ proxy. Kết quả, JSON
và ảnh chụp nằm trong `apps/web/test-results` (Git-ignored). Suite offline/CI
`npm run test:e2e` loại các file `*.live.spec.ts` để không vô tình gọi model thật.

## Áp dụng UI/UX Pro Max

Đã cài skill [UI/UX Pro Max](https://github.com/nextlevelbuilder/ui-ux-pro-max-skill)
vào `~/.codex/skills/ui-ux-pro-max` bằng `skill-installer`. Đây là công cụ hướng
dẫn thiết kế cho agent, không phải dependency chạy trong trình duyệt. Không thêm repository
skill vào ứng dụng hay Python wheel.

Đã dùng tìm kiếm `form error keep input` trong domain `ux`, cùng hướng dẫn
Next.js và quy tắc contrast, focus, reduced motion. Bản thiết kế workspace dùng
Minimalism & Swiss Style, bảng màu xanh dương trung tính và sidebar sáng.
Áp dụng các khuyến nghị phù hợp với khung hỏi đáp:

- Nhãn câu hỏi luôn nhìn thấy; phân biệt sẵn sàng/đang chờ/đang trả lời bằng chữ.
- Giữ lại câu hỏi khi lỗi/hủy, không ghi đè bản nháp mới người dùng đang soạn.
- Cho chỉnh sửa câu lỗi trước khi chủ động gửi lại, không tự replay generation.
- Dùng token màu ngữ nghĩa cho văn bản phụ/cảnh báo/focus; tăng tương phản trong
  khung nhập và gợi ý.
- Ô nhập 16px, nút gửi/dừng 44px; hỗ trợ thao tác bàn phím và reduced motion.

Các test mới kiểm tra giữ câu hỏi, bảo vệ bản nháp mới và chỉnh sửa không gây
gọi mô hình. Kiểm thử responsive/offline vẫn chạy độc lập với kiểm thử live.

## Workspace redesign

Thiết kế chung được ghi tại [design system](../design-system/aegisai/MASTER.md),
dựa trên các truy vấn UI/UX Pro Max `AI workspace SaaS professional` và
`minimalism Swiss dashboard`. CSS hiện có được tổ chức lại quanh semantic
tokens dùng chung cho hỏi đáp, trạng thái, hướng dẫn và các trang lỗi.

Sidebar sáng, điều hướng xanh dương, thẻ phiên làm việc, gợi ý và khung nhập
có phân cấp rõ. Nội dung gợi ý không bị cắt dưới composer. Màn hình nhỏ dùng
drawer và một cột; sidebar cuộn độc lập khi cửa sổ thấp. Trạng thái luôn đi kèm
chữ, focus bàn phím rõ và transition tôn trọng reduced motion.

Font dùng system stack hỗ trợ tiếng Việt, không phụ thuộc tải font bên ngoài.
Redesign chỉ thay thành phần trình bày và stylesheet; API/proxy, readiness,
recovery, adapter Ollama, model và hành vi gửi câu hỏi giữ nguyên.

## Chế độ sáng/tối

Chọn **Sáng**, **Tối** hoặc **Hệ thống** ở thanh đầu trang. Mặc định theo hệ điều
hành và tự cập nhật khi hệ thống đổi giao diện; lựa chọn cụ thể được ưu tiên hơn.
Trên mobile, bấm biểu tượng mặt trời/trăng/màn hình để mở bộ chọn native.

Lựa chọn giao diện dùng key localStorage riêng `aegis-theme` (hội thoại dùng
`aegis-conversations-v1`). Lựa chọn giữ qua điều hướng/reload và đồng bộ giữa các tab. Khi storage
bị chặn/đầy, vẫn đổi được giao diện trong tab hiện tại; reload sẽ theo hệ thống
nếu không lưu được. Giá trị lưu không hợp lệ được xem là **Hệ thống**.

Script cố định ở head áp dụng bảng màu trước hydration để tránh chớp nền sáng.
`useSyncExternalStore` chỉ cập nhật bộ chọn, không thay key/remount cây hỏi đáp.
Hai bảng semantic tokens phủ sidebar, form, output, trạng thái, hướng dẫn, lỗi,
disabled controls và focus. Kiểm thử xác nhận màu tối trước khi React tải,
contrast/reflow, storage lỗi, đổi OS, đồng bộ tab và giữ nguyên bản nháp/câu trả
lời mà không tạo thêm yêu cầu generation. Live smoke chạy light trên desktop
và dark trên mobile với Ollama thật.

## Lịch sử hội thoại

Sidebar có danh sách theo lần hỏi gần nhất, mở lại, tạo mới và xóa có xác nhận;
drawer mobile dùng cùng danh sách và đóng sau khi chọn. Màu chọn/focus theo theme.
Ô tìm kiếm hỗ trợ tiếng Việt không dấu, tìm trong tên, hỏi–đáp và bản nháp; có
số kết quả, trạng thái không tìm thấy và nút xóa từ khóa. Nút bút chì mở form đổi
tên trong dòng, giới hạn 1–80 ký tự, có validation, Lưu/Hủy và Enter/Escape.
Tìm kiếm và đổi tên không chuyển hội thoại hay hủy yêu cầu Ollama đang chạy.
Nút ghim có nhãn và trạng thái `aria-pressed`, tô rõ khi bật và luôn hiện trên
hội thoại đã ghim. Bấm lần nữa để bỏ ghim. Hội thoại ghim lên đầu, mỗi nhóm giữ
thứ tự theo lần hỏi gần nhất; trạng thái lưu qua reload. Tìm kiếm vẫn lọc theo
từ khóa, ghim không đổi hội thoại đang mở hay nội dung/ngữ cảnh Ollama.
Nút Xuất JSON/Nhập JSON đặt dưới lịch sử, có bước xem số hội thoại và xác nhận
trước khi bổ sung. File được xử lý cục bộ; giữ tên/ghim/nháp/usage và trạng thái
lỗi. Từ chối file sai/vượt giới hạn, bỏ bản trùng, tách bản khác nội dung trùng ID;
không ghi đè hội thoại hiện có. Có thông báo kết quả và lỗi lưu rõ ràng. Xem
[hợp đồng sao lưu JSON](../apps/web/README.md#sao-lưu-và-khôi-phục-json).
Mỗi hội thoại có nút Xuất Markdown ở thanh trên khung hỏi–đáp, dùng biểu tượng
tải xuống trên mobile. File gồm các lượt đã gửi, metadata đo được và trạng thái
hiện tại; không kèm bản nháp. Nội dung giữ nguyên dạng văn bản trong fenced
blocks. Xuất khi đang chờ vẫn không hủy generation hoặc thay đổi ngữ cảnh; file
ghi rõ nếu lượt đó chưa có câu trả lời. JSON tiếp tục là định dạng khôi phục.
Nội dung và bản nháp giữ sau reload; lỗi lưu có thông báo và nút thử lưu lại.
Xem [giới hạn lưu trữ và ngữ cảnh](../apps/web/README.md#các-trang-và-hành-vi).
Mỗi request chỉ gửi ngữ cảnh thành công của hội thoại đang mở; chuyển/xóa không
cho phép response đến muộn ghi vào hội thoại khác. Lượt dở sau reload không tự
gửi lại. Kiểm thử offline bao phủ lưu/mở/xóa, cách ly ngữ cảnh và failure cases;
live smoke kiểm tra hai lượt với Ollama thật, bao gồm reload giữa hai lượt.

Luồng hỏi đáp hiện gửi tối đa 12 cặp hoàn chỉnh, tổng history và câu hỏi tối đa
12.000 Unicode code points; API kiểm tra lại cùng giới hạn. Cửa sổ generation
và warm-up Ollama được cấu hình `num_ctx=8192` phía server. Ngân sách ký tự không
phải phép đếm token. Live smoke riêng nhập 12 lượt giả lập được gắn nhãn kiểm
thử, gửi hơn 6.000 ký tự qua frontend/proxy/API rồi kiểm tra câu trả lời thật và
`context_length=8192` từ Ollama; không coi ngữ cảnh giả lập là completion thật.

## Mức sử dụng context

Chỉ báo nằm ngay trên ô nhập ở cả desktop và mobile, dùng màu theo theme kèm
chữ và thanh `role="meter"`. Cảnh báo từ 80% (6.554 token) và mức cao từ 95%
(7.783 token) với cửa sổ 8.192; số vượt giới hạn vẫn hiện đầy đủ, thanh dừng ở
100%. Mục **Chi tiết context** có thể mở bằng bàn phím và nêu rõ cách tính.

Khi soạn câu hỏi, giao diện hiện `~` trước ước tính cho đúng phần lịch sử được
gửi, cộng dự phòng 512 token đầu ra. Trong lúc chờ, ước tính bám câu hỏi đã gửi,
không chạy theo bản nháp mới. Khi không có nháp, giao diện dùng số đầu vào + đầu
ra Ollama đo ở lần gọi thành công gần nhất. Cảnh báo của lượt trước vẫn hiện và
được ghi rõ khi ước tính lượt mới thấp hơn ngưỡng. Chỉ báo không khóa nút gửi,
tự cắt thêm lịch sử, hủy yêu cầu hay tạo thêm lời gọi mô hình.

API bổ sung `context_policy` vào `/ready` và `context_usage` vào `/ask`. Giới hạn
lấy từ cấu hình server; số đo chỉ thuộc lần thử thành công cuối cùng, không lấy
tổng `usage` cộng qua retry. Metadata mới được lưu cùng hội thoại và sao lưu
JSON; file/lịch sử cũ vẫn đọc được. Thiếu số đo đầu vào thì hiện chưa có số đo;
chỉ thiếu đầu ra thì hiện `≥` để diễn đạt cận dưới, không biến số thiếu thành 0.
Đây là token đã xử lý của một lượt, không phải phép đo bộ nhớ KV-cache hiện tại.

Ước tính dùng tổng byte UTF-8 của câu hỏi và history chia 3, cộng 256 token cho
system/template và 12 cho mỗi message (gồm câu hỏi hiện tại), làm tròn lên bội
64 rồi cộng output dự phòng. Đây là heuristic, không phải tokenizer và không
bảo đảm tránh bị Ollama cắt ngữ cảnh. Giới hạn chọn lịch sử 12 cặp/12.000 ký tự
vẫn giữ nguyên. Các ngưỡng cảnh báo được kiểm tra bằng fixture có nhãn; live
smoke kiểm tra số đo thực, reload và hỏi tiếp với Ollama.
