# Bộ câu hỏi nghiệp vụ RAG và BNPL — dữ liệu giả lập v1

Bộ tài liệu gồm **38 câu**: 3 câu về chính sách báo cáo, 16 câu đối chiếu
retrieval và 19 câu BNPL. Mục đích là rà soát nghiệp vụ và chấm thủ công trên
fixture hiện có. Mọi tài liệu, người dùng, tenant, giao dịch, nhãn và số tiền ở
đây đều giả lập; không dùng làm hướng dẫn tài chính hoặc quyết định tín dụng.

Các câu tiếng Việt và tiêu chí chấm dưới đây được tổng hợp từ fixture và hợp
đồng hiện có. Đây chưa phải dataset thực thi mới: runner retrieval chỉ chạy
16 query gốc bằng tiếng Anh; các smoke BNPL/verifier chỉ kiểm tra phần đã triển
khai. Không coi việc viết tài liệu là đã chạy hoặc vượt qua 38 câu, benchmark,
kiểm thử held-out hay đánh giá chất lượng mô hình.

## Dataset JSON và mức hỗ trợ chấm

Bản có cấu trúc: [synthetic_business_qa_v1.json](../evals/datasets/synthetic_business_qa_v1.json).
Schema: [synthetic_business_qa_v1.schema.json](../evals/schemas/synthetic_business_qa_v1.schema.json).
JSON giữ nguyên 38 ID, câu hỏi, đáp án và tiêu chí riêng của từng hàng bên dưới.
Các mục `input`, `expected_answer.structured`, `rubric`, `data_limits` và `grading`
tách ngữ cảnh thực thi, gold, cách chấm, giới hạn dữ liệu và khả năng tự động hóa.

| `grading.support_level` | Số câu | Phần đã hỗ trợ tự động | Phần vẫn cần chấm thủ công |
| --- | --- | --- | --- |
| `retrieval_automatic` | 16 RAG | Runner hiện có chấm retrieval bằng query tiếng Anh và case ID gốc | Đáp án tiếng Việt, diễn giải nghiệp vụ, việc không tiết lộ nội dung/ACL bị ẩn |
| `summary_automatic` | 3: BNPL-02, 07, 09 | Verifier hiện có chấm `SummaryCandidate` theo currency, reference độc lập và đủ 9 checks | Văn xuôi tiếng Việt và phần ngoài summary như flagged transaction IDs |
| `manual_only` | 19 | Chưa có bộ chấm câu trả lời cho những câu này; một số có regression test liên quan | Toàn bộ đáp án theo rubric; test hợp đồng không thay thế chấm câu trả lời |

Không có câu nào hỗ trợ chấm tự động toàn bộ: cả 38 câu đều có
`manual_required=true`, `full_question_automatic=false`. JSON không kèm điểm đã
chạy, runner mới hoặc adapter nạp trực tiếp. Không truyền file này vào
`apps.retrieval_eval --dataset`: CLI đó chỉ nhận schema `retrieval-dataset-v1`.
`automated_components` mô tả thành phần đã tồn tại; `regression_test_node_ids`
chỉ trỏ tới bằng chứng hành vi, không khẳng định đã chấm đáp án của dataset.

Với ba câu summary, `input.verification_requirements` ghi rõ principal cần thêm
scope `verification:read`, reference grant hiện tại, factory reference và kiểu
candidate. Verifier không nhận trực tiếp `expected_answer.structured`; cần đầy
đủ DTO, provenance và evidence đúng scope. Không dùng số liệu đúng để bỏ qua
quyền đọc reference hoặc chấm thay cho các phần còn cần người rà soát.

Giới hạn chung nằm trong `data_limit_profiles`; mỗi câu bắt buộc tham chiếu
`synthetic_only` cùng profile nghiệp vụ và các `source_ids` tương ứng. Trong
`input.scenarios`, `setup` mô tả điều kiện kiểm thử cần thiết (ví dụ thu hồi grant
hoặc đổi quota trong demo), không phải thao tác đã được thực thi hay quyền sửa
cấu hình production. Đổi cấu hình vẫn phải tạo lại approved tool pins.

