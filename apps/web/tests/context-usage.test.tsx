import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ContextUsageMeter } from "@/components/context-usage-meter";
import {
  contextLevel,
  DEFAULT_CONTEXT_POLICY,
  measuredContext,
  previewContext,
} from "@/lib/context-usage";
import { answerSchema, readinessSchema } from "@/lib/contracts";
import type { Conversation } from "@/lib/conversations";
import { answer } from "./fixtures";

const chat: Conversation = {
  id: "chat",
  createdAt: 0,
  updatedAt: 1,
  draft: "",
  exchanges: [],
};
const measured = (input: number | null, output: number | null = 100) => ({
  ...chat,
  exchanges: [
    {
      id: "turn",
      question: "hello",
      answer: {
        ...answer,
        context_usage: {
          ...DEFAULT_CONTEXT_POLICY,
          input_tokens: input,
          output_tokens: output,
        },
      },
    },
  ],
});

describe("context usage accounting", () => {
  it.each([
    [6553, "normal"],
    [6554, "warning"],
    [7782, "warning"],
    [7783, "critical"],
    [9000, "critical"],
    [null, "unknown"],
  ] as const)("classifies threshold %s as %s", (tokens, expected) => {
    expect(contextLevel(tokens, 8192)).toBe(expected);
  });
  it("requires measured input and treats missing output as a lower bound", () => {
    expect(measuredContext(undefined)).toBeNull();
    expect(
      measuredContext({
        ...DEFAULT_CONTEXT_POLICY,
        input_tokens: null,
        output_tokens: 100,
      }),
    ).toBeNull();
    expect(
      measuredContext({
        ...DEFAULT_CONTEXT_POLICY,
        input_tokens: 7000,
        output_tokens: null,
      }),
    ).toEqual({ tokens: 7000, window: 8192, lowerBound: true });
    expect(
      measuredContext({
        ...DEFAULT_CONTEXT_POLICY,
        input_tokens: 0,
        output_tokens: 0,
      })?.tokens,
    ).toBe(0);
  });
  it("estimates only selected history, includes output reserve, and never modifies stored exchanges", () => {
    const source = {
      ...chat,
      draft: "Câu hỏi tiếp theo",
      exchanges: Array.from({ length: 14 }, (_, index) => ({
        id: String(index),
        question: "q",
        answer,
      })),
    };
    const before = structuredClone(source);
    const result = previewContext(source, false, DEFAULT_CONTEXT_POLICY);
    expect(result.selectedTurns).toBe(12);
    expect(result.omittedTurns).toBe(2);
    expect(result.tokens).toBeGreaterThan(512);
    expect(source).toEqual(before);
    expect(
      previewContext({ ...source, draft: "" }, false, DEFAULT_CONTEXT_POLICY)
        .tokens,
    ).toBeNull();
  });
  it("keeps the pending estimate tied to the sent question while the next draft is edited", () => {
    const source = {
      ...chat,
      draft: "Nháp khác".repeat(300),
      exchanges: [{ id: "pending", question: "Câu đang chạy" }],
    };
    expect(previewContext(source, true, DEFAULT_CONTEXT_POLICY)).toEqual(
      previewContext({ ...source, draft: "" }, true, DEFAULT_CONTEXT_POLICY),
    );
  });
  it("accepts legacy responses and round-trips new metadata while rejecting invalid policy", () => {
    expect(answerSchema.safeParse(answer).success).toBe(true);
    expect(
      answerSchema.parse(measured(7000).exchanges[0].answer).context_usage
        ?.input_tokens,
    ).toBe(7000);
    expect(
      readinessSchema.safeParse({ status: "ready", error_code: null }).success,
    ).toBe(true);
    expect(
      readinessSchema.safeParse({
        status: "ready",
        error_code: null,
        context_policy: { window_tokens: 8192, max_output_tokens: 9000 },
      }).success,
    ).toBe(false);
  });
});

describe("context indicator", () => {
  it("shows unknown instead of fake zero for old stored answers", () => {
    render(
      <ContextUsageMeter
        chat={{ ...chat, exchanges: [{ id: "legacy", question: "q", answer }] }}
        busy={false}
      />,
    );
    expect(screen.queryByRole("meter")).not.toBeInTheDocument();
    expect(screen.getByText(/Chưa có số đo; giới hạn/)).toBeInTheDocument();
  });
  it("warns above 80% using actual prompt and output, not aggregate billing usage", () => {
    const source = measured(6500, 200);
    source.exchanges[0].answer.usage = { ...answer.usage, total_tokens: 20000 };
    render(<ContextUsageMeter chat={source} busy={false} />);
    expect(screen.getByRole("meter")).toHaveAttribute("aria-valuenow", "6700");
    expect(screen.getByRole("status")).toHaveTextContent("từ 80%");
    expect(screen.getByText(/6.700 \/ 8.192 token/)).toBeInTheDocument();
  });
  it("clamps the visual bar at capacity while keeping over-limit counts visible", () => {
    render(<ContextUsageMeter chat={measured(8000, 1000)} busy={false} />);
    expect(screen.getByRole("meter")).toHaveAttribute("aria-valuenow", "8192");
    expect(screen.getByText(/9.000 \/ 8.192 token/)).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("95%");
  });
  it("clearly labels estimated next usage and gives the actual last measurement separately", () => {
    render(
      <ContextUsageMeter
        chat={{ ...measured(7000, 100), draft: "Câu hỏi ngắn" }}
        busy={false}
        policy={DEFAULT_CONTEXT_POLICY}
      />,
    );
    expect(screen.getByRole("meter")).toHaveAttribute(
      "aria-label",
      "Ước tính lượt tiếp theo context",
    );
    expect(screen.getByRole("status")).toHaveTextContent(
      "Lượt thành công gần nhất",
    );
    expect(screen.getByText(/7.000 token vào/)).toBeInTheDocument();
  });
});
