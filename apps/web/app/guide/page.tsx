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
          <span>✦</span>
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
            <h2>Dữ liệu trong phiên</h2>
          </div>
          <p>
            Các câu hỏi và câu trả lời chỉ được giữ trong bộ nhớ tab. Tải lại
            trang, chuyển sang trang khác hoặc chọn “Câu hỏi mới” sẽ xóa nội
            dung hiển thị.
          </p>
          <p>
            Mỗi câu hỏi là một yêu cầu độc lập. Mô hình không nhận lịch sử hội
            thoại, kể cả khi bạn thấy các câu trước trên màn hình.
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
