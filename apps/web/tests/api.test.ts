import { describe, expect, it, vi } from "vitest";
import { ask, getHealth, getReadiness } from "@/lib/api";
import { questionSchema, readinessSchema } from "@/lib/contracts";
import { answer } from "./fixtures";

function mockResponse(payload: unknown, status = 200) {
  const fetch = vi.fn().mockResolvedValue(Response.json(payload, { status }));
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

describe("API contract", () => {
  it("sends supplied history with the follow-up question", async () => {
    const fetch = mockResponse(answer);
    const history = [
      { role: "user", content: "q" },
      { role: "assistant", content: "a" },
    ] as const;
    await ask("next", new AbortController().signal, [...history]);
    expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({
      question: "next",
      history,
    });
  });
  it("sends a single question and accepts unverified measured output", async () => {
    const fetch = mockResponse(answer);
    expect(await ask("Xin chào", new AbortController().signal)).toEqual(answer);
    expect(fetch).toHaveBeenCalledWith(
      "/api/aegis/ask",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ question: "Xin chào" }),
        cache: "no-store",
      }),
    );
  });
  it("preserves unknown usage", async () => {
    mockResponse({
      ...answer,
      usage: {
        llm_calls: null,
        tool_calls: null,
        input_tokens: null,
        output_tokens: null,
        total_tokens: null,
        cost_usd: null,
      },
    });
    expect(
      (await ask("hello", new AbortController().signal)).usage.total_tokens,
    ).toBeNull();
  });
  it("rejects a response claiming verified status", async () => {
    mockResponse({ ...answer, verification_status: "verified" });
    await expect(
      ask("hello", new AbortController().signal),
    ).rejects.toMatchObject({ code: "VERIFICATION_FAILED" });
  });
  it.each([403, 429, 503, 504])(
    "preserves typed error for HTTP %s",
    async (status) => {
      mockResponse(
        { error: { code: "PROVIDER_UNAVAILABLE", message: "private details" } },
        status,
      );
      await expect(
        ask("hello", new AbortController().signal),
      ).rejects.toMatchObject({ code: "PROVIDER_UNAVAILABLE" });
    },
  );
  it("maps network failures to a safe message", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockRejectedValue(new Error("private network details")),
    );
    await expect(
      ask("hello", new AbortController().signal),
    ).rejects.toMatchObject({ code: "API_UNAVAILABLE" });
  });
  it("maps browser deadlines", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockRejectedValue(new DOMException("deadline", "TimeoutError")),
    );
    await expect(
      ask("hello", new AbortController().signal),
    ).rejects.toMatchObject({ code: "TIMEOUT" });
  });
  it("preserves cancellation", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockRejectedValue(new DOMException("stopped", "AbortError")),
    );
    await expect(
      ask("hello", new AbortController().signal),
    ).rejects.toMatchObject({ name: "AbortError" });
  });
  it.each([
    ["TimeoutError", { code: "TIMEOUT" }],
    ["AbortError", { name: "AbortError" }],
  ])("preserves %s while reading the response body", async (name, expected) => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        json: vi.fn().mockRejectedValue(new DOMException("private", name)),
      }),
    );
    await expect(
      ask("hello", new AbortController().signal),
    ).rejects.toMatchObject(expected);
  });
  it("reads warmup state from a 503", async () => {
    mockResponse({ status: "warming", error_code: null }, 503);
    expect(await getReadiness(new AbortController().signal)).toEqual({
      status: "warming",
      error_code: null,
    });
  });
  it("rejects contradictory readiness", async () => {
    mockResponse({ status: "ready", error_code: null }, 503);
    await expect(
      getReadiness(new AbortController().signal),
    ).rejects.toMatchObject({ code: "VERIFICATION_FAILED" });
  });
  it("does not mistake a failed readiness proxy for a warmup state", async () => {
    mockResponse({ error: { code: "API_UNAVAILABLE" } }, 503);
    await expect(getReadiness(new AbortController().signal)).rejects.toThrow();
  });
  it("validates health", async () => {
    mockResponse({ status: "ok", service: "aegis-ai", version: "0.1.0" });
    expect((await getHealth(new AbortController().signal)).status).toBe("ok");
  });
  it("preserves recovery telemetry from the backend", async () => {
    const payload = {
      status: "failed",
      error_code: "PROVIDER_UNAVAILABLE",
      recovery: {
        retry_count: 2,
        retry_in_progress: false,
        next_retry_in_seconds: 9.5,
      },
    };
    mockResponse(payload, 503);
    expect(await getReadiness(new AbortController().signal)).toEqual(payload);
  });
  it.each([
    { retry_count: -1, retry_in_progress: false, next_retry_in_seconds: 5 },
    { retry_count: 1.5, retry_in_progress: false, next_retry_in_seconds: 5 },
    { retry_count: 1, retry_in_progress: false, next_retry_in_seconds: -1 },
    {
      retry_count: 1,
      retry_in_progress: false,
      next_retry_in_seconds: Infinity,
    },
    { retry_count: 1, retry_in_progress: true, next_retry_in_seconds: 5 },
    { retry_count: 0, retry_in_progress: true, next_retry_in_seconds: null },
  ])("rejects invalid recovery telemetry", (recovery) => {
    expect(
      readinessSchema.safeParse({
        status: "failed",
        error_code: null,
        recovery,
      }).success,
    ).toBe(false);
  });
  it("rejects ready responses with stale recovery counters", () => {
    expect(
      readinessSchema.safeParse({
        status: "ready",
        error_code: null,
        recovery: {
          retry_count: 1,
          retry_in_progress: false,
          next_retry_in_seconds: null,
        },
      }).success,
    ).toBe(false);
  });
  it("rejects a malformed successful body", async () => {
    mockResponse({ answer: "incomplete" });
    await expect(
      ask("hello", new AbortController().signal),
    ).rejects.toMatchObject({ code: "VERIFICATION_FAILED" });
  });
  it("rejects non-JSON output", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(new Response("<html>error</html>")),
    );
    await expect(
      ask("hello", new AbortController().signal),
    ).rejects.toMatchObject({ code: "VERIFICATION_FAILED" });
  });
});

describe("question validation", () => {
  it("accepts the 12-turn, 12000-character history boundary and rejects one extra character", () => {
    const history = Array.from({ length: 24 }, (_, index) => ({
      role: index % 2 ? "assistant" : "user",
      content: "x".repeat(498),
    }));
    expect(
      questionSchema.safeParse({ question: "q".repeat(48), history }).success,
    ).toBe(true);
    expect(
      questionSchema.safeParse({ question: "q".repeat(49), history }).success,
    ).toBe(false);
    expect(
      questionSchema.safeParse({
        question: "q",
        history: [
          ...history,
          { role: "user", content: "q" },
          { role: "assistant", content: "a" },
        ],
      }).success,
    ).toBe(false);
    expect(
      questionSchema.safeParse({ question: "q", num_ctx: 32768 }).success,
    ).toBe(false);
  });
  it.each(["", "   ", "x".repeat(4001)])(
    "rejects empty or overlong input",
    (question) => {
      expect(questionSchema.safeParse({ question }).success).toBe(false);
    },
  );
  it("counts Unicode code points like the Python endpoint", () => {
    expect(
      questionSchema.safeParse({ question: "😀".repeat(4000) }).success,
    ).toBe(true);
  });
  it("trims input and rejects undeclared controls", () => {
    expect(questionSchema.parse({ question: "  hello  " })).toEqual({
      question: "hello",
    });
    expect(
      questionSchema.safeParse({ question: "hello", model: "untrusted" })
        .success,
    ).toBe(false);
  });
});
