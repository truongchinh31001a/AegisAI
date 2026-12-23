import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createConversationStore } from "@/lib/conversation-store";
import {
  CHAT_STORAGE_KEY,
  MAX_CONVERSATIONS,
  MAX_EXCHANGES,
  conversationContext,
  compareConversations,
  conversationTitle,
  matchesConversation,
  parseConversations,
  type Conversation,
  type Exchange,
} from "@/lib/conversations";
import { questionSchema } from "@/lib/contracts";
import { answer } from "./fixtures";

const subscriptions: (() => void)[] = [];
function open(storage?: Parameters<typeof createConversationStore>[0]) {
  const store = createConversationStore(storage);
  subscriptions.push(store.subscribe(() => {}));
  return store;
}
beforeEach(() => localStorage.clear());
afterEach(() => {
  subscriptions.splice(0).forEach((close) => close());
  vi.useRealTimers();
});

describe("persistent conversation store", () => {
  it("persists pin and unpin while leaving active chat, draft and context intact", () => {
    const store = open();
    const id = store.getSnapshot().activeId!;
    store.appendExchange(id, { id: "turn", question: "Câu hỏi gốc", answer });
    store.renameConversation(id, "Tên riêng");
    store.setDraft(id, "Đang viết");
    const before = store.getSnapshot().conversations[0];
    expect(store.setConversationPinned(id, true)).toBe(true);
    expect(store.getSnapshot().conversations[0]).toEqual({
      ...before,
      pinned: true,
    });
    expect(store.getSnapshot().activeId).toBe(id);
    expect(
      conversationContext(
        store.getSnapshot().conversations[0].exchanges,
        "next",
      ),
    ).toEqual(conversationContext(before.exchanges, "next"));
    expect(open().getSnapshot().conversations[0].pinned).toBe(true);
    store.setConversationPinned(id, false);
    expect(open().getSnapshot().conversations[0]).toEqual({
      ...before,
      pinned: false,
    });
  });
  it("does not resurrect a deleted chat when pinning it", () => {
    const store = open();
    const id = store.getSnapshot().activeId!;
    store.deleteConversation(id);
    const before = localStorage.getItem(CHAT_STORAGE_KEY);
    expect(store.setConversationPinned(id, true)).toBe(false);
    expect(localStorage.getItem(CHAT_STORAGE_KEY)).toBe(before);
  });
  it("keeps a pin in memory when saving fails and persists it on retry", () => {
    let blocked = true;
    const store = open(() => ({
      getItem: (key) => localStorage.getItem(key),
      setItem: (key, value) => {
        if (blocked) throw new DOMException("quota", "QuotaExceededError");
        localStorage.setItem(key, value);
      },
    }));
    const id = store.getSnapshot().activeId!;
    store.setConversationPinned(id, true);
    expect(store.getSnapshot().conversations[0].pinned).toBe(true);
    expect(store.getSnapshot().storageError).toContain("Không lưu được");
    blocked = false;
    store.flush();
    expect(store.getSnapshot().storageError).toBeNull();
    expect(open().getSnapshot().conversations[0].pinned).toBe(true);
  });
  it("keeps an empty pinned chat instead of reusing it for a new conversation", () => {
    const store = open();
    const id = store.getSnapshot().activeId!;
    store.setConversationPinned(id, true);
    expect(store.newConversation()).not.toBe(id);
    expect(store.getSnapshot().conversations).toHaveLength(2);
  });
  it("persists a custom title without changing conversation data or context", () => {
    const store = open();
    const id = store.getSnapshot().activeId!;
    store.appendExchange(id, { id: "turn", question: "Câu hỏi gốc", answer });
    store.setDraft(id, "Bản nháp đang viết");
    const before = store.getSnapshot().conversations[0];
    expect(store.renameConversation(id, "  Kế hoạch học tập  ")).toBe(true);
    const after = store.getSnapshot().conversations[0];
    expect(after).toEqual({ ...before, title: "Kế hoạch học tập" });
    expect(store.getSnapshot().activeId).toBe(id);
    expect(conversationContext(after.exchanges, "next")).toEqual(
      conversationContext(before.exchanges, "next"),
    );
    expect(conversationTitle(open().getSnapshot().conversations[0])).toBe(
      "Kế hoạch học tập",
    );
    store.appendExchange(id, {
      id: "another",
      question: "Câu hỏi mới",
      answer,
    });
    expect(conversationTitle(store.getSnapshot().conversations[0])).toBe(
      "Kế hoạch học tập",
    );
  });
  it("rejects blank and oversized names and missing IDs without changing saved history", () => {
    const store = open();
    const id = store.getSnapshot().activeId!;
    store.setDraft(id, "draft");
    store.flush();
    const before = localStorage.getItem(CHAT_STORAGE_KEY);
    for (const name of ["", " \n\t ", "x".repeat(81), "😀".repeat(81)])
      expect(store.renameConversation(id, name)).toBe(false);
    expect(store.renameConversation("deleted", "Tên hợp lệ")).toBe(false);
    expect(localStorage.getItem(CHAT_STORAGE_KEY)).toBe(before);
    expect(store.renameConversation(id, "😀".repeat(80))).toBe(true);
    expect(open().getSnapshot().conversations[0].title).toBe("😀".repeat(80));
  });
  it("keeps named empty chats separate when creating another chat", () => {
    const store = open();
    const id = store.getSnapshot().activeId!;
    store.renameConversation(id, "Dự án mới");
    expect(store.newConversation()).not.toBe(id);
    expect(store.getSnapshot().conversations).toHaveLength(2);
  });
  it("restores separate chats, answers, active selection and drafts after reload", () => {
    const store = open();
    const first = store.getSnapshot().activeId!;
    store.appendExchange(first, { id: "turn", question: "Tên tôi là Lan" });
    store.finishExchange(first, "turn", { answer });
    const second = store.newConversation()!;
    store.setDraft(second, "Bản nháp riêng");
    window.dispatchEvent(new Event("pagehide"));
    const restored = open().getSnapshot();
    expect(restored.activeId).toBe(second);
    expect(
      restored.conversations.find((chat) => chat.id === first)?.exchanges[0]
        .answer,
    ).toEqual(answer);
    expect(
      restored.conversations.find((chat) => chat.id === second)?.draft,
    ).toBe("Bản nháp riêng");
    store.selectConversation(first);
    expect(open().getSnapshot().activeId).toBe(first);
  });
  it("marks interrupted turns without replaying and never resurrects deleted chats", () => {
    const store = open();
    const id = store.getSnapshot().activeId!;
    store.appendExchange(id, { id: "pending", question: "Đang hỏi" });
    const reloaded = open();
    expect(reloaded.getSnapshot().conversations[0].exchanges[0]).toMatchObject({
      cancelled: true,
      error: expect.stringContaining("gián đoạn"),
    });
    reloaded.deleteConversation(id);
    reloaded.finishExchange(id, "pending", { answer });
    expect(
      open()
        .getSnapshot()
        .conversations.some((chat) => chat.id === id),
    ).toBe(false);
  });
  it("debounces drafts and flushes them on the last unsubscribe", () => {
    vi.useFakeTimers();
    const setItem = vi.fn();
    const store = open(() => ({ getItem: () => null, setItem }));
    store.setDraft(store.getSnapshot().activeId!, "Nháp");
    expect(setItem).not.toHaveBeenCalled();
    vi.advanceTimersByTime(300);
    expect(setItem).toHaveBeenCalledTimes(1);
    store.setDraft(store.getSnapshot().activeId!, "Nháp mới");
    subscriptions.pop()!();
    expect(setItem).toHaveBeenCalledTimes(2);
    expect(JSON.parse(setItem.mock.calls[1][1]).conversations[0].draft).toBe(
      "Nháp mới",
    );
  });
  it("keeps answers in memory and reports blocked storage, then allows saving again", () => {
    let blocked = true;
    const store = open(() => ({
      getItem: () => null,
      setItem: (key, value) => {
        if (blocked) throw new DOMException("quota", "QuotaExceededError");
        localStorage.setItem(key, value);
      },
    }));
    const id = store.getSnapshot().activeId!;
    store.appendExchange(id, { id: "turn", question: "hello" });
    store.finishExchange(id, "turn", { answer });
    expect(store.getSnapshot().storageError).toContain("Không lưu được");
    expect(store.getSnapshot().conversations[0].exchanges[0].answer).toEqual(
      answer,
    );
    blocked = false;
    store.flush();
    expect(store.getSnapshot().storageError).toBeNull();
    expect(localStorage.getItem(CHAT_STORAGE_KEY)).toContain(answer.answer);
  });
  it.each(["{bad", JSON.stringify({ version: 99 }), "x".repeat(2_000_001)])(
    "recovers from invalid storage without crashing",
    (raw) => {
      localStorage.setItem(CHAT_STORAGE_KEY, raw);
      const store = open();
      expect(store.getSnapshot().ready).toBe(true);
      expect(store.getSnapshot().storageError).toContain("Không đọc được");
      expect(store.getSnapshot().conversations).toHaveLength(1);
    },
  );
  it("preserves another chat changed by another tab while flushing a local draft", () => {
    const store = open();
    const first = store.getSnapshot().activeId!;
    store.appendExchange(first, { id: "one", question: "one", answer });
    const second = store.newConversation()!;
    store.setDraft(second, "local");
    const remote = parseConversations(localStorage.getItem(CHAT_STORAGE_KEY)!);
    remote.conversations.find((chat) => chat.id === first)!.draft = "remote";
    const raw = JSON.stringify(remote);
    localStorage.setItem(CHAT_STORAGE_KEY, raw);
    window.dispatchEvent(
      new StorageEvent("storage", { key: CHAT_STORAGE_KEY, newValue: raw }),
    );
    store.flush();
    const saved = parseConversations(localStorage.getItem(CHAT_STORAGE_KEY)!);
    expect(saved.conversations.find((chat) => chat.id === first)?.draft).toBe(
      "remote",
    );
    expect(saved.conversations.find((chat) => chat.id === second)?.draft).toBe(
      "local",
    );
  });
  it("enforces chat and exchange limits without removing old content", () => {
    const store = open();
    for (let index = 0; index < MAX_CONVERSATIONS; index++) {
      store.appendExchange(store.getSnapshot().activeId!, {
        id: `turn-${index}`,
        question: `q${index}`,
        answer,
      });
      if (index < MAX_CONVERSATIONS - 1) store.newConversation();
    }
    expect(store.newConversation()).toBeNull();
    expect(store.getSnapshot().conversations).toHaveLength(MAX_CONVERSATIONS);
    const id = store.getSnapshot().activeId!;
    for (let index = 1; index < MAX_EXCHANGES; index++)
      store.appendExchange(id, { id: `extra-${index}`, question: "q", answer });
    expect(store.appendExchange(id, { id: "overflow", question: "q" })).toBe(
      false,
    );
    expect(
      store.getSnapshot().conversations.find((chat) => chat.id === id)
        ?.exchanges,
    ).toHaveLength(MAX_EXCHANGES);
  });
});

