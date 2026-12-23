"use client";

import {
  Activity,
  ArrowDown,
  ArrowRight,
  ArrowUp,
  ArrowUpRight,
  BookOpen,
  Check,
  ChevronRight,
  CircleAlert,
  Copy,
  FileText,
  FlaskConical,
  Lightbulb,
  LoaderCircle,
  LockKeyhole,
  Pencil,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Square,
  WandSparkles,
} from "lucide-react";
import Link from "next/link";
import { ConversationMarkdownExport } from "./conversation-markdown-export";
import { ContextUsageMeter } from "./context-usage-meter";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  conversationContext,
  conversationTitle,
  type Exchange,
} from "@/lib/conversations";
import { ApiError, ask } from "@/lib/api";
import type { Answer } from "@/lib/contracts";
import { BrandMark } from "./brand";
import { RecoveryStatus } from "./recovery-status";
import { useConversations } from "./conversation-provider";
import { readinessLabel, useServices } from "./service-provider";

const suggestions = [
  {
    icon: Lightbulb,
    category: "Khám phá kiến thức",
    title: "Giải thích một khái niệm",
    question:
      "Giải thích RAG là gì bằng ngôn ngữ đơn giản và cho một ví dụ minh họa.",
    color: "gold",
  },
  {
    icon: Activity,
    category: "Tư duy phân tích",
    title: "Nhìn vấn đề từ nhiều góc độ",
    question:
      "So sánh ưu điểm và hạn chế của việc chạy mô hình AI cục bộ so với dùng API đám mây.",
    color: "teal",
  },
  {
    icon: FileText,
    category: "Viết & tổng hợp",
    title: "Biến ý tưởng thành nội dung",
    question:
      "Viết một email ngắn giới thiệu buổi chia sẻ nội bộ về cách sử dụng AI có trách nhiệm.",
    color: "blue",
  },
  {
    icon: WandSparkles,
    category: "Lập kế hoạch",
    title: "Bắt đầu với một lộ trình rõ ràng",
    question:
      "Gợi ý lộ trình 7 ngày để người mới bắt đầu tìm hiểu về AI tạo sinh.",
    color: "purple",
  },
];

const EMPTY_EXCHANGES: Exchange[] = [];

function AnswerCard({ answer }: { answer: Answer }) {
  const [copied, setCopied] = useState(false);
  const [copyError, setCopyError] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current);
    },
    [],
  );
  async function copy() {
    try {
      await navigator.clipboard.writeText(answer.answer);
      setCopied(true);
      setCopyError(false);
      timer.current = setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopyError(true);
    }
  }
  return (
    <div className="answer-card">
      <div className="answer-heading">
        <BrandMark />
        <strong>AegisAI</strong>
        <span className="unverified">Chưa xác minh</span>
      </div>
      <div className="answer-text">{answer.answer}</div>
      <div className="answer-metadata">
        <span>
          {answer.provider} <span className="metadata-dot">·</span>{" "}
          {answer.model}
        </span>
        <span>
          {answer.usage.total_tokens === null
            ? "Token: chưa có số đo"
            : `${answer.usage.total_tokens.toLocaleString("vi-VN")} token`}
        </span>
        <button className="text-button copy-button" onClick={copy}>
          {copied ? <Check size={14} /> : <Copy size={14} />}
          {copied ? "Đã sao chép" : "Sao chép"}
        </button>
      </div>
      {copyError && (
        <p className="inline-error" role="alert">
          Không thể sao chép. Bạn có thể chọn văn bản để sao chép thủ công.
        </p>
      )}
      <p className="answer-notice">
        <ShieldCheck size={13} />
        {answer.notice}
      </p>
    </div>
  );
}