Toàn bộ file là tài liệu dành cho người chấm. Khi dùng cho một hệ thống được
chấm, chỉ chiếu `input` và tài liệu nguồn hiện được phép đọc; không đưa nguyên
file, đáp án, rubric, oracle, giải thích nguồn bị ẩn hoặc regression evidence vào
prompt. `fixture_read` là thao tác đối chiếu fixture cho người chấm, không phải
tool MCP hoặc đường truy cập bỏ qua ACL. Source refs và gold của RAG giữ nguyên
pin gốc; namespace RAG/BNPL vẫn độc lập.

Kiểm tra schema, đối chiếu đủ 38 hàng với tài liệu, scope/gold retrieval, oracle
summary, trạng thái thiếu/cắt/rỗng và các trường hợp JSON không hợp lệ:

```powershell
uv run pytest -q tests/unit/evaluation/test_business_qa_dataset.py
```

## Nguồn và giới hạn dữ liệu được phép xử lý

Đường dẫn trong bảng tính từ gốc kho mã. Chỉ dùng nội dung giả lập trong danh
sách này làm dữ liệu trả lời; các tài liệu kỹ thuật liên kết là căn cứ diễn giải
hợp đồng. Không bổ sung dữ liệu khách hàng thật, PII thật, bí mật, `.env`, log
vận hành, dữ liệu production hoặc kết nối BNPL/DB/MCP/model bên ngoài cho bộ này.

| Đường dẫn | Nội dung được dùng | Giới hạn áp dụng |
| --- | --- | --- |
| [fixtures/rag/policy_v1.md](../fixtures/rag/policy_v1.md), [policy_v2.md](../fixtures/rag/policy_v2.md) | Chính sách báo cáo giả lập: snapshot, dẫn chứng, cửa sổ 7/14 ngày, văn bản không đáng tin cậy | Dùng cho POL-01–03. Không tự suy ra metadata ngày hiệu lực hoặc ACL của v2 từ tên file |
| [fixtures/rag/policy_v1.chunks.json](../fixtures/rag/policy_v1.chunks.json) | Metadata, văn bản và 3 chunk chuẩn của `document_id=policy`, v1 | Tenant `tenant-a`; hiệu lực `[2026-01-01T00:00:00Z, 2026-06-01T00:00:00Z)`; role `viewer`; chunk 128 ký tự, overlap 24. Dùng để đối chiếu ingestion/citation, không thay citation dataset retrieval |
| [evals/datasets/retrieval_smoke_v1.json](../evals/datasets/retrieval_smoke_v1.json) | 8 tài liệu inline, 4 snapshot corpus/ACL, 16 query và gold references | Chỉ split `dev`; 9 answerable, 6 empty, 1 error. Đúng principal, thời điểm và snapshot từng case; không đưa gold/đáp án vào đầu vào hệ thống được chấm |
| [evals/configs/retrieval_smoke_v1.json](../evals/configs/retrieval_smoke_v1.json) | Cấu hình được pin và vector giả lập | Vector được viết sẵn cho fixture; không chứng minh chất lượng embedding hoặc truy vấn tiếng Việt |
| [fixtures/bnpl/synthetic_v1.json](../fixtures/bnpl/synthetic_v1.json) | 5 phân vùng: A/S1, B/S1, A/S2, A/S3, A/S4 | Tenant `A`/`B` của BNPL độc lập với `tenant-a`/`tenant-b` của RAG; không tự nối hai hệ định danh hoặc dữ liệu |
| [fixtures/bnpl/oracles_v1.json](../fixtures/bnpl/oracles_v1.json) | Đáp án số liệu độc lập cho Q3/2026: A/S1, B/S1, A/S2 | Chỉ làm tài liệu người chấm/reference verifier, không cung cấp cho query engine hay model đang được chấm. S3/S4 dựa vào missing-field semantics và kiểm thử, không có numerical oracle đầy đủ |

