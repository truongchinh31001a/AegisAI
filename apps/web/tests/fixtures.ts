import type { Answer } from "@/lib/contracts";

export const answer: Answer = {
  answer: "Đây là câu trả lời thử nghiệm.",
  model: "test-model",
  provider: "ollama",
  verification_status: "unverified",
  notice: "Câu trả lời chưa được xác minh.",
  usage: {
    llm_calls: 1,
    tool_calls: null,
    input_tokens: 10,
    output_tokens: 8,
    total_tokens: 18,
    cost_usd: null,
  },
};
