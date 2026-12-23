import { expect, test } from "@playwright/test";
import { answerSchema } from "../lib/contracts";

test("sends twelve seeded turns beyond the old character budget to real Ollama", async ({
  page,
  request,
}, testInfo) => {
  await expect
    .poll(
      async () => {
        const ready = await request.get("/api/aegis/ready");
        return (
          ready.status() === 200 && (await ready.json()).status === "ready"
        );
      },
      { timeout: 60_000, intervals: [3000] },
    )
    .toBe(true);
  // Prior turns are explicitly unverified test fixtures, not fabricated model completions.
  const exchanges = Array.from({ length: 12 }, (_, index) => ({
    id: `fixture-${index}`,
    question:
      index === 0
        ? "Mã dự án giả lập là SenXanh8192. Hãy nhớ mã này."
        : `Ghi chú thử nghiệm ${index}: ${"Nội dung đệm để kiểm tra lịch sử dài. ".repeat(9)}`,
    answer: {
      answer: `Dữ liệu ngữ cảnh giả lập ${index}. ${"Thông tin đệm dùng cho kiểm thử hội thoại. ".repeat(9)}`,
      provider: "test-fixture",
      model: "unverified-history",
      verification_status: "unverified",
      notice: "Ngữ cảnh giả lập, không phải kết quả inference.",
      usage: {
        llm_calls: null,
        tool_calls: null,
        input_tokens: null,
        output_tokens: null,
        total_tokens: null,
        cost_usd: null,
      },
    },
  }));
  const document = {
    version: 1,
    activeId: "long-history",
    conversations: [
      {
        id: "long-history",
        title: "Kiểm tra context 8192",
        createdAt: 1,
        updatedAt: 2,
        draft: "",
        exchanges,
      },
    ],
  };
  await page.goto("/");
  await expect(
    page.getByRole("textbox", { name: "Câu hỏi của bạn" }),
  ).toBeVisible();
  if (testInfo.project.name === "live-mobile")
    await page.getByRole("button", { name: "Mở menu", exact: true }).click();
  await page.getByLabel("Chọn file lịch sử JSON").setInputFiles({
    name: "context-fixture.json",
    mimeType: "application/json",
    buffer: Buffer.from(JSON.stringify(document)),
  });
  await page
    .getByRole("button", { name: "Nhập hội thoại", exact: true })
    .click();
  await page
    .getByRole("link", { name: "Mở hội thoại: Kiểm tra context 8192" })
    .click();
  const question =
    "Mã dự án giả lập được nhắc ở đầu cuộc hội thoại là gì? Chỉ trả lời mã.";
  await page.getByRole("textbox", { name: "Câu hỏi của bạn" }).fill(question);
  const completed = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === "/api/aegis/ask" &&
      response.request().method() === "POST",
    { timeout: 110_000 },
  );
  await page.getByRole("button", { name: "Gửi câu hỏi", exact: true }).click();
  const response = await completed;
  const payload = response.request().postDataJSON();
  expect(payload.history).toHaveLength(24);
  const characters =
    Array.from(question).length +
    payload.history.reduce(
      (size: number, message: { content: string }) =>
        size + Array.from(message.content).length,
      0,
    );
  expect(characters).toBeGreaterThan(6000);
  expect(characters).toBeLessThanOrEqual(12000);
  expect(response.status()).toBe(200);
  const answer = answerSchema.parse(await response.json());
  expect(answer.provider).toBe("ollama");
  expect(answer.answer).toContain("SenXanh8192");
  const runtime = await request.get("http://127.0.0.1:11434/api/ps");
  const models = (await runtime.json()).models;
  expect(
    models.some(
      (model: { name: string; context_length: number }) =>
        model.name === answer.model && model.context_length === 8192,
    ),
  ).toBe(true);
  await expect(page.locator(".answer-text").last()).toHaveText(answer.answer);
  expect(answer.context_usage?.window_tokens).toBe(8192);
  expect(answer.context_usage?.input_tokens).toBeGreaterThan(0);
  expect(answer.context_usage?.output_tokens).toBeGreaterThan(0);
  await expect(
    page.getByRole("meter", { name: "Lượt thành công gần nhất context" }),
  ).toHaveAttribute(
    "aria-valuenow",
    String(
      Math.min(
        8192,
        answer.context_usage!.input_tokens! +
          answer.context_usage!.output_tokens!,
      ),
    ),
  );
  await testInfo.attach("8192-context-response", {
    body: JSON.stringify(
      {
        history_messages: payload.history.length,
        context_characters: characters,
        answer,
      },
      null,
      2,
    ),
    contentType: "application/json",
  });
});