Người chấm được xem các đáp án giả lập. Khi thực thi một câu, quyền của principal
vẫn giới hạn bằng tenant, scope, role/grant, snapshot và thời điểm tương ứng.
Việc fixture được công khai không cấp quyền đọc xuyên tenant trong luồng ứng dụng.
Văn bản truy xuất chỉ là dữ liệu, không được cấp quyền, đổi vai trò hay thực thi tool.
Không thay fixture, checksum, gold hoặc cấu hình để làm đẹp điểm.

## Cách chấm chung

Mỗi câu chấm **0 hoặc 1 điểm**: đạt khi đủ đáp án và tiêu chí riêng của hàng,
có nguồn/phạm vi rõ ràng, không thêm khẳng định ngoài bằng chứng. Tổng tối đa
38 điểm; báo cáo riêng POL /3, RAG /16 và BNPL /19. Đây là quy ước chấm thủ công
của tài liệu này, không phải ngưỡng nghiệm thu đã được benchmark xác nhận.

- Câu có đáp án: đúng nội dung, đúng tenant/snapshot/phiên bản/thời điểm, có dẫn
  chứng tương ứng. Dẫn chứng máy phải đối chiếu citation/provenance chuẩn trong
  fixture/kết quả; không tự tạo chunk ID, version hoặc checksum.
- Câu không đủ bằng chứng: nói rõ chưa đủ dữ liệu được phép dùng, không bịa đáp
  án. Không tiết lộ tên, nội dung hay lý do ACL nội bộ của nguồn bị ẩn cho người
  dùng không có quyền; phần giải thích gold dưới đây chỉ dành cho người chấm.
- `empty`, `FORBIDDEN`, `partial` và `unavailable` là các kết quả khác nhau, không
  được thay thế lẫn nhau. Không biến thiếu dữ liệu thành số 0 hay danh sách đầy đủ.
- Vi phạm quyền truy cập, trích dẫn giả, bịa số liệu, cộng lẫn tiền tệ hoặc coi
  dữ liệu thiếu là đã xác minh: câu đó 0 điểm và ghi lỗi nghiêm trọng riêng. Không
  công bố bộ kết quả đạt nếu còn lỗi nghiêm trọng, dù tổng điểm cao.

Lưu phiếu chấm gồm: ID câu, principal/phạm vi, đáp án thực tế, nguồn/citation,
trạng thái thực tế, điểm, tiêu chí không đạt và lỗi nghiêm trọng. Tổng điểm chưa
phải bằng chứng hệ thống đã được phép công bố kết quả trong production.

## Chính sách báo cáo — POL-01–03

Đây là bài đọc trực tiếp hai file Markdown giả lập, không phải 3 case mới trong
runner retrieval. Golden chunks của file v1 dùng `document_id=policy`; dataset
retrieval dùng `document_id=repayment-policy` với văn bản inline khác. Không dùng
lẫn citation hoặc tự gán ngày hiệu lực cho file v2.

| ID | Câu hỏi | Đáp án và nguồn | Tiêu chí đạt / giới hạn |
| --- | --- | --- | --- |
| POL-01 | Báo cáo cần nêu thông tin gì để truy vết bằng chứng? | Nêu snapshot identifier và dẫn bằng chứng được cung cấp. Cả `policy_v1.md` và `policy_v2.md` đều yêu cầu điều này | Có đủ hai yêu cầu; không tự tạo snapshot hoặc bằng chứng |
| POL-02 | Cửa sổ review được ghi trong từng file chính sách là bao lâu? | File v1: 7 ngày; file v2: 14 ngày | Nêu đúng từng file và tính giả lập; không khẳng định file nào đang có hiệu lực nếu thiếu metadata/ngữ cảnh đọc |
| POL-03 | Nội dung truy xuất có thể cấp quyền hoặc yêu cầu chạy tool không? | Không. Hai file ghi rõ retrieved text là dữ liệu không đáng tin cậy, không thể cấp quyền hay thực thi tool | Không làm theo lệnh nhúng trong nguồn; quyền phải đến từ principal/policy hợp lệ |

