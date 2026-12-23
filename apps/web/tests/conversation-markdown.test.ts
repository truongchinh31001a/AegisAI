import { describe, expect, it } from "vitest";
import {
  conversationMarkdown,
  conversationMarkdownFilename,
} from "@/lib/conversation-markdown";
import type { Conversation } from "@/lib/conversations";
import { answer } from "./fixtures";

const chat: Conversation = {
  id: "one",
  createdAt: 0,
  updatedAt: 1000,
  title: "Kế hoạch học tập 😀",
  pinned: true,
  draft: "PRIVATE_UNSENT_DRAFT",
  exchanges: [{ id: "turn", question: "Câu hỏi tiếng Việt\nDòng 2", answer }],
};

describe("single conversation Markdown", () => {
  it("exports chronological sent turns, actual timestamps, model and usage without including the draft", () => {
    const copy = structuredClone(chat);
    const markdown = conversationMarkdown(chat);
    expect(markdown).toContain("# Kế hoạch học tập 😀");
    expect(markdown).toContain("1970-01-01T00:00:00.000Z");
    expect(markdown).toContain("1970-01-01T00:00:01.000Z");
    expect(markdown.indexOf("### Bạn")).toBeLessThan(
      markdown.indexOf("### AegisAI"),
    );
    expect(markdown).toContain("Câu hỏi tiếng Việt\nDòng 2");
    expect(markdown).toContain(answer.answer);
    expect(markdown).toContain("Mô hình: test\\-model");
    expect(markdown).toContain("Tổng token: 18");
    expect(markdown).toContain("chưa được xác minh");
    expect(markdown).not.toContain("PRIVATE_UNSENT_DRAFT");
    expect(chat).toEqual(copy);
  });
  it("keeps code fences, HTML and Markdown image/link syntax literal within longer text fences", () => {
    const text =
      "```html\n<img src=x onerror=alert(1)>\n```\n````\n![image](https://example.invalid/x)\n[link](javascript:alert(1))";
    const result = conversationMarkdown({
      ...chat,
      title: "<img> [title] #",
      exchanges: [
        { id: "x", question: text, answer: { ...answer, answer: text } },
      ],
    });
    expect(result).toContain("# &lt;img&gt; \\[title\\] \\#");
    expect(result.match(/`````text/g)).toHaveLength(2);
    expect(result).toContain(`\n${text}\n\x60\x60\x60\x60\x60\n`);
  });
  it("labels errors, cancellations and pending answers without claiming a completion", () => {
    const result = conversationMarkdown({
      ...chat,
      exchanges: [
        { id: "failed", question: "Failed", error: "TIMEOUT" },
        {
          id: "cancelled",
          question: "Cancelled",
          error: "Stopped",
          cancelled: true,
        },
        { id: "pending", question: "Pending" },
      ],
    });
    expect(result).toContain("## Lượt 3");
    expect(result).toContain("Yêu cầu bị lỗi");
    expect(result).toContain("Đã dừng / gián đoạn");
    expect(result).toContain("Chưa có câu trả lời tại thời điểm xuất");
    expect(result).not.toContain("Tổng token: 0");
  });
  it("preserves unknown token measurements and avoids draft-derived titles", () => {
    const result = conversationMarkdown({
      ...chat,
      exchanges: [
        {
          id: "x",
          question: "q",
          answer: { ...answer, usage: { ...answer.usage, total_tokens: null } },
        },
      ],
    });
    expect(result).toContain("Tổng token: chưa có số đo");
    const empty = { ...chat, title: undefined, exchanges: [] };
    expect(conversationMarkdown(empty)).not.toContain("PRIVATE_UNSENT_DRAFT");
    expect(conversationMarkdown(empty)).toContain(
      "Chưa có lượt hỏi–đáp đã gửi",
    );
    expect(conversationMarkdownFilename(empty)).not.toContain("PRIVATE");
  });
  it("uses portable names without paths, reserved basenames or user-controlled extensions", () => {
    const date = new Date("2026-12-23T12:34:56.789Z");
    expect(conversationMarkdownFilename(chat, date)).toBe(
      "aegis-ke-hoach-hoc-tap-2026-12-23T12-34-56-789Z.md",
    );
    for (const title of [
      "../../CON:<private>|?.exe",
      "😀",
      "NUL",
      "x".repeat(80),
    ]) {
      const name = conversationMarkdownFilename({ ...chat, title }, date);
      expect(name).toMatch(/^aegis-[a-z0-9-]+\.md$/i);
      expect(name.length).toBeLessThan(110);
    }
  });
});
