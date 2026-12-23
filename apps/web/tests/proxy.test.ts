// @vitest-environment node
import { beforeEach, describe, expect, it, vi } from "vitest";
import { forward } from "@/lib/proxy";

function request(question: unknown = "hello", origin?: string) {
  return new Request("http://127.0.0.1:3000/api/aegis/ask", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...(origin ? { origin } : {}),
    },
    body: JSON.stringify({ question }),
  });
}

describe("server proxy", () => {
  beforeEach(() => {
    vi.stubEnv("AEGIS_API_URL", "http://127.0.0.1:8000");
  });
  it("forwards only validated input without browser credentials", async () => {
    const fetch = vi.fn().mockResolvedValue(Response.json({ answer: "ok" }));
    vi.stubGlobal("fetch", fetch);
    const input = request("  hello  ", "http://127.0.0.1:3000");
    input.headers.set("cookie", "private=session");
    input.headers.set("authorization", "Bearer private");
    expect((await forward(input, "ask")).status).toBe(200);
    const [url, init] = fetch.mock.calls[0];
    expect(String(url)).toBe("http://127.0.0.1:8000/ask");
    expect(init.body).toBe('{"question":"hello"}');
    expect(init.headers).not.toHaveProperty("cookie");
    expect(init.headers).not.toHaveProperty("authorization");
    expect(init.redirect).toBe("error");
  });
  it("forwards conversation pairs unchanged to the fixed backend", async () => {
    const fetch = vi.fn().mockResolvedValue(Response.json({ answer: "ok" }));
    vi.stubGlobal("fetch", fetch);
    const payload = {
      question: "Tên tôi là gì?",
      history: [
        { role: "user", content: "Tên tôi là Lan" },
        { role: "assistant", content: "Chào Lan" },
      ],
    };
    const input = new Request("http://localhost/api/aegis/ask", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    expect((await forward(input, "ask")).status).toBe(200);
    expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual(payload);
  });
  it.each(
    [
      null,
      [{ role: "user", content: "q" }],
      [
        { role: "system", content: "q" },
        { role: "assistant", content: "a" },
      ],
      [
        { role: "assistant", content: "q" },
        { role: "user", content: "a" },
      ],
      [
        { role: "user", content: " " },
        { role: "assistant", content: "a" },
      ],
      [
        { role: "user", content: 42 },
        { role: "assistant", content: "a" },
      ],
      [
        { role: "user", content: "q", model: "other" },
        { role: "assistant", content: "a" },
      ],
      [
        { role: "user", content: "q".repeat(6000) },
        { role: "assistant", content: "a".repeat(6000) },
      ],
      Array.from({ length: 26 }, (_, index) => ({
        role: index % 2 ? "assistant" : "user",
        content: "q",
      })),
    ].map((history) => ({ history })),
  )(
    "rejects malformed, privileged or oversized history before dispatch: %j",
    async ({ history }) => {
      const fetch = vi.fn();
      vi.stubGlobal("fetch", fetch);
      const input = new Request("http://localhost/api/aegis/ask", {
        method: "POST",
        body: JSON.stringify({ question: "next", history }),
      });
      expect((await forward(input, "ask")).status).toBe(422);
      expect(fetch).not.toHaveBeenCalled();
    },
  );
  it.each(["", " ", "x".repeat(4001), 42, null])(
    "rejects invalid questions before dispatch",
    async (question) => {
      const fetch = vi.fn();
      vi.stubGlobal("fetch", fetch);
      expect((await forward(request(question), "ask")).status).toBe(422);
      expect(fetch).not.toHaveBeenCalled();
    },
  );
  it("rejects invalid JSON", async () => {
    expect(
      (
        await forward(
          new Request("http://localhost/api/aegis/ask", {
            method: "POST",
            body: "{",
          }),
          "ask",
        )
      ).status,
    ).toBe(422);
  });
  it("rejects cross-origin browser submission", async () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    expect(
      (await forward(request("hello", "https://untrusted.example"), "ask"))
        .status,
    ).toBe(403);
    expect(fetch).not.toHaveBeenCalled();
  });
  it("accepts the browser Host when Next reconstructs a localhost URL", async () => {
    const fetch = vi.fn().mockResolvedValue(Response.json({ answer: "ok" }));
    vi.stubGlobal("fetch", fetch);
    const input = new Request("http://localhost:3000/api/aegis/ask", {
      method: "POST",
      headers: {
        host: "127.0.0.1:3000",
        origin: "http://127.0.0.1:3000",
      },
      body: JSON.stringify({ question: "hello" }),
    });
    expect((await forward(input, "ask")).status).toBe(200);
    expect(String(fetch.mock.calls[0][0])).toBe("http://127.0.0.1:8000/ask");
  });
  it.each(["http://localhost:3000", "https://untrusted.example"])(
    "does not accept %s in place of the actual browser Host",
    async (origin) => {
      const fetch = vi.fn();
      vi.stubGlobal("fetch", fetch);
      const input = new Request("http://localhost:3000/api/aegis/ask", {
        method: "POST",
        headers: {
          host: "127.0.0.1:3000",
          origin,
          "x-forwarded-host": new URL(origin).host,
          "x-forwarded-proto": new URL(origin).protocol.slice(0, -1),
        },
        body: JSON.stringify({ question: "hello" }),
      });
      expect((await forward(input, "ask")).status).toBe(403);
      expect(fetch).not.toHaveBeenCalled();
    },
  );
  it.each([403, 429, 503, 504])(
    "preserves backend status %s and no-store",
    async (status) => {
      vi.stubGlobal(
        "fetch",
        vi
          .fn()
          .mockResolvedValue(
            Response.json(
              { error: { code: "FORBIDDEN" } },
              { status, headers: { "Set-Cookie": "private=value" } },
            ),
          ),
      );
      const response = await forward(request(), "ask");
      expect(response.status).toBe(status);
      expect(response.headers.get("cache-control")).toBe("no-store");
      expect(response.headers.has("set-cookie")).toBe(false);
    },
  );
  it.each([
    "file:///private",
    "http://user:password@localhost",
    "http://localhost/ask",
    "http://localhost/?secret=1",
  ])("rejects invalid backend configuration", async (origin) => {
    vi.stubEnv("AEGIS_API_URL", origin);
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    expect((await forward(request(), "ask")).status).toBe(503);
    expect(fetch).not.toHaveBeenCalled();
  });
  it("does not expose transport details", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockRejectedValue(new Error("secret connection error")),
    );
    const response = await forward(request(), "ask");
    expect(response.status).toBe(503);
    expect(await response.text()).not.toContain("secret");
  });
  it("handles backend timeout", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockRejectedValue(new DOMException("deadline", "TimeoutError")),
    );
    expect((await forward(request(), "ask")).status).toBe(504);
  });
  it("does not forward HTML from a failed upstream", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response("<script>private</script>", {
          headers: { "content-type": "text/html" },
        }),
      ),
    );
    const response = await forward(request(), "ask");
    expect(response.status).toBe(502);
    expect(await response.text()).not.toContain("script");
  });
  it("forwards readiness 503 without treating it as connection failure", async () => {
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValue(
          Response.json(
            { status: "warming", error_code: null },
            { status: 503 },
          ),
        ),
    );
    const response = await forward(
      new Request("http://localhost/api/aegis/ready"),
      "ready",
    );
    expect(response.status).toBe(503);
    expect(await response.json()).toEqual({
      status: "warming",
      error_code: null,
    });
  });
});