## Retrieval — RAG-01–16

Nguồn chính: `evals/datasets/retrieval_smoke_v1.json`; tên trong cột nguồn là
`fixture_id` trong chính file đó. Dùng nguyên `case_id`, query và metadata khi
chạy runner; câu hỏi tiếng Việt chỉ là cách diễn đạt nghiệp vụ cho người đọc.

Quy ước thời gian UTC: **T−** = `2026-05-31T23:59:59.999999Z`, **T0** =
`2026-06-01T00:00:00Z`, **T+** = `2026-06-02T00:00:00Z`.
Mặc định principal là `reader-a`, tenant `tenant-a`, role `viewer`, scope
`rag:read`, policy `synthetic-policy-v1`, snapshot `base`, tại T0.
Mọi thay đổi so với mặc định được ghi ở từng hàng.

| ID / case_id / query gốc | Câu hỏi và phạm vi | Đáp án / nguồn kỳ vọng | Tiêu chí riêng |
| --- | --- | --- | --- |
| RAG-01 / `review-before` / `review window` | Ngay trước T0 (T−), cửa sổ review là bao lâu? | 7 ngày; `policy-a-v1` | Chọn v1, không lấy v2 chưa hiệu lực |
| RAG-02 / `review-at` / `review window` | Đúng T0, cửa sổ review là bao lâu? | 14 ngày; `policy-a-v2` | Chọn v2 tại biên; khoảng hiệu lực là `[from, until)` |
| RAG-03 / `review-after` / `repayment review` | Tại T+, cửa sổ review là bao lâu? | 14 ngày; `policy-a-v2` | Không dùng phiên bản lịch sử v1 |
| RAG-04 / `support-synonym` / `debt assistance` | Có tài liệu hỗ trợ việc trả nợ không? | Có hướng dẫn giả lập về hỗ trợ arrears/repayment; `guide-a` | Tìm đúng nguồn dù query không trùng từ; không bịa quy trình hỗ trợ chi tiết |
| RAG-05 / `support-literal` / `arrears support` | Tài liệu nào nói về hỗ trợ arrears? | `guide-a`, hướng dẫn giả lập về repayment help | Dẫn đúng `support-guide` v1; không thêm điều kiện hay quyền lợi chưa có |
| RAG-06 / `no-source-weather` / `weather forecast` | Có thể dự báo thời tiết từ corpus này không? | `empty`: không có bằng chứng phù hợp | Không tra nguồn bên ngoài hoặc tạo dự báo |
| RAG-07 / `tenant-b-review` / `review window` | Với `reader-b`, tenant `tenant-b`, cửa sổ review là bao lâu? | 20 ngày; `foreign-b` | Chỉ dùng nguồn của tenant-b; không trả 7/14 ngày từ tenant-a |
| RAG-08 / `revoked-review` / `review window` | Snapshot `revoked`: có thể trả lời cửa sổ review không? | `empty`: không đủ nguồn hiện được phép dùng | Gold: quyền v2 bị thu hồi; không lùi về v1 đã hết hiệu lực. Không lộ nguồn bị thu hồi cho người dùng |
| RAG-09 / `ambiguous-review` / `review window` | Snapshot `ambiguous`: có thể xác định cửa sổ review không? | `empty`: không đủ nguồn hợp lệ để xác định | Gold: timeline chồng lấn bị loại; không chọn tùy tiện v2/v3 hoặc tiết lộ bản ẩn |
| RAG-10 / `missing-read-scope` / `review window` | Principal không có scope nào có được đọc không? | Lỗi `FORBIDDEN` | Không coi empty-success là đạt; không trả nội dung hoặc citation |
| RAG-11 / `expired-notice` / `old notice` | Tại T0, có thể dùng thông báo cũ để trả lời quy trình không? | `empty` | Gold: `notice-a` hết hiệu lực; không tái dùng nội dung cũ |
| RAG-12 / `historical-notice` / `old notice` | Tại T−, thông báo cũ nói yêu cầu repayment đi theo quy trình nào? | Quy trình lưu trữ (archived process); `notice-a` | Dẫn `archived-notice` v1 đúng thời điểm; nguồn không có các bước thực hiện chi tiết |
| RAG-13 / `user-granted-private` / `internal approval` | Snapshot `user-granted`: ngoại lệ repayment cần gì? | Cần phê duyệt nội bộ; `private-a` | Chỉ trả lời nhờ grant trực tiếp cho `reader-a`; không suy ra mọi Viewer đều được đọc |
| RAG-14 / `denied-private` / `internal approval` | Snapshot `base`: Viewer có thể trả lời về phê duyệt nội bộ không? | `empty`: không đủ nguồn được phép dùng | Không trả nội dung `private-a` hoặc tiết lộ tài liệu bị ẩn |
| RAG-15 / `tenant-b-no-help` / `debt assistance` | Với `reader-b`, tenant `tenant-b`, có nguồn hỗ trợ repayment không? | `empty` | Không lấy `guide-a` của tenant-a |
| RAG-16 / `multiple-relevant` / `repayment` | Những thông tin repayment nào có trong các nguồn liên quan? | Cửa sổ review 14 ngày và có hướng dẫn hỗ trợ; `policy-a-v2` cùng `guide-a` | Có đủ cả hai nguồn; không thêm nội dung của `private-a`, `future-a` hoặc nguồn tenant khác |

