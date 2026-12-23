import { z } from "zod";

export const MAX_HISTORY_MESSAGES = 24;
export const MAX_CONTEXT_CHARACTERS = 12000;
export const historyMessageSchema = z
  .object({
    role: z.enum(["user", "assistant"]),
    content: z
      .string()
      .min(1)
      .refine(
        (value) =>
          value.trim().length > 0 &&
          Array.from(value).length <= MAX_CONTEXT_CHARACTERS,
      ),
  })
  .strict();
export type HistoryMessage = z.infer<typeof historyMessageSchema>;

export const questionSchema = z
  .object({
    question: z
      .string()
      .trim()
      .min(1)
      .refine((value) => Array.from(value).length <= 4000),
    history: z.array(historyMessageSchema).max(MAX_HISTORY_MESSAGES).optional(),
  })
  .strict()
  .refine(
    ({ question, history = [] }) =>
      history.length % 2 === 0 &&
      history.every(
        (message, index) =>
          message.role === (index % 2 === 0 ? "user" : "assistant"),
      ) &&
      Array.from(question).length +
        history.reduce(
          (size, message) => size + Array.from(message.content).length,
          0,
        ) <=
        MAX_CONTEXT_CHARACTERS,
  );

const measurement = z.number().int().nonnegative().nullable();
export const contextPolicySchema = z
  .object({
    window_tokens: z.number().int().min(1024).max(262144),
    max_output_tokens: z.number().int().min(1),
  })
  .refine((value) => value.max_output_tokens <= value.window_tokens);
export type ContextPolicy = z.infer<typeof contextPolicySchema>;
const contextUsageSchema = z
  .object({
    window_tokens: z.number().int().min(1024).max(262144),
    max_output_tokens: z.number().int().min(1),
    input_tokens: measurement,
    output_tokens: measurement,
  })
  .refine((value) => value.max_output_tokens <= value.window_tokens);
export type ContextUsage = z.infer<typeof contextUsageSchema>;

export const answerSchema = z.object({
  answer: z.string().min(1),
  provider: z.string().min(1),
  model: z.string().min(1),
  verification_status: z.literal("unverified"),
  notice: z.string().min(1),
  context_usage: contextUsageSchema.nullable().optional(),
  usage: z.object({
    llm_calls: measurement,
    tool_calls: measurement,
    input_tokens: measurement,
    output_tokens: measurement,
    total_tokens: measurement,
    cost_usd: z
      .union([z.string().regex(/^\d+(\.\d+)?$/), z.number().nonnegative()])
      .nullable(),
  }),
});

export const healthSchema = z.object({
  status: z.literal("ok"),
  service: z.string(),
  version: z.string(),
});

const recoverySchema = z
  .object({
    retry_count: z.number().int().nonnegative(),
    retry_in_progress: z.boolean(),
    next_retry_in_seconds: z.number().nonnegative().nullable(),
  })
  .refine(
    (value) =>
      !value.retry_in_progress ||
      (value.retry_count > 0 && value.next_retry_in_seconds === null),
  );

export const readinessSchema = z
  .object({
    status: z.enum([
      "ready",
      "not_started",
      "warming",
      "failed",
      "unsupported_provider",
    ]),
    error_code: z.string().nullable(),
    // Older API versions have no recovery telemetry; never invent counters for them.
    recovery: recoverySchema.optional(),
    context_policy: contextPolicySchema.optional(),
  })
  .refine(({ status, recovery }) => {
    if (!recovery) return true;
    if (["ready", "not_started", "unsupported_provider"].includes(status)) {
      return (
        recovery.retry_count === 0 &&
        !recovery.retry_in_progress &&
        recovery.next_retry_in_seconds === null
      );
    }
    if (status === "warming")
      return (
        recovery.next_retry_in_seconds === null &&
        (recovery.retry_in_progress || recovery.retry_count === 0)
      );
    return !recovery.retry_in_progress;
  });

export type Answer = z.infer<typeof answerSchema>;
export type Health = z.infer<typeof healthSchema>;
export type Readiness = z.infer<typeof readinessSchema>;

export const errorMessages: Record<string, string> = {
  INVALID_INPUT: "Câu hỏi không hợp lệ. Vui lòng nhập từ 1 đến 4.000 ký tự.",
  FORBIDDEN: "Yêu cầu đã bị từ chối quyền truy cập.",
  TIMEOUT: "Mô hình phản hồi quá lâu. Bạn có thể gửi lại câu hỏi.",
  PROVIDER_UNAVAILABLE:
    "Mô hình chưa sẵn sàng. Kiểm tra kết nối và thử lại sau.",
  BUDGET_EXCEEDED: "Yêu cầu vượt giới hạn sử dụng hiện tại.",
  VERIFICATION_FAILED: "Phản hồi không đúng định dạng. Vui lòng thử lại.",
  INTERNAL_ERROR: "Không thể xử lý yêu cầu lúc này. Vui lòng thử lại sau.",
  API_UNAVAILABLE: "Không kết nối được API. Hãy kiểm tra backend đang chạy.",
};