describe("pinned conversation ordering", () => {
  const chat = (
    id: string,
    updatedAt: number,
    pinned?: boolean,
  ): Conversation => ({
    id,
    createdAt: 0,
    updatedAt,
    pinned,
    draft: "",
    exchanges: [],
  });
  it("sorts pinned chats before newer unpinned chats, using recency in each group", () => {
    const chats = [
      chat("old", 1),
      chat("pinned-old", 2, true),
      chat("new", 10),
      chat("pinned-new", 3, true),
    ];
    expect(
      chats
        .slice()
        .sort(compareConversations)
        .map((item) => item.id),
    ).toEqual(["pinned-new", "pinned-old", "new", "old"]);
    chats[1].pinned = false;
    expect(
      chats
        .slice()
        .sort(compareConversations)
        .map((item) => item.id),
    ).toEqual(["pinned-new", "new", "pinned-old", "old"]);
  });
  it("loads old history without pins and rejects a malformed pinned flag", () => {
    const old = chat("old", 1);
    delete old.pinned;
    const document = { version: 1, activeId: "old", conversations: [old] };
    expect(
      parseConversations(JSON.stringify(document)).conversations[0].pinned,
    ).toBeUndefined();
    expect(() =>
      parseConversations(
        JSON.stringify({
          ...document,
          conversations: [{ ...old, pinned: "true" }],
        }),
      ),
    ).toThrow();
  });
});