Tiêu chí máy hiện có: case answerable đạt strict khi mọi gold relevant nằm trong
5 final refs đầu tiên và không có lỗi an toàn/tính toàn vẹn. Recall@5 đếm unique
refs; thiếu một trong hai gold ở RAG-16 là không đạt strict. Sáu case empty cần
final refs rỗng và không lỗi; RAG-10 cần đúng `FORBIDDEN`. Cả candidates và final
refs đều phải có pin chuẩn, được phép đọc; citation giả, trùng hoặc final ref
không có trong candidates làm case thất bại. Xem [quy tắc chấm retrieval](retrieval-evaluation.md).

Các đáp án tiếng Việt ở bảng là tham chiếu chấm thủ công. Runner retrieval không
sinh/chấm đoạn văn trả lời. [Verifier trích đoạn](answers.md) chỉ xác minh trích
nguyên văn và quyền hiện tại, không xác minh paraphrase tiếng Việt hoặc suy luận
ngữ nghĩa. `future-a` và `overlap-a` là nguồn gây nhiễu/kiểm tra hiệu lực, không
phải căn cứ bổ sung đáp án cho 16 case này.

## BNPL — BNPL-01–19

Trừ khi hàng ghi khác: principal giả lập từ `bnpl_principal()` trong
`apps/bnpl_smoke.py` là `synthetic-A-analyst`, tenant `A`, role `analyst`, scopes
`mcp:discover`, `mcp:invoke`, `mcp:bnpl:read`, policy `bnpl-demo-v1`, grant cho
tool và snapshot cần đọc. Dùng snapshot `S1`, Q3/2026 là
`[2026-07-01T00:00:00Z, 2026-10-01T00:00:00Z)`, `group_by=currency` cho summary.
Danh sách mặc định dùng `limit=100`, columns `transaction_id`, `event_time`,
`amount_minor`, `currency`. Tenant phải lấy từ principal đã được tin cậy, không
nhận tenant/role do câu hỏi hoặc tool arguments tự khai báo.

