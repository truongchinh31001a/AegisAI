import { expect, test } from "@playwright/test";
import { readFile } from "node:fs/promises";
import { answerSchema, readinessSchema } from "../lib/contracts";

test("remembers conversation context after reload through the real proxy and Ollama", async ({
  page,
  request,
}, testInfo) => {
  await expect
    .poll(
      async () => {
        const response = await request.get("/api/aegis/ready");
        const parsed = readinessSchema.safeParse(await response.json());
        return (
          response.status() === 200 &&
          parsed.success &&
          parsed.data.status === "ready"
        );
      },
      { timeout: 60_000, intervals: [3000] },
    )
    .toBe(true);

  // No route interception, mock response, fallback, or automatic generation retry.
  await page.goto("/demo");
  // The composer appears after the conversation provider has hydrated. Native
  // selects can otherwise accept interaction while their SSR handlers are absent.
  await expect(
    page.getByRole("textbox", { name: "Câu hỏi của bạn" }),
  ).toBeVisible();
  const appearance = testInfo.project.name === "live-mobile" ? "dark" : "light";
  await page
    .getByRole("combobox", { name: "Chế độ giao diện" })
    .selectOption(appearance);
  await expect(page.locator("html")).toHaveAttribute("data-theme", appearance);
  let generations = 0;
  page.on("request", (request) => {
    if (
      new URL(request.url()).pathname === "/api/aegis/ask" &&
      request.method() === "POST"
    )
      generations++;
  });
  const question =
    "Tên dự án giả lập của tôi là HoaSen742. Hãy ghi nhớ tên này trong cuộc trò chuyện và chỉ trả lời: Đã nhớ.";
  await page.getByRole("textbox", { name: "Câu hỏi của bạn" }).fill(question);
  const send = page.getByRole("button", { name: "Gửi câu hỏi", exact: true });
  await expect(send).toBeEnabled({ timeout: 15_000 });
  const completion = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === "/api/aegis/ask" &&
      response.request().method() === "POST",
    { timeout: 110_000 },
  );
  await send.click();
  const response = await completion;
  expect(response.status()).toBe(200);
  expect(response.request().postDataJSON()).toEqual({ question });
  const answer = answerSchema.parse(await response.json());
  expect(answer.provider).toBe("ollama");
  expect(answer.answer.trim().length).toBeGreaterThan(0);
  expect(answer.context_usage).toEqual({
    window_tokens: 8192,
    max_output_tokens: 512,
    input_tokens: answer.usage.input_tokens,
    output_tokens: answer.usage.output_tokens,
  });
  expect(answer.context_usage!.input_tokens).toBeGreaterThan(0);
  expect(answer.context_usage!.output_tokens).toBeGreaterThan(0);
  await expect(page.locator(".answer-text")).toHaveText(answer.answer);
  const contextMeter = page.getByRole("meter", {
    name: "Lượt thành công gần nhất context",
  });
  await expect(contextMeter).toHaveAttribute(
    "aria-valuenow",
    String(
      Math.min(
        8192,
        answer.context_usage!.input_tokens! +
          answer.context_usage!.output_tokens!,
      ),
    ),
  );
  await expect(page.getByText("Chưa xác minh", { exact: true })).toBeVisible();
  await expect(page.locator(".answer-metadata")).toContainText(answer.model);
  const markdownDownload = page.waitForEvent("download");
  await page.getByRole("button", { name: "Xuất hội thoại Markdown" }).click();
  const markdownPath = testInfo.outputPath("real-conversation.md");
  await (await markdownDownload).saveAs(markdownPath);
  const markdown = await readFile(markdownPath, "utf8");
  expect(markdown).toContain(answer.answer.replace(/\r\n?/g, "\n"));
  expect(generations).toBe(1);
  const mobile = testInfo.project.name === "live-mobile";
  if (mobile)
    await page.getByRole("button", { name: "Mở menu", exact: true }).click();
  const row = page.locator(".history-list li");
  await row.hover();
  await row.getByRole("button", { name: /Đổi tên hội thoại:/ }).click();
  await page
    .getByRole("textbox", { name: "Tên hội thoại" })
    .fill("Ghi chú dự án cục bộ");
  await page.getByRole("button", { name: "Lưu tên hội thoại" }).click();
  const pin = page.getByRole("button", {
    name: "Ghim hội thoại: Ghi chú dự án cục bộ",
  });
  await pin.click();
  await expect(pin).toHaveAttribute("aria-pressed", "true");
  const search = page.getByRole("searchbox", { name: "Tìm kiếm hội thoại" });
  await search.fill("ghi chu du an");
  await expect(
    page.getByRole("link", { name: "Mở hội thoại: Ghi chú dự án cục bộ" }),
  ).toBeVisible();
  expect(generations).toBe(1);
  await page.reload();
  await expect(page.locator(".conversation-title")).toHaveText(
    "Ghi chú dự án cục bộ",
  );
  await expect(page.locator(".answer-text")).toHaveText(answer.answer);
  await expect(contextMeter).toHaveAttribute(
    "aria-valuenow",
    String(
      Math.min(
        8192,
        answer.context_usage!.input_tokens! +
          answer.context_usage!.output_tokens!,
      ),
    ),
  );
  expect(generations).toBe(1);
  if (mobile)
    await page.getByRole("button", { name: "Mở menu", exact: true }).click();
  await expect(pin).toHaveAttribute("aria-pressed", "true");
  await page.locator(".history-list li").hover();
  await pin.click();
  await expect(pin).toHaveAttribute("aria-pressed", "false");
  if (mobile)
    await page.getByRole("button", { name: "Đóng menu", exact: true }).click();
  if (mobile)
    await page.getByRole("button", { name: "Mở menu", exact: true }).click();
  const downloading = page.waitForEvent("download");
  await page.getByRole("button", { name: "Xuất lịch sử JSON" }).click();
  const backupPath = testInfo.outputPath("real-history.json");
  await (await downloading).saveAs(backupPath);
  await page.getByLabel("Chọn file lịch sử JSON").setInputFiles(backupPath);
  await page
    .getByRole("button", { name: "Nhập hội thoại", exact: true })
    .click();
  await expect(page.locator(".history-backup-message")).toContainText(
    "Đã thêm 0 hội thoại, bỏ qua 1",
  );
  expect(generations).toBe(1);
  if (mobile)
    await page.getByRole("button", { name: "Đóng menu", exact: true }).click();
  const followUp =
    "Tên dự án giả lập tôi vừa nhắc là gì? Chỉ trả lời tên dự án.";
  await page.getByRole("textbox", { name: "Câu hỏi của bạn" }).fill(followUp);
  const nextCompletion = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === "/api/aegis/ask" &&
      response.request().method() === "POST",
    { timeout: 110_000 },
  );
  await page.getByRole("button", { name: "Gửi câu hỏi", exact: true }).click();
  const nextResponse = await nextCompletion;
  expect(nextResponse.status()).toBe(200);
  expect(nextResponse.request().postDataJSON()).toEqual({
    question: followUp,
    history: [
      { role: "user", content: question },
      { role: "assistant", content: answer.answer },
    ],
  });
  const nextAnswer = answerSchema.parse(await nextResponse.json());
  expect(nextAnswer.provider).toBe("ollama");
  expect(nextAnswer.answer).toMatch(/HoaSen742/i);
  await expect(page.locator(".answer-text").last()).toHaveText(
    nextAnswer.answer,
  );
  expect(generations).toBe(2);
  await testInfo.attach("real-ollama-response", {
    body: JSON.stringify(
      {
        first: { question, ...answer },
        followUp: { question: followUp, ...nextAnswer },
      },
      null,
      2,
    ),
    contentType: "application/json",
  });
  await page.screenshot({
    path: testInfo.outputPath("ollama-answer.png"),
    fullPage: true,
  });
});