export function Assistant() {
  const { health, readiness, checking, checkedAt, refresh } = useServices();
  const { state, store, active: conversation } = useConversations();
  const question = conversation?.draft ?? "";
  const exchanges = conversation?.exchanges ?? EMPTY_EXCHANGES;
  const setQuestion = (value: string) => {
    if (conversation) store.setDraft(conversation.id, value);
  };
  const [busy, setBusy] = useState(false);
  const [validation, setValidation] = useState("");
  const textarea = useRef<HTMLTextAreaElement>(null);
  const controller = useRef<{
    abort: AbortController;
    chatId: string;
    exchangeId: string;
    question: string;
  } | null>(null);
  const output = useRef<HTMLDivElement>(null);
  const ready = readiness?.status === "ready";
  const characterCount = Array.from(question).length;

  const stopPending = useCallback(() => {
    const pending = controller.current;
    if (!pending) return;
    controller.current = null;
    pending.abort.abort();
    store.finishExchange(pending.chatId, pending.exchangeId, {
      cancelled: true,
      error: "Đã dừng chờ câu trả lời trên trình duyệt.",
    });
    store.setDraft(pending.chatId, pending.question, true);
    setBusy(false);
  }, [store]);

  const reset = useCallback(() => {
    stopPending();
    store.newConversation();
    setValidation("");
    textarea.current?.focus();
  }, [stopPending, store]);

  useEffect(() => {
    window.addEventListener("aegis:new-question", reset);
    return () => {
      window.removeEventListener("aegis:new-question", reset);
    };
  }, [reset]);

  useEffect(() => () => stopPending(), [conversation?.id, stopPending]);

  useEffect(() => {
    if (exchanges.length)
      output.current?.scrollIntoView({
        behavior: window.matchMedia?.("(prefers-reduced-motion: reduce)")
          .matches
          ? "instant"
          : "smooth",
        block: "end",
      });
  }, [exchanges, busy]);

  async function send(value: string) {
    const trimmed = value.trim();
    if (!trimmed || Array.from(trimmed).length > 4000) {
      setValidation("Nhập câu hỏi từ 1 đến 4.000 ký tự.");
      return;
    }
    if (!ready || !conversation || !state.ready || controller.current) return;
    setValidation("");
    const chatId = conversation.id;
    const history = conversationContext(conversation.exchanges, trimmed);
    const id = crypto.randomUUID();
    const active = new AbortController();
    controller.current = {
      abort: active,
      chatId,
      exchangeId: id,
      question: value,
    };
    if (!store.appendExchange(chatId, { id, question: trimmed })) {
      controller.current = null;
      return;
    }
    setBusy(true);
    try {
      const answer = history.length
        ? await ask(trimmed, active.signal, history)
        : await ask(trimmed, active.signal);
      if (active.signal.aborted || controller.current?.abort !== active) return;
      store.finishExchange(chatId, id, { answer });
    } catch (error) {
      if (controller.current?.abort !== active) return;
      const cancelled = active.signal.aborted;
      store.setDraft(chatId, value, true);
      store.finishExchange(chatId, id, {
        cancelled,
        error: cancelled
          ? "Đã dừng chờ câu trả lời trên trình duyệt."
          : error instanceof ApiError
            ? error.message
            : "Đã xảy ra lỗi. Vui lòng thử lại.",
      });
      if (!cancelled) refresh();
    } finally {
      if (controller.current?.abort === active) {
        controller.current = null;
        setBusy(false);
        textarea.current?.focus();
      }
    }
  }

  function choose(value: string) {
    setQuestion(value);
    setValidation("");
    textarea.current?.focus();
  }

  if (!state.ready || !conversation)
    return (
      <div className="standard-page" role="status">
        Đang tải lịch sử trò chuyện…
      </div>
    );

  return (
    <div className="assistant-page">
      {state.storageError && (
        <div className="history-warning" role="alert">
          <CircleAlert size={17} aria-hidden="true" />
          <span>{state.storageError}</span>
          <button className="text-button" onClick={store.flush}>
            Thử lưu lại
          </button>
        </div>
      )}
      <section className="page-heading">
        <div>
          <div className="eyebrow">KHÔNG GIAN LÀM VIỆC CỦA BẠN</div>
          <h1>
            Trợ lý AI <span className="preview-badge">Bản thử nghiệm</span>
          </h1>
          <p>Từ một câu hỏi, mở ra những ý tưởng và góc nhìn mới.</p>
        </div>
        <Link className="secondary-button heading-help" href="/guide">
          <BookOpen size={15} /> Hướng dẫn{" "}
          <ArrowUp size={14} className="arrow-diagonal" />
        </Link>
      </section>
      <div className="assistant-grid">
        <section
          className="conversation-panel"
          aria-label="Hỏi đáp với AegisAI"
        >
          <div className="conversation-toolbar">
            <span>
              <span className="toolbar-spark">
                <Sparkles size={14} />
              </span>{" "}
              Aegis Assistant <span className="toolbar-divider">/</span>{" "}
              <span
                className="conversation-title muted"
                title={conversationTitle(conversation)}
              >
                {conversationTitle(conversation)}
              </span>
            </span>
            <div className="conversation-tools">
              <span className="session-label">
                <LockKeyhole size={12} /> Lưu trên trình duyệt
              </span>
              <ConversationMarkdownExport />
            </div>
          </div>
          <div
            className={`conversation-body ${exchanges.length ? "has-messages" : ""}`}
          >
            {exchanges.length === 0 ? (
              <div className="welcome">
                <div className="welcome-symbol" aria-hidden="true">
                  <Sparkles size={30} strokeWidth={1.6} />
                </div>
                <div className="welcome-eyebrow">
                  TRỢ LÝ CỦA BẠN. KHẢ NĂNG CỦA AI.
                </div>
                <h2>
                  Bạn muốn khám phá
                  <br />
                  <span>điều gì hôm nay?</span>
                </h2>
                <p>
                  Bắt đầu bằng một câu hỏi. Cùng AegisAI tìm hiểu,
                  <br className="desktop-break" /> tổng hợp và sắp xếp những ý
                  tưởng của bạn.
                </p>
                <div className="suggestion-label">
                  <span>BẮT ĐẦU VỚI MỘT GỢI Ý</span>
                  <span className="tiny-line" />
                </div>
                <div className="suggestion-grid">
                  {suggestions.map(
                    ({
                      icon: Icon,
                      category,
                      title,
                      question: value,
                      color,
                    }) => (
                      <button
                        className="suggestion-card"
                        key={category}
                        onClick={() => choose(value)}
                      >
                        <span className={`suggestion-icon ${color}`}>
                          <Icon size={17} strokeWidth={1.7} />
                        </span>
                        <span>
                          <small>{category}</small>
                          <strong>{title}</strong>
                        </span>
                        <ArrowRight size={15} className="suggestion-arrow" />
                      </button>
                    ),
                  )}
                </div>
                <span className="suggestion-hint">
                  Chọn một gợi ý hoặc viết câu hỏi của riêng bạn{" "}
                  <ArrowDown size={12} />
                </span>
              </div>
            ) : (
              <div
                className="messages"
                aria-live="polite"
                aria-relevant="additions text"
              >
                {exchanges.map((exchange) => (
                  <article key={exchange.id} className="exchange">
                    <div className="user-message">
                      <span className="message-avatar">B</span>
                      <div>
                        <strong>Bạn</strong>
                        <p>{exchange.question}</p>
                      </div>
                    </div>
                    {exchange.answer ? (
                      <AnswerCard answer={exchange.answer} />
                    ) : exchange.error ? (
                      <div
                        className={`request-error ${exchange.cancelled ? "cancelled" : ""}`}
                        role={exchange.cancelled ? "status" : "alert"}
                      >
                        <CircleAlert size={17} />
                        <div>
                          <p>{exchange.error}</p>
                          {exchange.cancelled && (
                            <small>
                              Yêu cầu có thể vẫn đang được xử lý ở máy chủ.
                            </small>
                          )}
                          <div className="error-actions">
                            {!exchange.cancelled && (
                              <button
                                className="text-button"
                                disabled={busy || !ready}
                                onClick={() => void send(exchange.question)}
                              >
                                <RefreshCw size={13} /> Thử lại câu hỏi
                              </button>
                            )}
                            <button
                              className="text-button"
                              onClick={() => choose(exchange.question)}
                            >
                              <Pencil size={13} aria-hidden="true" /> Chỉnh sửa
                              câu hỏi
                            </button>
                          </div>
                        </div>
                      </div>
                    ) : (
                      <div className="generating" role="status">
                        <BrandMark />
                        <span>
                          Đang sắp xếp câu trả lời
                          <span className="loading-dots">…</span>
                          <small>Mô hình cục bộ có thể cần đến 90 giây.</small>
                        </span>
                        <LoaderCircle className="spin" size={17} />
                      </div>
                    )}
                  </article>
                ))}
                <div ref={output} />
              </div>
            )}
          </div>
          <div className="composer-area">
            <ContextUsageMeter
              chat={conversation}
              busy={busy}
              policy={readiness?.context_policy}
            />
            {!ready && (
              <div className="connection-notice" role="status">
                <span className={`status-dot ${checking ? "checking" : ""}`} />
                <span>
                  {readinessLabel(readiness, !checkedAt)}
                  {checkedAt && !health
                    ? ". Hãy khởi động backend để bắt đầu."
                    : readiness?.status === "warming"
                      ? ". Bạn có thể soạn câu hỏi trong lúc chờ."
                      : ""}
                </span>
                <button
                  className="text-button"
                  onClick={refresh}
                  disabled={checking}
                  aria-label="Kiểm tra lại kết nối"
                >
                  <RefreshCw size={13} className={checking ? "spin" : ""} />
                </button>
              </div>
            )}
            <RecoveryStatus />
            <form
              className={`composer ${validation || characterCount > 4000 ? "invalid" : ""}`}
              onSubmit={(event) => {
                event.preventDefault();
                void send(question);
              }}
            >
              <div className="composer-label">
                <label htmlFor="question">Câu hỏi của bạn</label>
                <span aria-live="polite">
                  {busy
                    ? "Đang trả lời…"
                    : ready
                      ? "Ollama sẵn sàng"
                      : "Đang chờ Ollama"}
                </span>
              </div>
              <textarea
                id="question"
                ref={textarea}
                rows={2}
                value={question}
                onChange={(event) => {
                  setQuestion(event.target.value);
                  setValidation("");
                }}
                placeholder="Hỏi AegisAI bất cứ điều gì bạn đang tò mò…"
                aria-describedby="composer-description question-error"
                aria-invalid={!!validation || characterCount > 4000}
                onKeyDown={(event) => {
                  if (
                    event.key === "Enter" &&
                    !event.shiftKey &&
                    !event.nativeEvent.isComposing
                  ) {
                    event.preventDefault();
                    void send(question);
                  }
                }}
              />
              <div className="composer-bottom">
                <span className="composer-mode">
                  <Sparkles size={13} /> Văn bản <span>·</span> Ollama
                </span>
                <div className="composer-actions">
                  <span className={characterCount > 4000 ? "over-limit" : ""}>
                    {characterCount.toLocaleString("vi-VN")}{" "}
                    <span>/ 4.000</span>
                  </span>
                  {busy ? (
                    <button
                      type="button"
                      className="send-button stop-button"
                      aria-label="Dừng chờ câu trả lời"
                      onClick={stopPending}
                    >
                      <Square size={14} fill="currentColor" />
                    </button>
                  ) : (
                    <button
                      className="send-button"
                      type="submit"
                      disabled={
                        !ready || !question.trim() || characterCount > 4000
                      }
                      aria-label="Gửi câu hỏi"
                    >
                      <ArrowUp size={19} />
                    </button>
                  )}
                </div>
              </div>
            </form>
            <div
              id="question-error"
              className="validation-message"
              role="alert"
            >
              {validation ||
                (characterCount > 4000
                  ? "Câu hỏi vượt giới hạn 4.000 ký tự."
                  : "")}
            </div>
            <div id="composer-description" className="composer-footnote">
              <span>
                <ShieldCheck size={12} /> AI có thể mắc lỗi. Hãy kiểm tra thông
                tin quan trọng.
              </span>
              <span>
                <kbd>Enter</kbd> gửi <span className="footnote-dot">·</span>{" "}
                <kbd>Shift + Enter</kbd> xuống dòng
              </span>
            </div>
          </div>
        </section>
        <aside className="context-panel" aria-label="Thông tin phiên làm việc">
          <div className="session-card">
            <div className="context-title">
              <span>TRONG PHIÊN NÀY</span>
              <span className="tiny-line" />
            </div>
            <div className="context-status">
              <div className="context-status-icon">
                <Activity size={18} />
              </div>
              <div>
                <strong>Kết nối mô hình</strong>
                <span className={ready ? "text-ready" : "muted"}>
                  <span className={`status-dot ${ready ? "ready" : ""}`} />
                  {readinessLabel(readiness, !checkedAt)}
                </span>
              </div>
            </div>
            <div className="context-details">
              <div>
                <span>Nhà cung cấp</span>
                <strong>
                  Ollama <span className="mini-tag">LOCAL</span>
                </strong>
              </div>
              <div>
                <span>Chế độ</span>
                <strong>Sinh văn bản</strong>
              </div>
              <div>
                <span>Ngữ cảnh</span>
                <strong title="Tối đa 12 lượt hoàn chỉnh gần nhất; tổng lịch sử và câu hỏi mới không quá 12.000 ký tự. Ollama được cấu hình 8.192 token; ký tự không phải số token.">
                  {conversationContext(exchanges, question).length / 2} lượt
                  trước
                </strong>
              </div>
              <div>
                <span>Lưu hội thoại</span>
                <strong>Trên trình duyệt</strong>
              </div>
            </div>
            <Link href="/system" className="context-link">
              Xem trạng thái hệ thống <ChevronRight size={14} />
            </Link>
          </div>
          <div className="tips-card">
            <div className="tip-heading">
              <Lightbulb size={17} />
              <h2>Một câu hỏi tốt hơn</h2>
            </div>
            <p className="tip-description">
              Thêm một chút bối cảnh để nhận được câu trả lời hữu ích hơn.
            </p>
            <ol className="prompt-tips">
              <li>
                <span>01</span>
                <div>
                  <strong>Nói rõ mục tiêu</strong>
                  <p>Bạn muốn tìm hiểu hay giải quyết điều gì?</p>
                </div>
              </li>
              <li>
                <span>02</span>
                <div>
                  <strong>Thêm bối cảnh</strong>
                  <p>Nêu đối tượng, tình huống hoặc yêu cầu cụ thể.</p>
                </div>
              </li>
              <li>
                <span>03</span>
                <div>
                  <strong>Chọn cách trình bày</strong>
                  <p>Thử yêu cầu ví dụ, danh sách hoặc một bản tóm tắt.</p>
                </div>
              </li>
            </ol>
          </div>
          <div className="demo-note">
            <FlaskConical size={19} strokeWidth={1.6} />
            <strong>Khám phá có trách nhiệm</strong>
            <p>
              Đây là bản thử nghiệm. Câu trả lời chưa được xác minh; chưa kết
              nối tài liệu, RAG, dữ liệu BNPL hoặc công cụ.
            </p>
            <Link href="/guide">
              Phạm vi bản thử nghiệm <ArrowUpRight size={13} />
            </Link>
          </div>
        </aside>
      </div>
      <footer className="workspace-footer">
        <span>
          <BrandMark /> AegisAI <span className="footer-dot">/</span> Từ câu hỏi
          đến góc nhìn mới.
        </span>
        <span>
          Local-first workspace <span className="footer-dot">·</span>{" "}
          Experimental
        </span>
      </footer>
    </div>
  );
}
