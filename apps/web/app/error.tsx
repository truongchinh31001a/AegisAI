"use client";

import { CircleAlert, RefreshCw } from "lucide-react";

export default function ErrorPage({
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  return (
    <div className="empty-state">
      <CircleAlert size={32} />
      <h1>Không thể hiển thị trang lúc này.</h1>
      <p>Vui lòng tải lại nội dung để tiếp tục.</p>
      <button className="primary-button" onClick={reset}>
        <RefreshCw size={16} /> Thử lại
      </button>
    </div>
  );
}
