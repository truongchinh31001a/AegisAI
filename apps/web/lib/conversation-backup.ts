import {
  conversationSchema,
  INTERRUPTED_EXCHANGE_ERROR,
  MAX_STORAGE_CHARACTERS,
  parseConversations,
  type Conversation,
  type ConversationDocument,
} from "./conversations";

// A UTF-16 code unit needs at most three UTF-8 bytes; allow an optional BOM.
export const MAX_BACKUP_BYTES = MAX_STORAGE_CHARACTERS * 3 + 3;
export class ConversationBackupError extends Error {}

export function isPristineConversation(chat: Conversation): boolean {
  return (
    !chat.title && !chat.pinned && chat.draft === "" && !chat.exchanges.length
  );
}

export function readConversationBackup(raw: string): ConversationDocument {
  try {
    return parseConversations(raw.startsWith("\uFEFF") ? raw.slice(1) : raw);
  } catch {
    throw new ConversationBackupError(
      "File JSON không đúng định dạng lịch sử AegisAI v1 hoặc vượt giới hạn. Lịch sử hiện tại chưa thay đổi.",
    );
  }
}

export function serializeConversationBackup(
  document: ConversationDocument,
): string {
  const conversations = document.conversations.filter(
    (chat) => !isPristineConversation(chat),
  );
  const data = JSON.stringify({
    version: 1,
    activeId: conversations.some((chat) => chat.id === document.activeId)
      ? document.activeId
      : null,
    conversations,
  });
  readConversationBackup(data);
  return data;
}

function restoredConversation(chat: Conversation): Conversation {
  return {
    ...chat,
    exchanges: chat.exchanges.map((item) =>
      item.answer || item.error
        ? item
        : { ...item, error: INTERRUPTED_EXCHANGE_ERROR, cancelled: true },
    ),
  };
}

function fingerprint(chat: Conversation): string {
  // Canonical schema order, with equivalent false/absent flags and no chat ID.
  const restored = restoredConversation(chat);
  const canonical = conversationSchema.parse({
    ...restored,
    id: "canonical",
    pinned: Boolean(restored.pinned),
    exchanges: restored.exchanges.map((item) => ({
      ...item,
      cancelled: Boolean(item.cancelled),
    })),
  });
  return JSON.stringify(canonical);
}

export function mergeConversationBackup(
  current: ConversationDocument,
  incoming: ConversationDocument,
) {
  const fingerprints = new Set(current.conversations.map(fingerprint));
  const ids = new Set(current.conversations.map((chat) => chat.id));
  const additions: Conversation[] = [];
  const idMap = new Map<string, string>();
  let skipped = 0;
  let copies = 0;
  for (const original of incoming.conversations) {
    if (isPristineConversation(original)) {
      skipped++;
      continue;
    }
    const identity = fingerprint(original);
    if (fingerprints.has(identity)) {
      skipped++;
      continue;
    }
    const chat = restoredConversation(original);
    if (ids.has(chat.id)) {
      // A conflicting backup is a separate copy, never an overwrite.
      do {
        chat.id = crypto.randomUUID();
      } while (ids.has(chat.id));
      copies++;
    }
    ids.add(chat.id);
    fingerprints.add(identity);
    idMap.set(original.id, chat.id);
    additions.push(chat);
  }
  if (!additions.length)
    return { document: current, additions, skipped, copies };
  const kept = current.conversations.filter(
    (chat) => !isPristineConversation(chat),
  );
  const conversations = [...kept, ...additions];
  const activeId = kept.some((chat) => chat.id === current.activeId)
    ? current.activeId
    : (idMap.get(incoming.activeId ?? "") ?? additions[0].id);
  const document: ConversationDocument = {
    version: 1,
    activeId,
    conversations,
  };
  try {
    parseConversations(JSON.stringify(document));
  } catch {
    throw new ConversationBackupError(
      "Không đủ chỗ để nhập toàn bộ file: tối đa 30 hội thoại, 100 lượt mỗi hội thoại và 2 triệu ký tự lưu trữ. Lịch sử hiện tại chưa thay đổi.",
    );
  }
  return { document, additions, skipped, copies };
}
