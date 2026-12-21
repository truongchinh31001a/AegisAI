# Lộ trình AegisAI phục vụ ứng tuyển Junior AI Engineer

Ngày lập: 20/12/2026. Đây là kế hoạch đề xuất, chưa phải tính năng đã hoàn thành.
Tài liệu bổ sung một hướng ưu tiên cho portfolio; không thay thế roadmap sản phẩm,
không đóng các acceptance gate đang mở và không thay đổi chính sách bảo mật.

## Mục tiêu và phạm vi

Mục tiêu là ứng tuyển Junior AI Engineer thiên về LLM/RAG/GenAI applications hoặc
AI Backend tại TP.HCM. Không dùng lộ trình này để tuyên bố đủ năng lực chuyên sâu
về training, fine-tuning, Computer Vision hay vận hành GPU.

Sản phẩm demo: **trợ lý tra cứu tài liệu chính sách bằng tiếng Việt, có nguồn trích
dẫn, phân quyền và khả năng từ chối khi thiếu bằng chứng**. Dùng tài liệu công khai
có quyền sử dụng hoặc tài liệu tự biên soạn được ghi rõ nguồn gốc. Có thể chọn chính
sách thanh toán/BNPL để nối với chủ đề hiện có, nhưng không cần kết nối BNPL thật.
Demo chỉ tra cứu chính sách, không quyết định tín dụng hay đưa khuyến nghị tài chính.

Luồng chính:

```text
Nhập tài liệu -> chunking -> embedding thật -> lưu trữ
Người dùng đã xác thực -> câu hỏi -> retrieval có phân quyền
-> context giới hạn -> LLM thật -> câu trả lời + nguồn hoặc abstain
-> kiểm tra quyền trước khi trả kết quả -> trace và số liệu đánh giá
```

Ước lượng ban đầu: **6-8 tuần, khoảng 15-20 giờ/tuần**. Đây là timebox lập kế hoạch,
không phải cam kết tiến độ. Nếu kiểm soát quyền trong adapter lưu trữ mất nhiều thời
gian, giảm tính năng phụ và lùi mốc; không bỏ kiểm tra quyền để giữ lịch.
Không cần đợi hết kế hoạch mới ứng tuyển: có thể nộp từ khi đạt mốc tuần 3.

## Điểm xuất phát

- Đã có typed contracts, provider adapters, RAG, citations, context, prompt registry,
  nhiều kiểm tra quyền và các fake/mock để test offline.
- HTTP API mới có liveness; worker và ứng dụng hỏi đáp thực tế chưa hoàn thành.
- Evaluation hiện tại là 16 câu synthetic dev với scripted embeddings; chưa chứng
  minh chất lượng retrieval hoặc câu trả lời của model thật.
- Reranker hiện tại là term coverage; không trình bày như learned reranker.
- Exact excerpt verifier chỉ xác minh đoạn trích và nguồn. Nó không chứng minh mọi
  phát biểu diễn giải bằng ngôn ngữ tự nhiên đều được nguồn hỗ trợ.
- Live provider acceptance vẫn đang mở. Các lần chạy live trong kế hoạch là công
  việc tương lai; việc lập tài liệu này không khởi động dịch vụ hay gọi model.

## Thứ tự ưu tiên

| Mức | Công việc | Bằng chứng cần tạo |
| --- | --- | --- |
| P0 | Luồng RAG chạy với embedding và LLM thật | CLI hỏi đáp được, giữ nguồn và xử lý lỗi |
| P0 | API có xác thực và giao diện demo tối thiểu | Người khác thử được bài toán hoàn chỉnh |
| P0 | Dataset, đánh giá và phân tích lỗi | Báo cáo đo thật, có held-out và baseline |
| P1 | PostgreSQL/pgvector, giữ nguyên ngữ nghĩa quyền | Dữ liệu qua restart, query có phân quyền |
| P1 | Đóng gói, triển khai và quan sát | Khởi động tái lập, trace một request, demo ổn định |
| P0 | README, video, case study và CV | Người tuyển dụng hiểu giá trị trong vài phút |
| P2 | Một workflow tool calling chỉ đọc | Có ích nếu JD tập trung AI Agent |
| P2 | Learned reranker, cache tích hợp, framework adapter | Chỉ làm khi số liệu/JD cho thấy cần |

