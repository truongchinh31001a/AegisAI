"use client";

import { Download, Upload } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import {
  ConversationBackupError,
  MAX_BACKUP_BYTES,
  readConversationBackup,
} from "@/lib/conversation-backup";
import { useConversations } from "./conversation-provider";

export function ConversationBackup() {
  const { state, store } = useConversations();
  const input = useRef<HTMLInputElement>(null);
  const importButton = useRef<HTMLButtonElement>(null);
  const previewPanel = useRef<HTMLDivElement>(null);
  const sequence = useRef(0);
  const descriptionId = useId();
  const [reading, setReading] = useState(false);
  const [preview, setPreview] = useState<{
    raw: string;
    name: string;
    count: number;
  } | null>(null);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  useEffect(() => {
    if (preview) previewPanel.current?.focus();
  }, [preview]);
  useEffect(
    () => () => {
      sequence.current++;
    },
    [],
  );
  async function choose(file: File) {
    const request = ++sequence.current;
    setError("");
    setMessage("");
    setPreview(null);
    setReading(true);
    try {
      if (file.size > MAX_BACKUP_BYTES)
        throw new ConversationBackupError(
          "File quá lớn. Chọn file JSON tối đa 6 MB.",
        );
      const raw = await file.text();
      if (request !== sequence.current) return;
      const document = readConversationBackup(raw);
      setPreview({
        raw,
        name: file.name,
        count: document.conversations.length,
      });
    } catch (failure) {
      if (request === sequence.current)
        setError(
          failure instanceof ConversationBackupError
            ? failure.message
            : "Không đọc được file. Hãy chọn lại file JSON.",
        );
    } finally {
      if (request === sequence.current) setReading(false);
    }
  }
  function download() {
    setError("");
    setMessage("");
    let url: string | undefined;
    let link: HTMLAnchorElement | undefined;
    try {
      const raw = store.exportConversations();
      url = URL.createObjectURL(
        new Blob([raw], { type: "application/json;charset=utf-8" }),
      );
      link = document.createElement("a");
      link.href = url;
      link.download = `aegis-history-${new Date().toISOString().replace(/[:.]/g, "-")}.json`;
      document.body.append(link);
      link.click();
      setMessage("Đã tạo file sao lưu JSON. Kiểm tra thư mục tải xuống.");
    } catch (failure) {
      setError(
        failure instanceof ConversationBackupError
          ? failure.message
          : "Không xuất được file JSON. Hãy thử lại.",
      );
    } finally {
      link?.remove();
      if (url) {
        const objectUrl = url;
        setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
      }
    }
  }
  function restore() {
    if (!preview) return;
    setError("");
    setMessage("");
    try {
      const result = store.importConversations(preview.raw);
      setPreview(null);
      importButton.current?.focus();
      const summary = `Đã thêm ${result.added} hội thoại, bỏ qua ${result.skipped} bản trùng/rỗng; ${result.copies} bản được tách do trùng ID.`;
      if (result.saved) setMessage(summary);
      else
        setError(
          `${summary} Chưa lưu được trên trình duyệt; hãy xuất sao lưu trước khi rời trang.`,
        );
    } catch (failure) {
      setError(
        failure instanceof ConversationBackupError
          ? failure.message
          : "Không nhập được lịch sử. Hãy thử lại.",
      );
    }
  }
  return (
    <div
      className="history-backup"
      aria-label="Sao lưu và khôi phục lịch sử"
      role="group"
    >
      <div className="history-backup-actions">
        <button
          type="button"
          onClick={download}
          disabled={!state.ready}
          aria-label="Xuất lịch sử JSON"
        >
          <Download size={14} aria-hidden="true" /> Xuất JSON
        </button>
        <button
          ref={importButton}
          type="button"
          onClick={() => input.current?.click()}
          disabled={!state.ready || reading}
          aria-label="Nhập lịch sử JSON"
        >
          <Upload size={14} aria-hidden="true" /> Nhập JSON
        </button>
      </div>
      <input
        ref={input}
        type="file"
        accept=".json,application/json"
        hidden
        aria-label="Chọn file lịch sử JSON"
        onChange={(event) => {
          const file = event.target.files?.[0];
          event.target.value = "";
          if (file) void choose(file);
        }}
      />
      {reading && (
        <p className="history-backup-message" role="status">
          Đang đọc file JSON…
        </p>
      )}
      {preview && (
        <div
          ref={previewPanel}
          tabIndex={-1}
          role="region"
          aria-label="Xác nhận nhập lịch sử"
          className="history-import-preview"
          aria-describedby={descriptionId}
        >
          <strong className="history-backup-filename">{preview.name}</strong>
          <p>{preview.count} hội thoại trong file.</p>
          <p id={descriptionId}>
            Nhập bổ sung, giữ nguyên lịch sử đang có. Bản trùng được bỏ qua;
            trùng ID khác nội dung sẽ thành bản riêng.
          </p>
          <div className="history-backup-actions">
            <button type="button" onClick={restore}>
              Nhập hội thoại
            </button>
            <button
              type="button"
              onClick={() => {
                setPreview(null);
                setError("");
                importButton.current?.focus();
              }}
            >
              Hủy nhập
            </button>
          </div>
        </div>
      )}
      {message && (
        <p className="history-backup-message" role="status">
          {message}
        </p>
      )}
      {error && (
        <p className="history-backup-message history-backup-error" role="alert">
          {error}
        </p>
      )}
      <p className="history-backup-note">
        File JSON chứa nội dung trò chuyện dạng văn bản.
      </p>
    </div>
  );
}
