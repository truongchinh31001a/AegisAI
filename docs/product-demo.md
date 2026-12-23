# Demo hỏi đáp và trạng thái nghiệm thu

**AegisAI là nền tảng AI có kiểm thử và thực nghiệm, chưa production-ready.**
Demo cung cấp luồng nhập câu hỏi → gọi API → sinh câu trả lời → hiển thị kết quả
hoặc lỗi. Đây là demo sinh văn bản Ollama; chưa tích hợp retrieval/RAG, nguồn
BNPL, agent, tool calling, citation hoặc xác minh ngữ nghĩa. Mọi câu trả lời đều
có `verification_status: "unverified"`, kể cả khi HTTP 200.

## Chạy demo cục bộ

Có thể dùng [frontend Next.js](../apps/web/README.md) tại
[http://127.0.0.1:3000/demo](http://127.0.0.1:3000/demo): chạy API bên dưới, sau đó mở terminal
khác và chạy `cd apps/web`, `npm ci`, `npm run dev`. Frontend gọi cùng các endpoint
qua proxy Next.js phía server, có hỏi đáp, trạng thái hệ thống và hướng dẫn.
Sidebar Next.js lưu từng hội thoại và bản nháp trên trình duyệt, mở lại sau reload
và gửi ngữ cảnh các lượt hoàn chỉnh gần nhất trong cùng hội thoại cho Ollama.
Mọi câu trả lời vẫn chưa xác minh. Trang HTML `/demo` ở cổng 8000 có thể dùng
riêng và tiếp tục gửi từng câu độc lập, không có lịch sử lưu bền.

Từ source checkout đã `uv sync --locked`, chạy Ollama và cài sẵn hai model theo
[hướng dẫn README](../README.md#run-a-local-llm-with-ollama). API không tự tải model.
Giữ `LLM_PROVIDER=ollama`; readiness hiện yêu cầu cả generation và embedding
warm-up theo [hợp đồng hiện có](ollama-warmup-readiness.md), dù `/ask` chỉ sinh
văn bản. Chạy:

```powershell
uv run uvicorn apps.api.main:app --host 127.0.0.1 --port 8000
```

Mở [trang demo tiếng Việt](http://127.0.0.1:8000/demo). Trang kiểm tra `/ready`,
chờ warm-up rồi cho gửi câu hỏi; hiển thị câu trả lời, model, token usage nếu đo
được và thông báo chưa xác minh. Model output được hiển thị bằng `textContent`;
không thực thi HTML/JavaScript do model trả về. Có thể dùng
[Swagger UI](http://127.0.0.1:8000/docs) để thử API trực tiếp.

Trang HTML có nút “Kiểm tra lại mô hình”. Khi Ollama chưa sẵn sàng, thông báo
giải thích lỗi và khóa gửi; API tự warm-up khi Ollama hoạt động trở lại hoặc model
bị evict. Trang tự kiểm tra readiness để mở gửi mà không tải lại trang hoặc
khởi động lại API; nút kiểm tra lại vẫn dùng được. Timeout có thông báo riêng và không tự gửi
lại câu hỏi. FE Next.js `/demo` dùng cùng API qua proxy, có nút “Thử lại câu
hỏi”, trạng thái readiness và kiểm tra lại kết nối.

FE Next.js còn hiển thị “Đang tự phục hồi”, số lượt thử lại trong đợt lỗi hiện
tại và thời gian đến lần thử tiếp theo. Khi đang warm-up, UI hiển thị đang thực
hiện thay cho đếm ngược; khi ready thì ẩn thông tin và reset số lần thử. Dữ liệu
lấy từ `recovery` trong `/ready`, không suy diễn từ số lần FE polling.

Ví dụ PowerShell hỗ trợ UTF-8:

```powershell
$body = @{ question = "Giải thích ngắn gọn kiểm thử AI là gì." } | ConvertTo-Json
Invoke-RestMethod http://127.0.0.1:8000/ask -Method Post -ContentType 'application/json; charset=utf-8' -Body ([System.Text.Encoding]::UTF8.GetBytes($body))
```

## Hợp đồng HTTP

`POST /ask` nhận `question`: chuỗi không trắng, sau trim dài 1–4.000
Unicode code points, và `history` tùy chọn (mặc định rỗng). History tối đa 24
message, theo cặp `user` rồi `assistant`, content chuỗi không trắng; không nhận
role system/developer hay field phụ. Tổng content history và question tối đa
12.000 code points. API không lưu history giữa các request; client phải gửi lại.
Không nhận model, endpoint, credentials, principal, tenant hoặc scope từ
client. Model cố định theo `Settings.llm_model`. Có system instruction tiếng Việt
riêng, output mode text, tối đa 512 output token. Deadline 90 giây bao gồm kiểm
readiness, composition provider, retry và generation; không tự fallback cloud.
Native Ollama nhận `options.num_ctx=8192` từ `OLLAMA_CONTEXT_TOKENS` phía server,
cùng giá trị cho warm-up generation. Browser không được ghi đè cấu hình này.
Số attempt/backoff tuân theo `OLLAMA_RETRY` hiện có, trong deadline chung.

HTTP 200 trả `answer`, `provider`, `model`, `usage`,
`verification_status: "unverified"` và `notice`. Usage giữ `null` khi không đo
được, không tự ghi chi phí bằng 0. Frontend Next.js lưu hội thoại bằng localStorage
(30 hội thoại, 100 lượt/hội thoại, JSON tối đa 2 triệu ký tự UTF-16), không có
database hội thoại hoặc đồng bộ tài khoản. Client tự giới hạn ngữ cảnh còn tối đa
12 cặp gần nhất và ngân sách ký tự; không bảo đảm model nhớ toàn bộ nội dung.
Không có kiểm chứng số liệu/nghiệp vụ cho văn bản
tự do trong endpoint này.

| HTTP | Ý nghĩa |
| --- | --- |
| 422 | JSON hoặc câu hỏi sai schema; hoặc provider từ chối input/model |
| 503 | Chưa khởi động, đang warm-up, warm-up lỗi, model bị evict, provider khác Ollama hoặc provider không khả dụng |
| 504 | Hết thời gian chờ; không trả completion dở dang thành thành công |
| 502 | Completion/action/model/schema không hợp lệ; chưa phải semantic verification |
| 403 / 429 / 500 | Lần lượt: từ chối quyền, vượt budget, lỗi nội bộ được phân loại |

Lỗi đã phân loại trả `{"error": {"code": "...", "message": "...", "retryable": false}}`;
giá trị `retryable` tùy lỗi. Không trả chi tiết exception hoặc phản chiếu input
trong lỗi validation. `/health` tiếp tục hoạt động khi model không sẵn sàng.
Sau warm-up lỗi/eviction, tác vụ nền tự kiểm tra và warm-up lại. Một worker duy
nhất thực hiện warm-up, retry với backoff mặc định 5–60 giây, giữ deadline mỗi
lượt và pin digest/embedding space đã chọn. Các request readiness đồng thời
chia sẻ một metadata probe, không tạo thêm inference. FE tự mở gửi sau khi
readiness về 200, không tự phát lại câu hỏi. `/ready` chỉ chứng
minh trạng thái model cục bộ theo hợp đồng hiện có, không nghiệm thu sản phẩm.

API chưa có production identity/authentication, quota đa người dùng hoặc
production authorization. Chỉ chạy trên loopback với câu hỏi synthetic, không
nhạy cảm; không public ra mạng. Endpoint không đọc tài liệu, fixture, DB hoặc
tool nên không nhận tenant/grant để giả làm nguồn dữ liệu được cấp quyền.

## Chất lượng chưa nghiệm thu

| Bằng chứng | Trạng thái và giới hạn |
| --- | --- |
| [So sánh lượt 03](local-model-business-comparison-results-03.md) | Đã có số đo cục bộ, còn lỗi nghiêm trọng về scale tiền, currency, missing/empty và quota; quality gate chưa đạt |
| Lần chạy guard mới `business-qa-guarded-v1-01` | `execution_status: FAILED`, `error_type: TimeoutError`; chưa có kết quả backend hoàn chỉnh để nghiệm thu guard |
| Held-out | Chưa có nghiệm thu; các lượt lặp trên public dev fixture không phải tập kiểm tra độc lập |
| Kiểm thử mã và guard offline | Kiểm tra hành vi trong phạm vi test; không thay thế đánh giá tiếng Việt, citation support hoặc nghiệp vụ trên dữ liệu độc lập |
| `/demo`, `/ask`, `/ready` | Chứng minh luồng demo và readiness kỹ thuật; không chứng minh chất lượng câu trả lời hoặc production readiness |

Evidence lần chạy guard nằm local Git-ignored:
`evals/runs/business-qa-guarded-v1-01/report.json`. Report ghi `backends: {}` và
`paired_prompt_hashes_match: false`; không có cơ sở công bố guard đã sửa xong
chất lượng. Giữ riêng artifact khi chuyển máy. Không trộn lượt thất bại này với
số đo lượt 03 hoặc suy ra guard không có tác dụng chỉ từ timeout.

Trước khi tuyên bố nghiệm thu cần chạy lại guard thành công và rà soát lỗi nghiệp
vụ, freeze cấu hình/rubric/ngưỡng, đánh giá held-out tách theo family/snapshot với
reviewer độc lập, rồi nghiệm thu vận hành/security theo scope. Các việc này vẫn
đang mở; thay đổi demo hiện tại không đóng các gate đó hoặc đổi backend mặc định.

## Kiến trúc và kiểm tra

`apps/api` giữ schema HTTP, trang demo và composition. `/ask` tái sử dụng
`apps.llm.generate` cùng port `ModelRequest`/`ModelResponse`, retry và lifecycle
của provider hiện có. `aegis` không phụ thuộc FastAPI hoặc app. Không gọi runner
benchmark, không dùng evaluator gold để tạo câu trả lời, không nối fixture BNPL
vào endpoint chưa có production identity.

`tests/integration/test_api_qa.py` kiểm tra response/usage/nhãn chưa xác minh,
adapter Ollama qua MockTransport, validation, chặn dispatch khi chưa ready,
provider lỗi, deadline, cancellation và completion không hợp lệ. Các test chạy
offline; live inference hoặc held-out không được suy ra từ kết quả test này.

Các lỗi UI có thể được thử qua proxy HTTP loopback tạm thời trên đường API →
Ollama: trả 503 cho đường gọi Ollama, hoặc trì hoãn HTTP chat response quá
deadline backend 90 giây. Các request bình thường vẫn chuyển nguyên vẹn đến
Ollama thật. Đây là fault injection đường HTTP, không phải bằng chứng daemon
crash hoặc GPU kernel cancellation. Không thêm endpoint/công tắc gây lỗi vào
API sản phẩm, không đổi model, cấu hình `.env` hoặc deadline mặc định. Sau thử
nghiệm phải đưa API về kết nối trực tiếp Ollama và kiểm tra gửi lại trên UI.
