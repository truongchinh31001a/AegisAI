"use client";

import {
  Activity,
  ArrowRight,
  Check,
  CircleAlert,
  Cpu,
  FlaskConical,
  RefreshCw,
  Server,
  ShieldCheck,
} from "lucide-react";
import Link from "next/link";
import { RecoveryStatus } from "./recovery-status";
import { readinessLabel, useServices } from "./service-provider";

export function SystemStatus() {
  const { health, readiness, checking, checkedAt, refresh } = useServices();
  const ready = readiness?.status === "ready";
  const initial = !checkedAt;
  return (
    <div className="standard-page">
      <section className="page-heading">
        <div>
          <div className="eyebrow">QUAN SÁT & KẾT NỐI</div>
          <h1>Trạng thái hệ thống</h1>
          <p>Thông tin trực tiếp từ API và mô hình cục bộ của bạn.</p>
        </div>
        <button
          className="secondary-button"
          disabled={checking}
          onClick={refresh}
        >
          <RefreshCw size={15} className={checking ? "spin" : ""} />
          {checking ? "Đang kiểm tra" : "Kiểm tra lại"}
        </button>
      </section>
      <div
        className={`system-banner ${ready && health ? "healthy" : ""}`}
        role="status"
      >
        <span className="system-banner-icon">
          {ready && health ? <ShieldCheck size={26} /> : <Activity size={26} />}
        </span>
        <div>
          <h2>
            {ready && health
              ? "Sẵn sàng cho câu hỏi tiếp theo."
              : readinessLabel(readiness, initial)}
          </h2>
          <p>
            {ready && health
              ? "API đang hoạt động và mô hình đã hoàn tất kiểm tra readiness."
              : initial
                ? "Đang kiểm tra kết nối API và trạng thái warm-up của mô hình."
                : "Bạn vẫn có thể soạn câu hỏi. Mô hình cần sẵn sàng trước khi gửi."}
          </p>
          <RecoveryStatus />
        </div>
        {ready && health && (
          <Link href="/" className="primary-button">
            Mở trợ lý <ArrowRight size={16} />
          </Link>
        )}
      </div>
      <div className="status-cards">
        <section className="status-card">
          <div className="status-card-top">
            <span className="status-card-icon">
              <Server size={22} />
            </span>
            <span className={`service-pill ${health ? "ok" : ""}`}>
              {initial
                ? "Đang kiểm tra"
                : health
                  ? "Đang hoạt động"
                  : "Chưa kết nối"}
            </span>
          </div>
          <h2>API backend</h2>
          <p>Dịch vụ xử lý yêu cầu của AegisAI.</p>
          <dl>
            <div>
              <dt>Dịch vụ</dt>
              <dd>{health?.service ?? "Chưa có dữ liệu"}</dd>
            </div>
            <div>
              <dt>Phiên bản</dt>
              <dd>{health ? `v${health.version}` : "—"}</dd>
            </div>
            <div>
              <dt>Liveness</dt>
              <dd>
                <code>GET /health</code>
              </dd>
            </div>
          </dl>
        </section>
        <section className="status-card">
          <div className="status-card-top">
            <span className="status-card-icon">
              <Cpu size={22} />
            </span>
            <span className={`service-pill ${ready ? "ok" : ""}`}>
              {initial ? "Đang kiểm tra" : ready ? "Sẵn sàng" : "Chưa sẵn sàng"}
            </span>
          </div>
          <h2>Mô hình Ollama</h2>
          <p>Readiness của generation và embedding.</p>
          <dl>
            <div>
              <dt>Trạng thái</dt>
              <dd>{readiness?.status ?? "Chưa có dữ liệu"}</dd>
            </div>
            <div>
              <dt>Mã lỗi</dt>
              <dd>{readiness?.error_code ?? "—"}</dd>
            </div>
            <div>
              <dt>Readiness</dt>
              <dd>
                <code>GET /ready</code>
              </dd>
            </div>
          </dl>
        </section>
      </div>
      <div className="last-checked">
        <span className={`status-dot ${checking ? "checking" : "ready"}`} />
        {checkedAt
          ? `Cập nhật lúc ${checkedAt.toLocaleTimeString("vi-VN")} · Tự kiểm tra mỗi 15 giây, mỗi 3 giây khi warm-up`
          : "Đang lấy trạng thái lần đầu…"}
      </div>
      <div className="system-info-grid">
        <section className="content-card">
          <div className="section-icon-heading">
            <CircleAlert size={19} />
            <h2>Nếu mô hình chưa sẵn sàng</h2>
          </div>
          <ol className="setup-steps">
            <li>
              <span>1</span>
              <p>
                Kiểm tra Ollama đang chạy và đã cài các model cấu hình trong
                backend.
              </p>
            </li>
            <li>
              <span>2</span>
              <p>
                Chờ warm-up hoàn tất. Giao diện sẽ tự cập nhật khi mô hình sẵn
                sàng.
              </p>
            </li>
            <li>
              <span>3</span>
              <p>
                Nếu trạng thái là <code>failed</code>, API sẽ tự kiểm tra và
                warm-up lại. Giữ Ollama hoạt động và chờ trạng thái sẵn sàng.
              </p>
            </li>
          </ol>
          <Link className="context-link" href="/guide">
            Xem hướng dẫn đầy đủ <ArrowRight size={14} />
          </Link>
        </section>
        <section className="content-card scope-card">
          <div className="section-icon-heading">
            <FlaskConical size={19} />
            <h2>Phạm vi đang hoạt động</h2>
          </div>
          <ul className="scope-list">
            <li>
              <Check size={16} />
              Hỏi đáp văn bản từng câu với Ollama
            </li>
            <li>
              <Check size={16} />
              Kiểm tra liveness và model readiness
            </li>
            <li>
              <Check size={16} />
              Hiển thị token khi có số đo từ API
            </li>
          </ul>
          <p className="scope-note">
            Readiness thể hiện tình trạng kỹ thuật. Chất lượng câu trả lời và
            nghiệm thu production vẫn đang mở.
          </p>
        </section>
      </div>
    </div>
  );
}
