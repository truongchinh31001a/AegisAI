"use client";

import { CircleAlert, Gauge } from "lucide-react";
import type { ContextPolicy } from "@/lib/contracts";
import type { Conversation } from "@/lib/conversations";
import {
  contextLevel,
  DEFAULT_CONTEXT_POLICY,
  measuredContext,
  previewContext,
} from "@/lib/context-usage";

const format = (value: number) => value.toLocaleString("vi-VN");

export function ContextUsageMeter({
  chat,
  busy,
  policy,
}: {
  chat: Conversation;
  busy: boolean;
  policy?: ContextPolicy;
}) {
  const latest = chat.exchanges
    .slice()
    .reverse()
    .find((item) => item.answer && !item.error && !item.cancelled)?.answer;
  const measured = measuredContext(latest?.context_usage);
  const currentPolicy =
    policy ?? latest?.context_usage ?? DEFAULT_CONTEXT_POLICY;
  const preview = previewContext(chat, busy, currentPolicy);
  const estimating = preview.tokens !== null;
  const tokens = estimating ? preview.tokens : (measured?.tokens ?? null);
  const window = estimating
    ? currentPolicy.window_tokens
    : (measured?.window ?? currentPolicy.window_tokens);
  const ratio = tokens === null ? null : tokens / window;
  const level = contextLevel(tokens, window);
  const measuredLevel = contextLevel(
    measured?.tokens ?? null,
    measured?.window ?? currentPolicy.window_tokens,
  );
  const label = estimating
    ? busy
      ? "Ước tính lượt đang chờ"
      : "Ước tính lượt tiếp theo"
    : measured
      ? "Lượt thành công gần nhất"
      : "Chưa có số đo";
  const prefix = estimating ? "~" : measured?.lowerBound ? "≥" : "";
  const valueText =
    tokens === null
      ? `Chưa có số đo; giới hạn ${format(window)} token`
      : `${prefix}${format(tokens)} / ${format(window)} token (${Math.round(ratio! * 100)}%)`;
  const warning = level === "warning" || level === "critical";
  const previousWarning =
    estimating &&
    !warning &&
    (measuredLevel === "warning" || measuredLevel === "critical");
  return (
    <section
      className={`context-usage-meter level-${level}`}
      aria-label="Mức sử dụng context"
    >
      <div className="context-usage-heading">
        <span>
          <Gauge size={14} aria-hidden="true" /> Context · {label}
        </span>
        <strong>{valueText}</strong>
      </div>
      {tokens === null ? (
        <div className="context-usage-track is-unknown" aria-hidden="true" />
      ) : (
        <div
          role="meter"
          aria-label={`${label} context`}
          aria-valuemin={0}
          aria-valuemax={window}
          aria-valuenow={Math.min(tokens, window)}
          aria-valuetext={valueText}
          className="context-usage-track"
        >
          <span style={{ width: `${Math.min(ratio! * 100, 100)}%` }} />
        </div>
      )}
      {(warning || previousWarning) && (
        <p
          className={`context-usage-warning${(warning ? level : measuredLevel) === "critical" ? " is-critical" : ""}`}
          role="status"
        >
          <CircleAlert size={14} aria-hidden="true" />
          {previousWarning
            ? measuredLevel === "critical"
              ? "Lượt thành công gần nhất đã chạm ngưỡng 95% hoặc vượt giới hạn; ước tính lượt tiếp theo có thể chênh lệch số thực tế."
              : "Lượt thành công gần nhất đã gần đầy context (từ 80%); ước tính lượt tiếp theo có thể chênh lệch số thực tế."
            : level === "critical"
              ? "Context chạm ngưỡng 95% hoặc vượt giới hạn. Nên rút gọn nội dung hoặc tạo hội thoại mới."
              : "Context gần đầy (từ 80%). Cân nhắc rút gọn nội dung hoặc tạo hội thoại mới."}
        </p>
      )}
      {preview.omittedTurns > 0 && (
        <p className="context-usage-trim">
          {preview.omittedTurns} lượt cũ không gửi kèm do giới hạn lịch sử.
        </p>
      )}
      <details className="context-usage-details">
        <summary>Chi tiết context</summary>
        <p>
          Kèm {preview.selectedTurns} lượt hoàn chỉnh; dự phòng tối đa{" "}
          {format(currentPolicy.max_output_tokens)} token đầu ra. Giới hạn{" "}
          {format(currentPolicy.window_tokens)} token
          {policy
            ? " theo cấu hình API"
            : " tham chiếu từ phản hồi hoặc mặc định"}
          .
        </p>
        <p>
          Ước tính = số byte UTF-8 / 3 + 256 cho system và 12 cho mỗi message,
          làm tròn lên bội 64, cộng dự phòng đầu ra. Đây không phải tokenizer;
          số thực tế có thể khác.
        </p>
        {latest?.context_usage ? (
          <p className="context-last-measurement">
            Ollama, lần gọi thành công gần nhất:{" "}
            {latest.context_usage.input_tokens === null
              ? "chưa có số đo đầu vào"
              : `${format(latest.context_usage.input_tokens)} token vào`}
            ;{" "}
            {latest.context_usage.output_tokens === null
              ? "chưa có số đo đầu ra"
              : `${format(latest.context_usage.output_tokens)} token ra`}
            . Không cộng token của các lần retry.
          </p>
        ) : (
          <p className="context-last-measurement">
            Chưa có số đo context riêng cho lượt thành công gần nhất. Hỏi tiếp
            để nhận số đo mới; lịch sử cũ vẫn được giữ.
          </p>
        )}
        <p>
          Số đo mô tả token đã xử lý của một lượt, không phải bộ nhớ KV-cache
          đang chiếm. Chỉ báo không khóa gửi hay tự thay đổi lịch sử.
        </p>
      </details>
    </section>
  );
}
