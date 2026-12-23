"use client";

import Link from "next/link";
import {
  Check,
  MessageSquare,
  Pencil,
  Pin,
  Search,
  Trash2,
  X,
} from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import {
  conversationNameSchema,
  compareConversations,
  conversationTitle,
  matchesConversation,
  type Conversation,
} from "@/lib/conversations";
import { useConversations } from "./conversation-provider";
import { ConversationBackup } from "./conversation-backup";

const NAME_ERROR = "Nhập tên hội thoại từ 1 đến 80 ký tự.";

function ConversationItem({
  chat,
  selected,
  onSelect,
  onRename,
  onPin,
  onDelete,
}: {
  chat: Conversation;
  selected: boolean;
  onSelect: () => void;
  onRename: (name: string) => boolean;
  onPin: () => void;
  onDelete: () => void;
}) {
  const title = conversationTitle(chat);
  const [editing, setEditing] = useState(false);
  const [name, setName] = useState("");
  const [error, setError] = useState("");
  const errorId = useId();
  const input = useRef<HTMLInputElement>(null);
  const editButton = useRef<HTMLButtonElement>(null);
  const restoreFocus = useRef(false);
  useEffect(() => {
    if (editing) {
      input.current?.focus();
      input.current?.select();
    } else if (restoreFocus.current) {
      restoreFocus.current = false;
      editButton.current?.focus();
    }
  }, [editing]);
  function close() {
    restoreFocus.current = true;
    setEditing(false);
    setError("");
  }
  return (
    <li
      className={`${selected ? "selected" : ""}${editing ? " is-editing" : ""}`}
    >
      {editing ? (
        <form
          className="history-rename-form"
          aria-label="Đổi tên hội thoại"
          onSubmit={(event) => {
            event.preventDefault();
            const parsed = conversationNameSchema.safeParse(name);
            if (!parsed.success) {
              setError(NAME_ERROR);
              input.current?.focus();
              return;
            }
            if (!onRename(parsed.data)) {
              setError("Hội thoại không còn tồn tại. Hãy hủy và chọn lại.");
              return;
            }
            close();
          }}
        >
          <label htmlFor={`${errorId}-name`}>Tên hội thoại</label>
          <input
            ref={input}
            id={`${errorId}-name`}
            value={name}
            autoComplete="off"
            aria-invalid={Boolean(error)}
            aria-describedby={error ? errorId : undefined}
            onChange={(event) => {
              setName(event.target.value);
              if (error)
                setError(
                  conversationNameSchema.safeParse(event.target.value).success
                    ? ""
                    : NAME_ERROR,
                );
            }}
            onBlur={() => {
              if (!conversationNameSchema.safeParse(name).success)
                setError(NAME_ERROR);
            }}
            onKeyDown={(event) => {
              if (event.key === "Escape") {
                event.preventDefault();
                event.stopPropagation();
                close();
              }
              if (event.key === "Enter" && event.nativeEvent.isComposing)
                event.preventDefault();
            }}
          />
          {error && (
            <p className="history-name-error" id={errorId} role="alert">
              {error}
            </p>
          )}
          <div className="history-rename-actions">
            <button
              type="submit"
              className="text-button"
              aria-label="Lưu tên hội thoại"
            >
              <Check size={14} aria-hidden="true" /> Lưu
            </button>
            <button
              type="button"
              className="text-button"
              aria-label="Hủy đổi tên"
              onClick={close}
            >
              <X size={14} aria-hidden="true" /> Hủy
            </button>
          </div>
        </form>
      ) : (
        <>
          <Link
            href="/"
            title={title}
            aria-label={`Mở hội thoại: ${title}`}
            aria-current={selected ? "true" : undefined}
            onClick={onSelect}
          >
            <MessageSquare size={14} aria-hidden="true" />
            <span>{title}</span>
          </Link>
          <button
            className="history-action history-pin"
            type="button"
            aria-label={`Ghim hội thoại: ${title}`}
            aria-pressed={Boolean(chat.pinned)}
            title={chat.pinned ? "Bỏ ghim hội thoại" : "Ghim hội thoại"}
            onClick={onPin}
          >
            <Pin
              size={13}
              aria-hidden="true"
              fill={chat.pinned ? "currentColor" : "none"}
            />
          </button>
          <button
            ref={editButton}
            className="history-action"
            type="button"
            aria-label={`Đổi tên hội thoại: ${title}`}
            title="Đổi tên hội thoại"
            onClick={() => {
              setName(title);
              setError("");
              setEditing(true);
            }}
          >
            <Pencil size={13} aria-hidden="true" />
          </button>
          <button
            className="history-action history-delete"
            type="button"
            aria-label={`Xóa hội thoại: ${title}`}
            title="Xóa hội thoại"
            onClick={onDelete}
          >
            <Trash2 size={13} aria-hidden="true" />
          </button>
        </>
      )}
    </li>
  );
}

export function ConversationHistory({ onSelect }: { onSelect: () => void }) {
  const { state, store } = useConversations();
  const [query, setQuery] = useState("");
  const searchId = useId();
  const search = useRef<HTMLInputElement>(null);
  const chats = state.conversations
    .filter(
      (chat) =>
        chat.pinned || chat.title || chat.exchanges.length || chat.draft.trim(),
    )
    .slice()
    .sort(compareConversations);
  const visible = chats.filter((chat) => matchesConversation(chat, query));
  return (
    <section className="chat-history" aria-label="Lịch sử trò chuyện">
      <div className="history-heading">
        <h2>LỊCH SỬ TRÒ CHUYỆN</h2>
        <span>{chats.length}</span>
      </div>
      <label className="sr-only" htmlFor={searchId}>
        Tìm kiếm hội thoại
      </label>
      <div className="history-search">
        <Search size={14} aria-hidden="true" />
        <input
          ref={search}
          type="search"
          id={searchId}
          placeholder="Tìm hội thoại…"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          disabled={!state.ready}
        />
        {query && (
          <button
            type="button"
            aria-label="Xóa tìm kiếm"
            onClick={() => {
              setQuery("");
              search.current?.focus();
            }}
          >
            <X size={14} aria-hidden="true" />
          </button>
        )}
      </div>
      {query.trim() && state.ready && (
        <p className="history-search-status" role="status">
          {visible.length} / {chats.length} hội thoại
        </p>
      )}
      {!state.ready ? (
        <p className="history-empty">Đang tải lịch sử…</p>
      ) : !chats.length ? (
        <p className="history-empty">
          Các cuộc trò chuyện sẽ được lưu tại đây.
        </p>
      ) : !visible.length ? (
        <p className="history-empty">Không tìm thấy hội thoại phù hợp.</p>
      ) : (
        <ul className="history-list">
          {visible.map((chat) => (
            <ConversationItem
              key={chat.id}
              chat={chat}
              selected={state.activeId === chat.id}
              onPin={() => {
                store.setConversationPinned(chat.id, !chat.pinned);
              }}
              onSelect={() => {
                store.selectConversation(chat.id);
                onSelect();
              }}
              onRename={(name) => {
                const renamed = store.renameConversation(chat.id, name);
                if (
                  renamed &&
                  !matchesConversation({ ...chat, title: name }, query)
                )
                  search.current?.focus();
                return renamed;
              }}
              onDelete={() => {
                if (
                  window.confirm(
                    `Xóa hội thoại “${conversationTitle(chat)}” khỏi trình duyệt?`,
                  )
                )
                  store.deleteConversation(chat.id);
              }}
            />
          ))}
        </ul>
      )}
      <p className="history-privacy">Chỉ lưu trên trình duyệt này.</p>
      <ConversationBackup />
    </section>
  );
}