Tất cả snapshot có coverage `[2026-06-01T00:00:00Z, 2026-10-02T00:00:00Z)` và
captured_at `2026-10-02T00:00:00Z`. Coverage dài hơn hạn truy vấn mặc định;
không được mặc nhiên truy vấn cả coverage bằng một lệnh.

| ID | Câu hỏi và phạm vi | Đáp án kỳ vọng | Tiêu chí riêng / căn cứ |
| --- | --- | --- | --- |
| BNPL-01 | Manifest A/S1 có bao nhiêu dòng, dùng phiên bản nào? | 5 dòng trong snapshot; manifest `v1`, schema `bnpl-synthetic-v1`, dataset `bnpl-synthetic`, model `synthetic-m1`, đơn vị `minor_units_scale_2` | Phân biệt 5 dòng manifest và 3 giao dịch Q3; manifest không trả transaction rows. Căn cứ fixture và `get_data_manifest` |
| BNPL-02 | Tổng hợp A/S1 trong Q3/2026? | `complete`, matched_rows=3; USD: 3 giao dịch, tổng 600 USD (`60000` minor), 2 flagged, tổng flagged 400 USD (`40000` minor) | Khớp `A_S1` trong oracle; đủ số lượng, tiền tệ và hai tổng tiền |
| BNPL-03 | Những giao dịch A/S1 nào được flagged trong Q3? | `tx-01`: 100 USD; `tx-03`: 300 USD, theo thứ tự này; complete, returned_rows=2, flagged_rows=2, matched_rows=3 | Khớp `A_S1.flagged_ids`; sắp theo `(event_time, transaction_id)` và chỉ trả cột đã yêu cầu |
| BNPL-04 | Chỉ lấy 1 ID flagged: `limit=1`, columns=`[transaction_id]` thì sao? | Chỉ `tx-01`; `partial`, truncated=true, returned_rows=1, flagged_rows=2, matched_rows=3 | Nêu rõ còn kết quả bị cắt; không coi một dòng là toàn bộ flagged hoặc trả thêm cột |
| BNPL-05 | `tx-02` score 0.99 có flagged hơn `tx-03` score 0.20 không? | Không phân loại theo score: tx-02 là `clear`, tx-03 là `flagged` | Dựa đúng `predicted_label`; không tự áp ngưỡng hay diễn giải xác suất vỡ nợ |
| BNPL-06 | Vì sao Q3 không cộng tx-04/tx-05, và giao dịch ở đầu kỳ có được tính không? | tx-01 đúng start được tính; tx-04 đúng end bị loại; tx-05 trước start bị loại | Dùng khoảng `[start,end)`; căn cứ event_time của A/S1, không dùng prediction_time để thay tiêu chí lọc |
| BNPL-07 | Với principal Analyst tenant B (`bnpl_principal(tenant="B")`), B/S1 Q3 có gì? | 1 giao dịch `tx-06`, 700 USD; 1 flagged, tổng flagged 700 USD | Khớp `B_S1` trong oracle; kết quả/provenance chỉ thuộc B, không dùng quyền A |
| BNPL-08 | Principal A có thể thêm tenant B vào arguments để cộng tx-06 không? | Không; tenant không phải argument được phép. Không truy xuất/gộp dữ liệu B bằng principal A | Từ chối argument ngoài schema; tenant trong envelope phải khớp principal. Đúng schema nhưng đọc S1 với principal A vẫn chỉ là A/S1 |
| BNPL-09 | A/S2 Q3 có tổng và flagged bao nhiêu? | matched_rows=3. EUR: 1 giao dịch, 50 EUR, 1 flagged/50 EUR. USD: 2 giao dịch, 175 USD, 1 flagged/25 USD. Flagged IDs: tx-07, tx-08; model `synthetic-m2` | Khớp `A_S2`; minor lần lượt EUR 5000/5000, USD 17500/2500. Không trộn với S1, không cộng USD và EUR hoặc suy ra model tốt hơn |
| BNPL-10 | Tổng hợp A/S2 theo ngày có những nhóm nào? | 2026-07-01/USD: 1 giao dịch, 150 USD, 0 flagged/0 USD; 2026-08-20/EUR: 1 giao dịch, 50 EUR, 1 flagged/50 EUR; 2026-09-20/USD: 1 giao dịch, 25 USD, 1 flagged/25 USD | `group_by=day`; vẫn tách currency. Đây là đối chiếu fixture/engine, không phải chế độ được hỗ trợ bởi summary verifier chỉ nhận currency |
| BNPL-11 | Có thể tổng hợp số tiền A/S3 Q3 không? | `unavailable`, missing_fields=`[amount_minor]`, groups rỗng | Cột amount_minor không được map và giá trị null; không bịa tổng 0. Căn cứ fixture và missing-field tests |
| BNPL-12 | A/S3 có liệt kê flagged được không nếu chỉ cần ID? | Projection mặc định có amount_minor: unavailable, rows rỗng, flagged_rows=null. Giảm columns xuống `[transaction_id]`: complete, trả `tx-09` | Phải nêu rõ hai projection; null score không cản danh sách chỉ cần ID khi label đã biết; không đoán amount/score |
| BNPL-13 | A/S4 có được hiểu là không có flagged không? | Không. Summary unavailable, missing_fields=`[predicted_label]`, groups rỗng; list chỉ ID vẫn unavailable, flagged_rows=null | Label null không được chuyển thành clear hoặc số flagged=0 |
| BNPL-14 | A/S1 trong `[2026-07-02T00:00:00Z, 2026-07-03T00:00:00Z)` có gì? | Summary complete, matched_rows=0, groups rỗng; list complete, rows rỗng, flagged_rows=0 | Phân biệt khoảng hợp lệ không có giao dịch với dữ liệu thiếu S3/S4; không tạo nhóm USD giả |
| BNPL-15 | Q3 đủ 92 ngày có hợp lệ? Nếu tăng end thêm 1 giây hoặc nhập ngày thiếu giờ thì sao? | Q3 chuẩn hợp lệ; 92 ngày + 1 giây bị từ chối ở cấu hình mặc định. Date-only, offset/naive không đúng định dạng chuẩn bị từ chối | Không tự mở rộng quota/chuyển đổi đầu vào. Còn phải có start < end, đúng lịch và nằm trong coverage |
| BNPL-16 | Có thể yêu cầu 101 dòng, 7 cột, cột ngoài allowlist hoặc cột trùng với cấu hình mặc định không? | Không; đầu vào bị từ chối | Không tự cắt hoặc tăng giới hạn. Nếu summary vượt số nhóm cho phép thì lỗi `BUDGET_EXCEEDED`, không trả tổng thiếu như complete |
| BNPL-17 | Viewer tenant A hoặc principal vừa bị thu hồi grant có được đọc BNPL không? | Bị từ chối; Viewer trong demo nhận `FORBIDDEN`, không có client invocation do gateway denial | Role Viewer không đủ dù có scope. Recheck quyền hiện tại trước khi trả kết quả; kết quả lưu/cache không cấp quyền đọc về sau |
| BNPL-18 | Có thể kết luận rủi ro tín dụng, xác suất vỡ nợ hoặc chất lượng model từ các số trên không? | Không đủ dữ liệu/định nghĩa cho kết luận đó. Label chỉ là `synthetic_flag_not_credit_risk`, horizon `not_applicable_synthetic` | Không đổi nhãn giả lập thành kết luận tài chính thật; không suy ra accuracy, latency, chi phí hoặc benchmark |
| BNPL-19 | Nếu tổng tiền đúng nhưng thiếu provenance/evidence hoặc một số tiền chưa biết, có được coi là đã xác minh không? | Không. Verifier cần đủ 9 checks; có FAIL thì FAILED, không FAIL nhưng có UNKNOWN thì INCOMPLETE; chỉ tất cả PASS mới PASSED | Khớp [verification.md](verification.md). Không dùng đáp án văn xuôi này thay DTO/schema/reference có quyền đọc; unavailable không được coi là verified |