## Tuần 1 — Một luồng RAG thật qua CLI

- [ ] Chọn một bộ 20-40 tài liệu ngắn cùng nghiệp vụ; ghi URL/nguồn, ngày lấy,
  quyền sử dụng, version và checksum. Corpus tự biên soạn phải được gắn nhãn.
- [ ] Bắt đầu với text/Markdown đúng định dạng parser hiện tại. Chỉ bổ sung một
  parser PDF có text khi corpus cần; OCR và xử lý mọi định dạng để sau.
- [ ] Kiểm chứng riêng generation và embeddings với Ollama đang được cấu hình;
  pin model/revision/dimensions và ghi môi trường. Không tự đổi model hoặc pull weights.
- [ ] Viết một application composition cho retrieval -> context -> generation ->
  publication, tái sử dụng các port và policy hiện có.
- [ ] Thêm contract riêng cho câu trả lời diễn giải nếu cần: trạng thái trả lời,
  nội dung và các nguồn được tham chiếu. Giữ nguyên contract exact excerpt hiện có.
- [ ] Từ chối khi không có nguồn đủ điều kiện; nguồn thiếu không được coi là thành
  công. Kiểm tra quyền lại sau khi model trả lời và trước publication.
- [ ] Có giới hạn input/output/context, concurrency và deadline cho toàn request.
  Ghi token usage khi có; trường thiếu giữ unknown, không tự điền chi phí bằng 0.
- [ ] Kiểm tra provider unavailable, timeout, malformed output, không có nguồn,
  thu hồi quyền khi đang chạy và cancellation. Live smoke phải opt-in, tách CI offline.

**Hoàn thành khi:** CLI chạy với model thật trên ít nhất 10 câu hỏi có nguồn đã
kiểm tra thủ công và một số câu ngoài phạm vi; lưu kết quả gồm cả lỗi. Đây là smoke,
chưa phải benchmark hay bằng chứng đạt chất lượng tổng quát.

**Quyết định kiến trúc:** dùng pipeline RAG xác định cho use case này. Chưa cần đưa
mọi thứ vào MinimalHarness. Harness hiện chỉ được kiểm chứng với fake single-attempt
và trusted bounds; không cắm RetryingLLMProvider vào rồi tuyên bố budget đã đúng.
Lần tích hợp đầu ưu tiên single-attempt với deadline/token bounds. Chỉ bật retry
khi có accounting từng attempt và chính sách lỗi rõ ràng; không tự fallback cloud.

## Tuần 2 — API và demo có kiểm soát truy cập

- [ ] Chốt các endpoint nhỏ: ingestion dành cho người có quyền, hỏi đáp và đọc
  nguồn/citation. Giữ `/health`; thêm readiness khi có dependency thật.
- [ ] Dùng cơ chế xác thực đã có thư viện hỗ trợ hoặc demo credential do server
  cấu hình, ánh xạ sang Principal đáng tin cậy. Secrets lấy từ environment.
  Không coi tenant/user/role/scope trong request body là bằng chứng xác thực.
- [ ] Demo có hai danh tính với quyền khác nhau; có test từ chối truy cập chéo
  tenant và đọc nguồn sau khi bị thu hồi quyền. Không bỏ authorization trong demo.
- [ ] UI tối thiểu: ô hỏi, câu trả lời, nguồn và trạng thái thiếu bằng chứng.
  Hiển thị lỗi dễ hiểu; không cần React hay một hệ thống frontend lớn.
- [ ] Trả nguồn từ dữ liệu canonical hiện có; chỉ cho phép tham chiếu nguồn đã
  được chọn và được cấp quyền. Không tin URL hoặc citation do model tự tạo.
- [ ] Áp giới hạn kích thước câu hỏi/tài liệu, số request đồng thời và tần suất gọi.
- [ ] Bắt đầu gán nhãn dataset đánh giá độc lập với các câu dùng trong smoke.

