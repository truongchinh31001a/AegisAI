import type { Metadata } from "next";
import Link from "next/link";
import {
  ArrowRight,
  BookOpen,
  Check,
  CircleAlert,
  Lightbulb,
  LockKeyhole,
  MessageSquare,
  ShieldCheck,
  Sparkles,
} from "lucide-react";

export const metadata: Metadata = { title: "Hướng dẫn sử dụng" };

export default function GuidePage() {
  return (
    <div className="standard-page guide-page">
      <section className="page-heading">
        <div>
          <div className="eyebrow">LÀM QUEN VỚI AEGISAI</div>
          <h1>Mỗi câu hỏi, một khởi đầu.</h1>
          <p>Một vài điều giúp bạn khám phá workspace hiệu quả hơn.</p>
        </div>
        <span className="guide-book">
          <BookOpen size={30} strokeWidth={1.3} />
        </span>
      </section>
      <section className="guide-hero">
        <div className="eyebrow">BẮT ĐẦU TRONG VÀI BƯỚC</div>
        <h2>
          Từ điều bạn tò mò
          <br />
          đến một góc nhìn mới.
        </h2>
        <p>
          Đặt câu hỏi bằng tiếng Việt và nhận phản hồi từ mô hình Ollama đã được
          cấu hình trên máy của bạn.
        </p>
        <Link className="primary-button" href="/">
          Đặt câu hỏi đầu tiên <ArrowRight size={16} />
        </Link>
        <span className="guide-hero-art" aria-hidden="true">
          <MessageSquare size={110} strokeWidth={0.65} />
          <Sparkles size={28} aria-hidden="true" />
        </span>
      </section>
      <div className="guide-grid">
        <section className="content-card">
          <div className="section-icon-heading">
            <Lightbulb size={19} />
            <h2>Để có câu trả lời hữu ích</h2>
          </div>
          <ol className="setup-steps">
            <li>
              <span>1</span>
              <p>Nêu câu hỏi cụ thể, kèm mục tiêu và bối cảnh cần thiết.</p>
            </li>
            <li>
              <span>2</span>
              <p>
                Yêu cầu định dạng bạn muốn: danh sách, ví dụ, email hoặc bản tóm
                tắt.
              </p>
            </li>
            <li>
              <span>3</span>
              <p>
                Đọc lại và đối chiếu thông tin quan trọng với nguồn đáng tin
                cậy.
              </p>
            </li>
          </ol>
          <div className="example-prompt">
            “Giải thích AI tạo sinh cho người mới, dùng một ví dụ gần gũi và tóm
            tắt trong 5 ý.”
          </div>
        </section>
        <section className="content-card">
          <div className="section-icon-heading">
            <MessageSquare size={19} />
            <h2>Cách sử dụng khung hỏi đáp</h2>
          </div>
          <ul className="guide-facts">
            <li>
              <kbd>Enter</kbd>
              <span>Gửi câu hỏi khi mô hình sẵn sàng.</span>
            </li>
            <li>
              <kbd>Shift + Enter</kbd>
              <span>Thêm dòng mới trong câu hỏi.</span>
            </li>
            <li>
              <strong>4.000 ký tự</strong>
              <span>Giới hạn cho mỗi câu hỏi.</span>
            </li>
            <li>
              <strong>90 giây</strong>
              <span>Deadline xử lý ở API, gồm readiness và generation.</span>
            </li>
          </ul>
          <p className="scope-note">
            Nút dừng hủy chờ ở trình duyệt. Máy chủ hoặc mô hình có thể vẫn đang
            xử lý; giao diện không bảo đảm dừng inference.
          </p>
        </section>
      </div>
      <div className="guide-grid">
        <section className="content-card">
          <div className="section-icon-heading">
            <LockKeyhole size={19} />
            <h2>Lịch sử trò chuyện</h2>
          </div>
          <p>
            Hội thoại và bản nháp được lưu trên trình duyệt này, giữ lại sau khi
            tải trang. Chọn hội thoại trong sidebar để mở lại, “Hội thoại mới”
            để bắt đầu riêng hoặc biểu tượng thùng rác để xóa. Ô tìm kiếm hỗ trợ
            tìm tên và nội dung không dấu; nút bút chì cho đổi tên dài 1–80 ký
            tự. Chọn Lưu/Enter để lưu, Hủy/Escape để bỏ thay đổi. Tên mới giữ
            sau khi tải lại trang. Bấm biểu tượng ghim để đưa hội thoại lên đầu
            danh sách, bấm lại để bỏ ghim; lựa chọn giữ sau khi tải lại trang.
            Dữ liệu không đồng bộ giữa thiết bị; xóa dữ liệu trình duyệt sẽ mất
            lịch sử.
          </p>
          <p>
            Dùng “Xuất JSON” dưới lịch sử để sao lưu nội dung, tên, ghim và bản
            nháp. “Nhập JSON” cho chọn file, xem số hội thoại rồi xác nhận nhập
            bổ sung; không ghi đè hội thoại hiện có. File chỉ xử lý trên trình
            duyệt và chứa nội dung dạng văn bản. Lượt dở trong file không tự gửi
            lại cho Ollama.
          </p>
          <p>
            Ollama được cấu hình cửa sổ 8.192 token. Mỗi câu hỏi nhận tối đa 12
            lượt hỏi–đáp hoàn chỉnh gần nhất trong cùng hội thoại; tổng lịch sử
            và câu hỏi mới tối đa 12.000 ký tự. Đây là giới hạn ký tự, khác cửa
            sổ token của mô hình. Hội thoại dài có thể mất ngữ cảnh cũ; lượt lỗi
            hoặc bị hủy không được gửi lại. Lưu tối đa 30 hội thoại và 100 lượt
            mỗi hội thoại; giao diện cảnh báo khi không lưu được.
          </p>
          <p>
            Để lưu hoặc chia sẻ một hội thoại, mở hội thoại đó và chọn “Xuất
            Markdown” ở thanh trên khung hỏi–đáp (biểu tượng tải xuống trên
            mobile). File gồm các lượt đã gửi và trạng thái tại thời điểm xuất;
            bản nháp chưa gửi vẫn được giữ riêng trong trình duyệt.
          </p>
          <p className="scope-note">
            Chỉ dùng cục bộ với dữ liệu thử nghiệm không nhạy cảm. Backend demo
            chưa có xác thực người dùng production.
          </p>
        </section>
        <section className="content-card">
          <div className="section-icon-heading">
            <ShieldCheck size={19} />
            <h2>Hiểu đúng bản thử nghiệm</h2>
          </div>
          <ul className="scope-list">
            <li>
              <Check size={16} />
              Sinh văn bản với Ollama đã cấu hình.
            </li>
            <li>
              <Check size={16} />
              Usage giữ trạng thái chưa biết khi API trả null.
            </li>
            <li>
              <CircleAlert size={16} />
              Chưa kết nối tài liệu, RAG, BNPL hay công cụ.
            </li>
            <li>
              <CircleAlert size={16} />
              Mọi câu trả lời đều chưa được xác minh.
            </li>
          </ul>
          <p className="scope-note">
            AegisAI chưa production-ready. Kiểm thử phần mềm và trạng thái ready
            không thay thế nghiệm thu chất lượng nghiệp vụ.
          </p>
        </section>
      </div>
      <div className="guide-footer">
        <span>
          <span className="status-dot ready" /> Sẵn sàng khám phá?
        </span>
        <Link href="/system">
          Kiểm tra hệ thống <ArrowRight size={15} />
        </Link>
      </div>
    </div>
  );
}
