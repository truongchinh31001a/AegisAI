import {
  conversationSchema,
  conversationTitle,
  type Conversation,
} from "./conversations";

function inlineText(value: string): string {
  return value
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/[\\`*_{}\[\]()#+.!|~-]/g, "\\$&")
    .replace(/[\r\n]+/g, " ");
}

function textBlock(value: string): string {
  const normalized = value.replace(/\r\n?/g, "\n");
  const longest = (normalized.match(/`+/g) ?? []).reduce(
    (size, run) => Math.max(size, run.length),
    0,
  );
  const fence = "`".repeat(Math.max(3, longest + 1));
  return `${fence}text\n${normalized}\n${fence}`;
}

function timestamp(value: number): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "Không xác định" : date.toISOString();
}

/** A readable transcript of sent turns. Untrusted text stays inside safe fences. */
export function conversationMarkdown(input: Conversation): string {
  const chat = conversationSchema.parse(input);
  const title = conversationTitle({ ...chat, draft: "" });
  const parts = [
    `# ${inlineText(title)}`,
    `- Tạo lúc: ${timestamp(chat.createdAt)}\n- Cập nhật: ${timestamp(chat.updatedAt)}\n- Số lượt đã gửi: ${chat.exchanges.length}`,
    "> Bản ghi hội thoại AegisAI. Câu trả lời do mô hình tạo, chưa được xác minh.",
  ];
  if (!chat.exchanges.length) parts.push("Chưa có lượt hỏi–đáp đã gửi.");
  chat.exchanges.forEach((exchange, index) => {
    parts.push(
      `## Lượt ${index + 1}`,
      "### Bạn",
      textBlock(exchange.question),
      "### AegisAI",
    );
    if (exchange.answer) {
      const answer = exchange.answer;
      parts.push(textBlock(answer.answer));
      parts.push(
        `Nhà cung cấp: ${inlineText(answer.provider)} · Mô hình: ${inlineText(answer.model)} · Tổng token: ${answer.usage.total_tokens ?? "chưa có số đo"} · Chưa xác minh`,
      );
      parts.push(textBlock(answer.notice));
    } else if (exchange.error || exchange.cancelled) {
      parts.push(
        exchange.cancelled ? "**Đã dừng / gián đoạn.**" : "**Yêu cầu bị lỗi.**",
      );
      if (exchange.error) parts.push(textBlock(exchange.error));
    } else {
      parts.push("**Chưa có câu trả lời tại thời điểm xuất.**");
    }
  });
  return `${parts.join("\n\n")}\n`;
}

export function conversationMarkdownFilename(
  chat: Conversation,
  exportedAt = new Date(),
): string {
  const title = conversationTitle({ ...chat, draft: "" });
  const slug =
    title
      .normalize("NFD")
      .replace(/\p{M}/gu, "")
      .replace(/[đĐ]/g, "d")
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .slice(0, 60)
      .replace(/^-+|-+$/g, "") || "hoi-thoai";
  return `aegis-${slug}-${exportedAt.toISOString().replace(/[:.]/g, "-")}.md`;
}