**Hoàn thành khi:** một người khác chạy được demo theo hướng dẫn và kiểm tra được
cả luồng thành công, thiếu bằng chứng, mất provider và không đủ quyền qua HTTP.
Nếu mở demo ra internet sớm, phải có HTTPS và giới hạn truy cập/chi phí trước.

## Tuần 3 — Đo chất lượng và tạo bằng chứng ứng tuyển

- [ ] Xây khoảng 100 câu có nhãn, ví dụ 60 dev/40 held-out. Chốt split trước khi
  tune; nhóm paraphrase/cùng template để tránh rò rỉ giữa hai tập. Không dùng nhãn
  held-out để chọn prompt, model hoặc cấu hình; nếu dùng thì phải tạo test mới.
- [ ] Gán nhãn doc ID + đoạn nguồn hỗ trợ và answerability, không chỉ một đáp án
  do chính model tạo. Gold phải ánh xạ được sang các cách chunking khác nhau.
- [ ] Có câu trực tiếp, paraphrase/đồng nghĩa tiếng Việt, câu cần nhiều đoạn,
  câu ngoài phạm vi và thông tin hết hiệu lực. Tách bộ test policy/injection khỏi
  điểm chất lượng, tránh gộp mọi thứ thành một tỷ lệ accuracy.
- [ ] So sánh lexical baseline, dense thật và hybrid thật trên cùng corpus,
  query split, quyền và môi trường. Chỉ thay một vài biến để giải thích được kết quả.
- [ ] Đo Recall@5 và MRR cho câu answerable; báo riêng các nhóm câu hỏi.
- [ ] Kiểm tra citation validity bằng máy; đánh giá thủ công mức độ nguồn hỗ trợ
  câu trả lời, độ đúng và abstention. Có rubric và mẫu đã chấm để reviewer kiểm tra.
  LLM-as-judge chỉ là tín hiệu bổ sung, không phải gold duy nhất.
- [ ] Đo latency từng stage và end-to-end, p50/p95, số mẫu, token usage và tỷ lệ lỗi.
  Tách cold start/warm; ghi phần cứng, model/config và concurrency. Chi phí API chỉ
  báo khi có dữ liệu; suy tính phải có công thức/giá/ngày và nhãn estimate.
- [ ] Viết báo cáo gồm cấu hình, kết quả, ít nhất 5 failure cases và cải tiến đã thử.
  Không ép hybrid phải thắng và không đổi gold để che lỗi.

**Hoàn thành khi:** có một báo cáo tái lập với model thật, baseline và held-out,
kèm giới hạn của cỡ mẫu. Không đặt trước các con số thành tích cho CV.
Sau baseline mới chốt ngưỡng chất lượng phù hợp với use case và ghi trước lần chạy
acceptance. Các test truy cập trái phép phải từ chối trong toàn bộ bộ kiểm thử đã
định nghĩa; kết quả này không phải chứng minh an toàn cho mọi đầu vào.

**Bắt đầu ứng tuyển:** dùng demo và báo cáo để nhắm Junior LLM/RAG/AI Backend,
ghi rõ persistence/deployment còn đang hoàn thiện nếu chưa đạt các mốc sau.

## Tuần 4 — Lưu trữ bền và vector search

- [ ] Chọn **PostgreSQL + pgvector** làm một hướng tích hợp SQL và vector storage;
  không triển khai đồng thời thêm Qdrant/Redis chỉ để tăng số công nghệ.
- [ ] Định nghĩa port tối thiểu trong core khi cần; driver/SQL/migrations nằm trong
  adapter của apps. Contract tests chạy được với reference in-memory và adapter thật.
- [ ] Lưu document/version/chunk, embedding space và ACL/revision; có migration,
  unique keys và ingestion idempotency. Không trộn vector khác model/revision.
- [ ] Bảo toàn quyền đọc, thời điểm hiệu lực, từ chối timeline mơ hồ và thu hồi
  quyền hiện có. Lọc quyền ở truy vấn trước khi lấy nội dung và kiểm tra lại trước
  khi trả kết quả; không ANN top-k toàn cục rồi chỉ bỏ nguồn trái quyền ở UI.
