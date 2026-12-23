"use client";

import { useEffect, useState } from "react";
import { useServices } from "./service-provider";

function Countdown({ deadline }: { deadline: number }) {
  const [now, setNow] = useState(() => performance.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(performance.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  const seconds = Math.max(0, Math.ceil((deadline - now) / 1000));
  return (
    <span aria-live="off">
      {seconds > 0
        ? `Thử tiếp sau ${seconds} giây`
        : "Đang chờ cập nhật lượt thử tiếp…"}
    </span>
  );
}

export function RecoveryStatus() {
  const { readiness, nextRetryAt } = useServices();
  const recovery = readiness?.recovery;
  if (
    !recovery ||
    !(
      readiness.status === "failed" ||
      (readiness.status === "warming" && recovery.retry_in_progress)
    )
  )
    return null;
  return (
    <div
      className="recovery-status"
      role="status"
      aria-label="Tiến trình tự phục hồi"
    >
      <span>Số lần thử lại: {recovery.retry_count}</span>
      {recovery.retry_in_progress ? (
        <span>Đang warm-up lại…</span>
      ) : nextRetryAt != null ? (
        <Countdown key={nextRetryAt} deadline={nextRetryAt} />
      ) : (
        <span>Đang chờ lịch thử tiếp…</span>
      )}
    </div>
  );
}
