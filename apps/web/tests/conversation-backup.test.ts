import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { createConversationStore } from "@/lib/conversation-store";
import {
  mergeConversationBackup,
  readConversationBackup,
  serializeConversationBackup,
} from "@/lib/conversation-backup";
import {
  CHAT_STORAGE_KEY,
  type Conversation,
  type ConversationDocument,
} from "@/lib/conversations";
import { answer } from "./fixtures";

const chat = (id = "backup"): Conversation => ({
  id,
  createdAt: 1,
  updatedAt: 2,
  title: "Hội thoại tiếng Việt 😀",
  pinned: true,
  draft: "Bản nháp chưa gửi",
  exchanges: [
    { id: "one", question: "Xin chào", answer },
    {
      id: "two",
      question: "Câu bị lỗi",
      error: "Hết thời gian chờ",
      cancelled: false,
    },
  ],
});
const document = (...conversations: Conversation[]): ConversationDocument => ({
  version: 1,
  activeId: conversations[0]?.id ?? null,
  conversations,
});
const subscriptions: (() => void)[] = [];
function open(storage?: Parameters<typeof createConversationStore>[0]) {
  const store = createConversationStore(storage);
  subscriptions.push(store.subscribe(() => {}));
  return store;
}
beforeEach(() => localStorage.clear());
afterEach(() => {
  subscriptions.splice(0).forEach((unsubscribe) => unsubscribe());
});

