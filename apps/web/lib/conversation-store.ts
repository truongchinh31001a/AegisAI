import {
  CHAT_STORAGE_KEY,
  MAX_CONVERSATIONS,
  MAX_EXCHANGES,
  MAX_STORAGE_CHARACTERS,
  parseConversations,
  conversationNameSchema,
  INTERRUPTED_EXCHANGE_ERROR,
  type Conversation,
  type ConversationDocument,
  type Exchange,
} from "./conversations";
import {
  mergeConversationBackup,
  readConversationBackup,
  serializeConversationBackup,
} from "./conversation-backup";

type Snapshot = ConversationDocument & {
  ready: boolean;
  storageError: string | null;
};
const EMPTY: Snapshot = {
  version: 1,
  conversations: [],
  activeId: null,
  ready: false,
  storageError: null,
};
const SAVE_ERROR =
  "Không lưu được lịch sử trên trình duyệt. Nội dung mới chỉ còn trong tab này; hãy giải phóng bộ nhớ hoặc cho phép lưu trữ.";

export function createConversationStore(
  storage: () => Pick<Storage, "getItem" | "setItem"> = () =>
    window.localStorage,
) {
  let state: Snapshot = EMPTY;
  let initialized = false;
  let draftTimer: ReturnType<typeof setTimeout> | null = null;
  const dirty = new Set<string>();
  const deleted = new Set<string>();
  const listeners = new Set<() => void>();
  const emit = () => {
    for (const listener of listeners) listener();
  };
  const blank = (): Conversation => ({
    id: crypto.randomUUID(),
    createdAt: Date.now(),
    updatedAt: Date.now(),
    draft: "",
    exchanges: [],
  });
  function merge(incoming: ConversationDocument): ConversationDocument {
    const local = new Map(state.conversations.map((chat) => [chat.id, chat]));
    const conversations = incoming.conversations
      .filter((chat) => !deleted.has(chat.id))
      .map((chat) =>
        dirty.has(chat.id) ? (local.get(chat.id) ?? chat) : chat,
      );
    for (const chat of state.conversations) {
      if (
        dirty.has(chat.id) &&
        !deleted.has(chat.id) &&
        !conversations.some((item) => item.id === chat.id)
      )
        conversations.push(chat);
    }
    if (!conversations.length) {
      const chat = blank();
      dirty.add(chat.id);
      conversations.push(chat);
    }
    const activeId = conversations.some((chat) => chat.id === state.activeId)
      ? state.activeId
      : (incoming.activeId ?? conversations[0].id);
    return {
      version: 1,
      conversations,
      activeId: conversations.some((chat) => chat.id === activeId)
        ? activeId
        : conversations[0].id,
    };
  }
  function save() {
    if (draftTimer) {
      clearTimeout(draftTimer);
      draftTimer = null;
    }
    try {
      const raw = storage().getItem(CHAT_STORAGE_KEY);
      let incoming: ConversationDocument = {
        version: 1,
        conversations: [],
        activeId: null,
      };
      try {
        if (raw) incoming = parseConversations(raw);
      } catch {
        incoming = state;
      }
      const document = merge(incoming);
      const data = JSON.stringify(document);
      if (data.length > MAX_STORAGE_CHARACTERS)
        throw new Error("Storage limit");
      parseConversations(data);
      storage().setItem(CHAT_STORAGE_KEY, data);
      dirty.clear();
      deleted.clear();
      state = { ...state, ...document, storageError: null };
      emit();
    } catch {
      state = { ...state, storageError: SAVE_ERROR };
      emit();
    }
  }
  function publish(next: Snapshot, immediate = true) {
    state = next;
    emit();
    if (immediate) save();
    else {
      if (draftTimer) clearTimeout(draftTimer);
      draftTimer = setTimeout(save, 300);
    }
  }
  function load() {
    let data: ConversationDocument = {
      version: 1,
      conversations: [],
      activeId: null,
    };
    let error: string | null = null;
    try {
      const raw = storage().getItem(CHAT_STORAGE_KEY);
      if (raw) data = parseConversations(raw);
    } catch {
      error =
        "Không đọc được lịch sử đã lưu. Bạn vẫn có thể trò chuyện trong tab này.";
    }
    let interrupted = false;
    const conversations = data.conversations.map((chat) => ({
      ...chat,
      exchanges: chat.exchanges.map((item) => {
        if (item.answer || item.error) return item;
        interrupted = true;
        dirty.add(chat.id);
        return { ...item, error: INTERRUPTED_EXCHANGE_ERROR, cancelled: true };
      }),
    }));
    if (!conversations.length) {
      const chat = blank();
      dirty.add(chat.id);
      conversations.push(chat);
    }
    state = {
      ...data,
      conversations,
      activeId: data.activeId ?? conversations[0].id,
      ready: true,
      storageError: error,
    };
    if (interrupted) save();
  }
  function editChat(
    id: string,
    edit: (chat: Conversation) => Conversation,
    immediate = true,
  ): boolean {
    if (!state.conversations.some((chat) => chat.id === id)) return false;
    dirty.add(id);
    publish(
      {
        ...state,
        conversations: state.conversations.map((chat) =>
          chat.id === id ? edit(chat) : chat,
        ),
      },
      immediate,
    );
    return true;
  }
  function newConversation(): string | null {
    const empty = state.conversations.find(
      (chat) =>
        !chat.title &&
        !chat.pinned &&
        !chat.exchanges.length &&
        !chat.draft.trim(),
    );
    if (empty) {
      publish({ ...state, activeId: empty.id });
      return empty.id;
    }
    if (state.conversations.length >= MAX_CONVERSATIONS) {
      state = {
        ...state,
        storageError: `Đã đạt giới hạn ${MAX_CONVERSATIONS} hội thoại. Hãy xóa hội thoại cũ trước khi tạo mới.`,
      };
      emit();
      return null;
    }
    const chat = blank();
    dirty.add(chat.id);
    publish({
      ...state,
      activeId: chat.id,
      conversations: [chat, ...state.conversations],
    });
    return chat.id;
  }
  function onStorage(event: StorageEvent) {
    if (event.key !== CHAT_STORAGE_KEY && event.key !== null) return;
    try {
      const incoming = event.newValue
        ? parseConversations(event.newValue)
        : { version: 1 as const, conversations: [], activeId: null };
      state = {
        ...state,
        ...merge(incoming),
      };
      emit();
    } catch {
      state = {
        ...state,
        storageError:
          "Lịch sử ở tab khác không hợp lệ; nội dung hiện tại được giữ nguyên.",
      };
      emit();
    }
  }
  return {
    getSnapshot: () => state,
    getServerSnapshot: () => EMPTY,
    subscribe(listener: () => void) {
      if (!initialized) {
        initialized = true;
        load();
      }
      listeners.add(listener);
      if (listeners.size === 1) {
        window.addEventListener("pagehide", save);
        window.addEventListener("storage", onStorage);
      }
      return () => {
        listeners.delete(listener);
        if (!listeners.size) {
          if (draftTimer) save();
          window.removeEventListener("pagehide", save);
          window.removeEventListener("storage", onStorage);
        }
      };
    },
    newConversation,
    exportConversations(): string {
      return serializeConversationBackup(state);
    },
    importConversations(raw: string) {
      const plan = mergeConversationBackup(state, readConversationBackup(raw));
      if (plan.additions.length) {
        const keptIds = new Set(
          plan.document.conversations.map((chat) => chat.id),
        );
        for (const chat of state.conversations)
          if (!keptIds.has(chat.id)) {
            deleted.add(chat.id);
            dirty.delete(chat.id);
          }
        for (const chat of plan.additions) {
          deleted.delete(chat.id);
          dirty.add(chat.id);
        }
        publish({ ...state, ...plan.document });
      }
      return {
        added: plan.additions.length,
        skipped: plan.skipped,
        copies: plan.copies,
        saved: !state.storageError,
      };
    },
    setConversationPinned(id: string, pinned: boolean): boolean {
      return editChat(id, (chat) => ({ ...chat, pinned }));
    },
    renameConversation(id: string, title: string): boolean {
      const parsed = conversationNameSchema.safeParse(title);
      if (!parsed.success) return false;
      // Renaming leaves IDs, exchanges, draft and chronological order intact.
      return editChat(id, (chat) => ({ ...chat, title: parsed.data }));
    },
    selectConversation(id: string) {
      if (state.conversations.some((chat) => chat.id === id))
        publish({ ...state, activeId: id });
    },
    deleteConversation(id: string) {
      deleted.add(id);
      dirty.delete(id);
      const conversations = state.conversations.filter(
        (chat) => chat.id !== id,
      );
      if (!conversations.length) {
        const chat = blank();
        dirty.add(chat.id);
        conversations.push(chat);
      }
      publish({
        ...state,
        conversations,
        activeId: id === state.activeId ? conversations[0].id : state.activeId,
      });
    },
    setDraft(id: string, draft: string, restoreOnly = false) {
      editChat(
        id,
        (chat) => ({
          ...chat,
          draft: restoreOnly ? chat.draft || draft : draft,
        }),
        false,
      );
    },
    appendExchange(id: string, exchange: Exchange): boolean {
      const chat = state.conversations.find((item) => item.id === id);
      if (!chat) return false;
      if (chat.exchanges.length >= MAX_EXCHANGES) {
        state = {
          ...state,
          storageError: `Hội thoại đã đạt ${MAX_EXCHANGES} lượt. Hãy tạo hội thoại mới.`,
        };
        emit();
        return false;
      }
      return editChat(id, (item) => ({
        ...item,
        draft: "",
        updatedAt: Date.now(),
        exchanges: [...item.exchanges, exchange],
      }));
    },
    finishExchange(
      id: string,
      exchangeId: string,
      result: Pick<Exchange, "answer" | "error" | "cancelled">,
    ) {
      editChat(id, (chat) => ({
        ...chat,
        updatedAt: Date.now(),
        exchanges: chat.exchanges.map((item) =>
          item.id === exchangeId && !item.answer && !item.error
            ? { ...item, ...result }
            : item,
        ),
      }));
    },
    flush: save,
  };
}
export type ConversationStore = ReturnType<typeof createConversationStore>;