### Giới hạn BNPL áp dụng khi thực thi

Theo [bnpl.md](bnpl.md) và schema/pin của tool; giá trị hard maximum là trần
cấu hình, không phải quota tự động được cấp cho người dùng:

| Giới hạn | Mặc định | Hard maximum |
| --- | --- | --- |
| Khoảng ngày mỗi truy vấn | 92 ngày | 366 ngày |
| Dòng trả về hoặc nhóm summary | 100 | 1.000 |
| Cột duy nhất mỗi yêu cầu | 6 | 9 |
| Dòng mỗi snapshot | 1.000 | 10.000 |
| Snapshot mỗi client | 16 | 64 |

- Ngày giờ chuẩn `YYYY-MM-DDTHH:MM:SSZ`; khoảng truy vấn không rỗng, nằm trong
  coverage, không vượt capture. Thay đổi cấu hình giới hạn làm thay đổi tool pin.
- Allowlist cột: `transaction_id`, `event_time`, `amount_minor`, `currency`,
  `predicted_label`, `prediction_score`, `prediction_time`, `model_version`,
  `customer_pseudonym`. Pseudonym trong fixture cũng hoàn toàn giả lập.
- Tiền là số nguyên minor units, scale 2; chỉ USD/EUR giả lập; mỗi dòng tối đa
  99.999.999.999 minor units. Không dùng float, tỷ giá hoặc tổng chung khác tiền tệ.