describe("local conversation search", () => {
  const chat: Conversation = {
    id: "search",
    createdAt: 1,
    updatedAt: 2,
    title: "Kế hoạch ĐÀO TẠO",
    draft: "Bản nháp riêng",
    exchanges: [
      {
        id: "turn",
        question: "Tôi muốn học TypeScript",
        answer: { ...answer, answer: "Điều kiện đầu tiên: hiểu JavaScript." },
      },
    ],
  };
  it.each([
    "",
    "  ",
    "DAO TAO",
    "kế HOẠCH",
    "Toi muon hoc",
    "TYPEscript",
    "dieu kien dau tien",
    "bản nháp",
    "nhap rieng",
  ])(
    "matches titles, questions, answers and drafts ignoring Vietnamese accents: %s",
    (query) => {
      expect(matchesConversation(chat, query)).toBe(true);
    },
  );
  it("supports old unnamed chats and does not search model metadata", () => {
    const old = { ...chat, title: undefined };
    expect(conversationTitle(old)).toBe("Tôi muốn học TypeScript");
    expect(matchesConversation(old, "toi muon hoc")).toBe(true);
    expect(matchesConversation(chat, "test-model")).toBe(false);
    expect(matchesConversation(chat, "không tồn tại")).toBe(false);
  });
});

