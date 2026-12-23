import { z } from "zod";
import {
  answerSchema,
  MAX_CONTEXT_CHARACTERS,
  MAX_HISTORY_MESSAGES,
  type HistoryMessage,
} from "./contracts";

export const CHAT_STORAGE_KEY = "aegis-conversations-v1";
export const MAX_CONVERSATIONS = 30;
export const MAX_EXCHANGES = 100;
export const MAX_STORAGE_CHARACTERS = 2_000_000;
export const MAX_CONVERSATION_TITLE_CHARACTERS = 80;
export const INTERRUPTED_EXCHANGE_ERROR =
  "Yêu cầu bị gián đoạn khi rời trang hoặc tải lại. Bạn có thể thử lại.";

export const conversationNameSchema = z
  .string()
  .trim()
  .min(1)
  .refine(
    (value) => Array.from(value).length <= MAX_CONVERSATION_TITLE_CHARACTERS,
  );

const exchangeSchema = z
  .object({
    id: z.string().min(1).max(80),
    question: z
      .string()
      .min(1)
      .refine((value) => Array.from(value).length <= 4000),
    answer: answerSchema.optional(),
    error: z.string().max(1000).optional(),
    cancelled: z.boolean().optional(),
  })
  .strict()
  .refine((item) => !(item.answer && (item.error || item.cancelled)));
export const conversationSchema = z
  .object({
    id: z.string().min(1).max(80),
    createdAt: z.number().int().nonnegative(),
    updatedAt: z.number().int().nonnegative(),
    title: conversationNameSchema.optional(),
    pinned: z.boolean().optional(),
    draft: z.string().max(100_000),
    exchanges: z.array(exchangeSchema).max(MAX_EXCHANGES),
  })
  .strict()
  .refine(
    (chat) =>
      new Set(chat.exchanges.map((item) => item.id)).size ===
      chat.exchanges.length,
  );
const documentSchema = z
  .object({
    version: z.literal(1),
    activeId: z.string().nullable(),
    conversations: z.array(conversationSchema).max(MAX_CONVERSATIONS),
  })
  .strict()
  .refine(
    (data) =>
      new Set(data.conversations.map((chat) => chat.id)).size ===
        data.conversations.length &&
      (data.activeId === null ||
        data.conversations.some((chat) => chat.id === data.activeId)),
  );

export type Exchange = z.infer<typeof exchangeSchema>;
export type Conversation = z.infer<typeof conversationSchema>;
export type ConversationDocument = z.infer<typeof documentSchema>;

export function parseConversations(raw: string): ConversationDocument {
  if (raw.length > MAX_STORAGE_CHARACTERS)
    throw new Error("Stored history is too large");
  return documentSchema.parse(JSON.parse(raw));
}

export function conversationTitle(chat: Conversation): string {
  if (chat.title) return chat.title;
  return Array.from(
    chat.exchanges[0]?.question || chat.draft.trim() || "Cuộc trò chuyện mới",
  )
    .slice(0, 60)
    .join("");
}

/** Pinned chats first; preserve message recency within each group. */
export function compareConversations(a: Conversation, b: Conversation): number {
  return (
    Number(Boolean(b.pinned)) - Number(Boolean(a.pinned)) ||
    b.updatedAt - a.updatedAt
  );
}

function searchText(value: string): string {
  return value
    .normalize("NFD")
    .replace(/\p{M}/gu, "")
    .replace(/[đĐ]/g, "d")
    .toLowerCase()
    .replace(/\s+/g, " ")
    .trim();
}

/** Search stays local and does not change the conversation sent to Ollama. */
export function matchesConversation(
  chat: Conversation,
  query: string,
): boolean {
  const needle = searchText(query);
  if (!needle) return true;
  return [
    conversationTitle(chat),
    chat.draft,
    ...chat.exchanges.flatMap((item) => [
      item.question,
      item.answer?.answer ?? "",
    ]),
  ].some((value) => searchText(value).includes(needle));
}

/** Only completed pairs from this conversation, in a bounded contiguous suffix. */
export function conversationContext(
  exchanges: readonly Exchange[],
  question: string,
): HistoryMessage[] {
  const completed = exchanges.filter(
    (item) => item.answer && !item.error && !item.cancelled,
  );
  const history: HistoryMessage[] = [];
  let size = Array.from(question.trim()).length;
  for (const item of completed.slice().reverse()) {
    const answer = item.answer!;
    const pairSize =
      Array.from(item.question).length + Array.from(answer.answer).length;
    if (
      history.length + 2 > MAX_HISTORY_MESSAGES ||
      size + pairSize > MAX_CONTEXT_CHARACTERS
    )
      break;
    history.unshift(
      { role: "user", content: item.question },
      { role: "assistant", content: answer.answer },
    );
    size += pairSize;
  }
  return history;
}