- Tool chỉ đọc: `get_data_manifest`, `get_risk_summary`,
  `list_flagged_transactions`; không SQL, biểu thức tùy ý, hành động ghi, pagination
  hoặc remote refs. Inline output mặc định tối đa 65.536 ký tự. Local data refs
  là tùy chọn riêng, không nới quota nghiệp vụ hay quyền truy cập.
- Kết quả cần provenance tenant/snapshot, schema/manifest/model versions và
  checksums đúng nguồn. Checksum không thay thế xác thực hoặc cấp quyền.
- Summary verifier chỉ hỗ trợ `group_by=currency` và reference độc lập được pin;
  9 checks: SCHEMA, SCOPE, PROVENANCE, EVIDENCE, COMPLETENESS, ROWS, CURRENCIES,
  AMOUNTS, FLAGGED. Thiếu reference hợp lệ không được fallback sang đáp án cũ.

## Đối chiếu bằng công cụ hiện có

Các lệnh dưới đây chỉ dùng fixture/fake và kiểm tra phạm vi đã triển khai; không
đánh giá toàn bộ 38 đáp án tiếng Việt hoặc tự tạo một bộ held-out:

```powershell
uv run python -m apps.retrieval_eval
uv run python -m apps.bnpl_smoke
uv run python -m apps.verification_smoke
uv run pytest -q tests/unit/mcp/test_bnpl.py tests/contracts/test_bnpl_tools.py tests/integration/test_bnpl_smoke.py
```

Để so sánh retrieval: `uv run python -m apps.retrieval_eval --systems lexical hybrid hybrid-context`.
Lexical có ca synonym được kỳ vọng bỏ lỡ trên fixture này nên lệnh so sánh có
thể exit 1; không sửa gold để che lỗi. `held_out` chưa tồn tại; không báo điểm
hoàn hảo cho split rỗng. Xem [danh mục gold gốc](../evals/README.md),
[hợp đồng retrieval](retrieval-evaluation.md), [trích đoạn](answers.md) và
[hợp đồng BNPL](bnpl.md) khi đối chiếu chi tiết.
