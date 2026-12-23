import type { ContextPolicy, ContextUsage } from "./contracts";
import { conversationContext, type Conversation } from "./conversations";

export const DEFAULT_CONTEXT_POLICY: ContextPolicy = {
  window_tokens: 8192,
  max_output_tokens: 512,
};
export const CONTEXT_WARNING_RATIO = 0.8;
export const CONTEXT_CRITICAL_RATIO = 0.95;

export function contextLevel(tokens: number | null, window: number) {
  if (tokens === null) return "unknown";
  const ratio = tokens / window;
  return ratio >= CONTEXT_CRITICAL_RATIO
    ? "critical"
    : ratio >= CONTEXT_WARNING_RATIO
      ? "warning"
      : "normal";
}

export function measuredContext(usage: ContextUsage | null | undefined) {
  if (!usage || usage.input_tokens === null) return null;
  return {
    tokens: usage.input_tokens + (usage.output_tokens ?? 0),
    window: usage.window_tokens,
    lowerBound: usage.output_tokens === null,
  };
}

export function previewContext(
  chat: Conversation,
  busy: boolean,
  policy: ContextPolicy,
) {
  const pending = busy ? chat.exchanges.at(-1) : undefined;
  const question =
    pending && !pending.answer && !pending.error
      ? pending.question
      : chat.draft.trim();
  const completed = chat.exchanges.filter(
    (item) => item.answer && !item.error && !item.cancelled,
  );
  const history = conversationContext(chat.exchanges, question);
  const selectedTurns = history.length / 2;
  if (!question.trim())
    return {
      tokens: null,
      selectedTurns,
      omittedTurns: completed.length - selectedTurns,
    };
  // Deliberately approximate: UTF-8 bytes / 3, plus system/template allowances,
  // rounded up to 64 tokens and the full output allowance. This is not a tokenizer.
  const bytes = [question, ...history.map((item) => item.content)].reduce(
    (sum, text) => sum + new TextEncoder().encode(text).length,
    0,
  );
  const tokens =
    Math.ceil((bytes / 3 + 256 + (history.length + 1) * 12) / 64) * 64 +
    policy.max_output_tokens;
  return {
    tokens,
    selectedTurns,
    omittedTurns: completed.length - selectedTurns,
  };
}