describe("bounded model context", () => {
  const turn = (id: number): Exchange => ({
    id: String(id),
    question: `q${id}`,
    answer: { ...answer, answer: `a${id}` },
  });
  it("keeps chronological complete pairs from the latest twelve successful turns", () => {
    const history = conversationContext(
      [
        ...Array.from({ length: 14 }, (_, id) => turn(id)),
        { id: "failed", question: "failed", error: "timeout" },
        { id: "pending", question: "pending" },
        { id: "cancelled", question: "cancelled", cancelled: true },
      ],
      "next",
    );
    expect(history).toHaveLength(24);
    expect(history[0]).toEqual({ role: "user", content: "q2" });
    expect(history.at(-1)).toEqual({ role: "assistant", content: "a13" });
    expect(
      questionSchema.safeParse({ question: "next", history }).success,
    ).toBe(true);
  });
  it("counts Unicode codepoints and drops whole pairs when the budget is exhausted", () => {
    const exchanges = [
      turn(0),
      {
        ...turn(1),
        question: "😀".repeat(3998),
        answer: { ...answer, answer: "😀".repeat(4000) },
      },
    ];
    const history = conversationContext(exchanges, "😀".repeat(4000));
    expect(history).toHaveLength(2);
    expect(
      questionSchema.safeParse({ question: "😀".repeat(4000), history })
        .success,
    ).toBe(true);
    expect(
      conversationContext(
        [{ ...turn(0), answer: { ...answer, answer: "a".repeat(12000) } }],
        "q",
      ),
    ).toEqual([]);
  });
});