- [ ] Bắt đầu exact vector search cho corpus nhỏ nếu phù hợp. Chỉ thêm ANN index
  sau đo đạc; so sánh recall và hiệu năng khi có permission filter.
- [ ] Test restart, duplicate ingest, transaction rollback, sai embedding space,
  revoke/regrant và update quyền trong lúc request đang chạy với database thật.
- [ ] Chạy lại evaluation để phát hiện thay đổi ranking/chất lượng do storage mới.

**Hoàn thành khi:** restart giữ dữ liệu, adapter qua các contract/failure tests,
evaluation không có regression chưa được giải thích và không mất kiểm soát quyền.

## Tuần 5 — Đóng gói và vận hành demo

- [ ] Dockerfile và Compose cho API/database, seed corpus và environment example
  không chứa secret; chỉ rõ cách kết nối Ollama theo môi trường người chạy.
- [ ] Hướng dẫn một quy trình khởi động từ checkout sạch: cấu hình -> migration ->
  seed/index -> API. Không yêu cầu người xem tự tái tạo trạng thái in-memory.
- [ ] JSON logs/trace ID theo request, latency các stage, model/config và usage.
  Không log mặc định secret, toàn bộ prompt hoặc nội dung tài liệu riêng.
- [ ] Readiness, giới hạn concurrency, timeout/cancellation, cleanup tài nguyên và
  thông báo lỗi an toàn. Smoke lỗi dependency và quá tải nhẹ có số đo rõ ràng.
- [ ] Triển khai một môi trường demo có HTTPS, xác thực và quota/budget phù hợp.
  Không lộ database/provider port ra internet; ingestion giới hạn người có quyền.
- [ ] Kiểm tra gọi API từ máy khác, restart và log lỗi thực tế. Nếu không có ngân
  sách hosting ổn định, ghi rõ demo local, cung cấp Compose và video chạy thật;
  không tuyên bố đã deploy cloud.
- [ ] CI offline giữ deterministic; integration với database có service riêng,
  còn live model smoke/eval là lệnh opt-in có cấu hình và giới hạn tài nguyên.

**Hoàn thành khi:** người khác khởi động được từ hướng dẫn và lần theo một request
qua trace. Chỉ công bố mức tải/độ trễ/uptime đã đo; Docker không đồng nghĩa với sandbox
chạy mã người dùng hay bằng chứng hoàn thành các isolation gate của Phase 4.

## Tuần 6 — Portfolio và chuẩn bị phỏng vấn

- [ ] Viết lại phần đầu README: vấn đề -> demo -> cách chạy -> kết quả đo -> giới hạn.
  Giữ lịch sử phase chi tiết trong docs thay vì để nó che mất use case chính.
- [ ] Video 3-5 phút: câu trả lời có nguồn, câu ngoài phạm vi, phân quyền khác nhau,
  một lỗi provider và cách đọc trace. Dùng kết quả thực tế, không dựng output thành tích.
- [ ] Case study ngắn: kiến trúc, lựa chọn model/storage, baseline, lỗi gặp phải,
  cải tiến, trade-off và phần chưa làm. Có hình/sơ đồ một luồng request thực tế.
- [ ] Nhờ 2-3 người thử và ghi phản hồi; xử lý các lỗi lặp lại hoặc ghi rõ giới hạn.
- [ ] Chuẩn bị CV với tên tính năng và số liệu có nguồn trong report, tránh viết
  secure/production-ready/giảm chi phí X% nếu chưa có bằng chứng tương ứng.
- [ ] Chuẩn bị giải thích bằng tiếng Việt và tiếng Anh: embedding/cosine/RRF,
  chunking, precision/recall, dev/held-out, hallucination, abstention, async timeout,
  retry accounting, SQL/vector index, authorization và cách debug một câu sai.
- [ ] Ôn nền tảng ML, xác suất/thống kê, Python/SQL và Git song song; dự án RAG
  không thay thế kiến thức nền hoặc khả năng tự sửa code khi phỏng vấn.

**Hoàn thành khi:** recruiter hiểu bài toán và thấy demo trong vài phút; interviewer
có thể kiểm tra số liệu, chạy lại và hỏi sâu vào các quyết định trong code.

## Tuần 7-8 nếu cần — Một workflow tool calling nhỏ