describe("conversation JSON backup", () => {
  it("can restore a deleted ID even if the earlier deletion could not be saved", () => {
    localStorage.setItem(CHAT_STORAGE_KEY, JSON.stringify(document(chat())));
    let blocked = true;
    const store = open(() => ({
      getItem: (key) => localStorage.getItem(key),
      setItem: (key, value) => {
        if (blocked) throw new DOMException("quota");
        localStorage.setItem(key, value);
      },
    }));
    store.deleteConversation("backup");
    store.importConversations(JSON.stringify(document(chat())));
    blocked = false;
    store.flush();
    expect(open().getSnapshot().conversations).toEqual([chat()]);
  });
  it("round-trips Unicode, metadata, drafts, failures and measured answers with a UTF-8 BOM", () => {
    const source = document(chat());
    const raw = serializeConversationBackup(source);
    expect(readConversationBackup(`\uFEFF${raw}`)).toEqual(source);
    expect(raw).not.toContain("storageError");
    expect(raw).not.toContain('"ready"');
  });
  it("exports the newest in-memory draft even when it has not been flushed", () => {
    const store = open();
    const id = store.getSnapshot().activeId!;
    store.setDraft(id, "Bản nháp vừa gõ");
    expect(
      readConversationBackup(store.exportConversations()).conversations[0]
        .draft,
    ).toBe("Bản nháp vừa gõ");
    expect(store.getSnapshot().activeId).toBe(id);
  });
  it("exports an empty document when there is only an untouched placeholder", () => {
    expect(readConversationBackup(open().exportConversations())).toEqual(
      document(),
    );
  });
  it("restores history and active selection into a fresh browser and persists after reload", () => {
    const store = open();
    const restored = chat();
    expect(
      store.importConversations(JSON.stringify(document(restored))),
    ).toEqual({ added: 1, skipped: 0, copies: 0, saved: true });
    expect(store.getSnapshot().activeId).toBe(restored.id);
    expect(open().getSnapshot().conversations).toEqual([restored]);
  });
  it("adds a conflicting ID as a copy, skips repeated imports and preserves the live chat", () => {
    const store = open();
    const id = store.getSnapshot().activeId!;
    store.appendExchange(id, { id: "pending", question: "Đang chạy" });
    const live = store.getSnapshot().conversations[0];
    const backup = document({ ...chat(id), title: "Bản cũ cần khôi phục" });
    const raw = JSON.stringify(backup);
    expect(store.importConversations(raw)).toMatchObject({
      added: 1,
      copies: 1,
    });
    expect(store.getSnapshot().activeId).toBe(id);
    expect(
      store.getSnapshot().conversations.find((item) => item.id === id),
    ).toEqual(live);
    const copy = store
      .getSnapshot()
      .conversations.find((item) => item.id !== id)!;
    expect(copy).toEqual({ ...backup.conversations[0], id: copy.id });
    expect(store.importConversations(raw)).toMatchObject({
      added: 0,
      skipped: 1,
      copies: 0,
    });
    expect(store.getSnapshot().conversations).toHaveLength(2);
    store.finishExchange(id, "pending", { answer });
    expect(
      store.getSnapshot().conversations.find((item) => item.id === id)
        ?.exchanges[0].answer,
    ).toEqual(answer);
  });
  it("skips a snapshot of the active pending turn without marking the live request interrupted", () => {
    const store = open();
    const id = store.getSnapshot().activeId!;
    store.appendExchange(id, { id: "pending", question: "Đang chạy" });
    const before = store.getSnapshot();
    const raw = store.exportConversations();
    expect(
      readConversationBackup(raw).conversations[0].exchanges[0].error,
    ).toBeUndefined();
    expect(store.importConversations(raw)).toMatchObject({
      added: 0,
      skipped: 1,
    });
    expect(store.getSnapshot()).toBe(before);
    expect(
      store.getSnapshot().conversations[0].exchanges[0].error,
    ).toBeUndefined();
  });
  it("marks imported unfinished turns interrupted, deduplicates them on the next import and never replays", () => {
    const store = open();
    const source = {
      ...chat(),
      exchanges: [{ id: "pending", question: "Chưa có kết quả" }],
    };
    const raw = JSON.stringify(document(source));
    store.importConversations(raw);
    expect(store.getSnapshot().conversations[0].exchanges[0]).toMatchObject({
      cancelled: true,
      error: expect.stringContaining("gián đoạn"),
    });
    expect(store.importConversations(raw)).toMatchObject({
      added: 0,
      skipped: 1,
    });
  });
  it("treats absent and false flags as equivalent without using object property order", () => {
    const source = chat();
    delete source.pinned;
    const second = {
      ...source,
      id: "different",
      pinned: false,
      exchanges: source.exchanges.map((item) => ({
        ...item,
        cancelled: false,
      })),
    };
    expect(
      mergeConversationBackup(document(source), document(second)),
    ).toMatchObject({ additions: [], skipped: 1 });
  });
  it.each([
    "{bad",
    JSON.stringify({ version: 99 }),
    "x".repeat(2_000_001),
    JSON.stringify(document(chat("same"), chat("same"))),
    JSON.stringify({ ...document(chat()), activeId: "missing" }),
    JSON.stringify(
      document({ ...chat(), pinned: "yes" } as unknown as Conversation),
    ),
  ])("rejects invalid input atomically", (raw) => {
    const store = open();
    const before = store.getSnapshot();
    const saved = localStorage.getItem(CHAT_STORAGE_KEY);
    expect(() => store.importConversations(raw)).toThrow();
    expect(store.getSnapshot()).toBe(before);
    expect(localStorage.getItem(CHAT_STORAGE_KEY)).toBe(saved);
  });
  it("can restore all 30 chats into an empty browser and rejects overflow without a partial import", () => {
    const store = open();
    const full = Array.from({ length: 30 }, (_, index) =>
      chat(`chat-${index}`),
    );
    // Distinct chat identities, even when the underlying messages are similar.
    full.forEach((item, index) => {
      item.createdAt = index;
    });
    expect(
      store.importConversations(JSON.stringify(document(...full))).added,
    ).toBe(30);
    const before = store.getSnapshot();
    expect(() =>
      store.importConversations(
        JSON.stringify(document({ ...chat("overflow"), createdAt: 100 })),
      ),
    ).toThrow(/Không đủ chỗ/);
    expect(store.getSnapshot()).toBe(before);
    expect(open().getSnapshot().conversations).toHaveLength(30);
  });
  it("rejects a merged document over the storage limit even when the file alone fits", () => {
    const existing = Array.from({ length: 19 }, (_, index) => ({
      ...chat(`local-${index}`),
      createdAt: index,
      draft: "a".repeat(100_000),
    }));
    const incoming = [chat("one"), chat("two")].map((item, index) => ({
      ...item,
      createdAt: 100 + index,
      draft: "b".repeat(60_000),
    }));
    expect(() =>
      mergeConversationBackup(document(...existing), document(...incoming)),
    ).toThrow(/Không đủ chỗ/);
  });
  it("keeps restored data exportable in memory when storage is blocked and saves on retry", () => {
    let blocked = true;
    const store = open(() => ({
      getItem: (key) => localStorage.getItem(key),
      setItem: (key, value) => {
        if (blocked) throw new DOMException("quota");
        localStorage.setItem(key, value);
      },
    }));
    expect(
      store.importConversations(JSON.stringify(document(chat()))),
    ).toMatchObject({ added: 1, saved: false });
    expect(
      readConversationBackup(store.exportConversations()).conversations[0],
    ).toEqual(chat());
    blocked = false;
    store.flush();
    expect(open().getSnapshot().conversations[0]).toEqual(chat());
  });
});
