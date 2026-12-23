"use client";

import { Download } from "lucide-react";
import { useEffect, useState } from "react";
import {
  conversationMarkdown,
  conversationMarkdownFilename,
} from "@/lib/conversation-markdown";
import { useConversations } from "./conversation-provider";

export function ConversationMarkdownExport() {
  const { store, active } = useConversations();
  const [feedback, setFeedback] = useState<{
    error: boolean;
    text: string;
    chatId: string;
  } | null>(null);
  useEffect(() => {
    if (!feedback || feedback.error) return;
    const timer = setTimeout(() => setFeedback(null), 5000);
    return () => clearTimeout(timer);
  }, [feedback]);
  function download() {
    // Read the current snapshot at click time, including a just-finished answer.
    const state = store.getSnapshot();
    const chat = state.conversations.find((item) => item.id === state.activeId);
    if (!chat?.exchanges.length) return;
    let url: string | undefined;
    let link: HTMLAnchorElement | undefined;
    try {
      const content = conversationMarkdown(chat);
      url = URL.createObjectURL(
        new Blob([content], { type: "text/markdown;charset=utf-8" }),
      );
      link = document.createElement("a");
      link.href = url;
      link.download = conversationMarkdownFilename(chat);
      document.body.append(link);
      link.click();
      setFeedback({
        error: false,
        text: "Đã tạo file Markdown từ các lượt đã gửi.",
        chatId: chat.id,
      });
    } catch {
      setFeedback({
        error: true,
        text: "Không xuất được Markdown. Hãy thử lại.",
        chatId: chat.id,
      });
    } finally {
      link?.remove();
      if (url) {
        const objectUrl = url;
        setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
      }
    }
  }
  return (
    <div className="markdown-export">
      <button
        type="button"
        className="markdown-export-button"
        onClick={download}
        disabled={!active?.exchanges.length}
        aria-label="Xuất hội thoại Markdown"
        title="Xuất các lượt đã gửi của hội thoại đang mở ra Markdown"
      >
        <Download size={14} aria-hidden="true" />
        <span>Xuất Markdown</span>
      </button>
      {feedback && feedback.chatId === active?.id && (
        <span
          className={`markdown-export-feedback${feedback.error ? " is-error" : ""}`}
          role={feedback.error ? "alert" : "status"}
        >
          {feedback.text}
        </span>
      )}
    </div>
  );
}