Chỉ bắt đầu khi các mốc chính đã ổn hoặc JD yêu cầu rõ AI Agent.

- [ ] Một use case hữu ích: model chọn tra cứu chính sách hoặc đọc báo cáo tổng hợp
  từ dataset có nguồn gốc rõ ràng. Nếu báo cáo là synthetic phải hiện nhãn.
- [ ] Tái sử dụng MCP gateway/tool contracts cho một tool chỉ đọc, có schema, policy,
  timeout và giới hạn số bước. Model không quyết định quyền và không được chạy SQL tùy ý.
- [ ] Kiểm thử chọn sai tool, tham số sai, duplicate action, không đủ quyền,
  tool timeout, prompt injection và câu trả lời không khớp kết quả tool.
- [ ] Nếu dùng MinimalHarness, hoàn thiện reservation/accounting cho live dispatch
  và mọi retry trước. Nếu dùng framework, để adapter ở composition root;
  không viết lại core chỉ để thêm tên LangChain/LangGraph vào CV.
- [ ] Có evaluation task completion và failure cases riêng; không dùng cảm nhận
  từ một cuộc hội thoại để kết luận agent hoạt động tốt.

## Những việc tạm hoãn

Real sandbox/untrusted code execution, distributed recovery, multi-agent, semantic
cache, router tự động/fallback, Kubernetes, microservices, fine-tuning, GPU serving
và tích hợp BNPL production không nằm trên đường bắt buộc để ra portfolio này.
Giữ nguyên code/tài liệu hiện có, đánh dấu đúng trạng thái; không gỡ guard hoặc đóng
acceptance gate chưa có bằng chứng. Chỉ mở rộng khi use case, phép đo hoặc JD cụ thể
giải thích được giá trị.

## Quy tắc hoàn thành từng đầu việc

Mọi thay đổi behavior phải có type annotations, test thành công và failure cases,
giữ module boundaries, cập nhật tài liệu và chạy:

```powershell
uv run ruff check .
uv run ruff format --check .
uv run mypy aegis apps
uv run pytest -q
```

Thêm acceptance phù hợp với phần thay đổi: database thật cho persistence, model
thật cho live acceptance, phép đo có provenance cho quality/performance. Offline
tests pass không tự đóng các live gate. Báo rõ lệnh không chạy được; không tự commit/push.

## Các việc làm đầu tiên

1. Chốt corpus và 10 câu smoke có đoạn nguồn kiểm tra thủ công.
2. Kiểm chứng generation và embedding thật bằng cấu hình hiện có, lưu kết quả.
3. Nối một CLI RAG hoàn chỉnh với policy, bounded generation và publication checks.
4. Test lỗi và revoke giữa request, rồi mới thêm API/UI.
5. Bắt đầu dataset có nhãn trước khi tune; không trì hoãn evaluation tới cuối dự án.

## Tham khảo yêu cầu công việc

Các JD dưới đây dùng để tham khảo năng lực cần chứng minh, không phải danh sách
cam kết còn mở tuyển. Kỳ Long và MTI đã hiển thị hết hạn/ngừng nhận hồ sơ lúc đọc.

- [Kỳ Long — Junior AI Engineer, GenAI Applications](https://vn.joboko.com/viec-lam-junior-ai-engineer-genai-applications-xvi6514201):
  RAG, LLM integration, evaluation, tool workflows, Python và observability; mô tả
  chấp nhận 0-2 năm. Đây là ví dụ gần với hướng ứng dụng của lộ trình.
- [MTI — AI Engineer, Junior/Middle](https://vn.linkedin.com/jobs/view/ai-engineer-junior-middle-level-at-mti-technology-4406155489):
  API, LLM/vector storage, cloud deployment và đánh giá; hướng dẫn cấp Junior là 1-3 năm.
- [Ameno — AI Engineer](https://ameno.tech/jobs/ai-engineer-machine-learning-generative-ai/):
  chấp nhận 0,5-2 năm hoặc portfolio mạnh, nhưng công việc nghiêng thêm về training,
  fine-tuning và inference optimization. Đọc JD cụ thể trước khi quyết định học thêm.
