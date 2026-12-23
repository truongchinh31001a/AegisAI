import { expect, test, type Route } from "@playwright/test";
import { CHAT_STORAGE_KEY } from "../lib/conversations";
import { answer } from "../tests/fixtures";

const policy = { window_tokens: 8192, max_output_tokens: 512 };
test.beforeEach(async ({ page }) => {
  await page.route("**/api/aegis/health", (route) =>
    route.fulfill({
      json: { status: "ok", service: "aegis-ai", version: "0.1.0" },
    }),
  );
  await page.route("**/api/aegis/ready", (route) =>
    route.fulfill({
      json: { status: "ready", error_code: null, context_policy: policy },
    }),
  );
});

test("shows measured 80/95 percent warnings, previews pending usage and preserves generation and reload", async ({
  page,
  isMobile,
}, testInfo) => {
  const oldAnswer = {
    ...answer,
    usage: { ...answer.usage, total_tokens: 20000 },
    context_usage: { ...policy, input_tokens: 6500, output_tokens: 1000 },
  };
  const data = {
    version: 1,
    activeId: "context",
    conversations: [
      {
        id: "context",
        title: "Chỉ báo context",
        createdAt: 1,
        updatedAt: 2,
        draft: "",
        exchanges: [{ id: "old", question: "Câu trước", answer: oldAnswer }],
      },
    ],
  };
  await page.addInitScript(
    ({ key, seed }) => {
      if (!localStorage.getItem(key))
        localStorage.setItem(key, JSON.stringify(seed));
    },
    { key: CHAT_STORAGE_KEY, seed: data },
  );
  const requests: unknown[] = [];
  let held: Route | undefined;
  await page.route("**/api/aegis/ask", (route) => {
    requests.push(route.request().postDataJSON());
    held = route;
  });
  await page.goto("/");
  const composer = page.getByRole("textbox", { name: "Câu hỏi của bạn" });
  await expect(composer).toBeVisible();
  await page
    .getByRole("combobox", { name: "Chế độ giao diện" })
    .selectOption(isMobile ? "dark" : "light");
  const section = page.getByRole("region", { name: "Mức sử dụng context" });
  await expect(section.getByRole("meter")).toHaveAttribute(
    "aria-valuenow",
    "7500",
  );
  await expect(section.locator(".context-usage-warning")).toContainText(
    "từ 80%",
  );
  await section.getByText("Chi tiết context", { exact: true }).click();
  await expect(section.locator(".context-last-measurement")).toContainText(
    "6.500 token vào",
  );
  await section.getByText("Chi tiết context", { exact: true }).click();
  await composer.fill("Câu tiếp theo");
  await expect(section.getByRole("meter")).toHaveAttribute(
    "aria-label",
    "Ước tính lượt tiếp theo context",
  );
  await page.getByRole("button", { name: "Gửi câu hỏi", exact: true }).click();
  await expect.poll(() => Boolean(held)).toBe(true);
  await expect(section.getByRole("meter")).toHaveAttribute(
    "aria-label",
    "Ước tính lượt đang chờ context",
  );
  const sentEstimate = await section
    .getByRole("meter")
    .getAttribute("aria-valuenow");
  await composer.fill("Nháp mới dài hơn trong lúc chờ".repeat(30));
  await expect(section.getByRole("meter")).toHaveAttribute(
    "aria-valuenow",
    sentEstimate!,
  );
  await expect(
    page.getByRole("button", { name: "Dừng chờ câu trả lời" }),
  ).toBeVisible();
  expect(requests).toHaveLength(1);
  await held!.fulfill({
    json: {
      ...answer,
      answer: "Ollama vẫn trả lời.",
      context_usage: { ...policy, input_tokens: 7800, output_tokens: 100 },
    },
  });
  await expect(page.locator(".answer-text").last()).toHaveText(
    "Ollama vẫn trả lời.",
  );
  await expect(section.locator(".context-usage-warning")).toContainText("95%");
  await composer.clear();
  await expect(section.getByRole("meter")).toHaveAttribute(
    "aria-valuenow",
    "7900",
  );
  await expect(section.getByRole("meter")).toHaveAttribute(
    "aria-label",
    "Lượt thành công gần nhất context",
  );
  await page.screenshot({
    path: testInfo.outputPath("context-critical.png"),
    fullPage: true,
    animations: "disabled",
  });
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBe(true);
  await page.reload();
  await expect(section.getByRole("meter")).toHaveAttribute(
    "aria-valuenow",
    "7900",
  );
  expect(requests).toEqual([
    {
      question: "Câu tiếp theo",
      history: [
        { role: "user", content: "Câu trước" },
        { role: "assistant", content: oldAnswer.answer },
      ],
    },
  ]);
});

test("labels unknown measurements honestly and does not block sending on an estimated warning", async ({
  page,
}) => {
  const legacy = {
    version: 1,
    activeId: "legacy",
    conversations: [
      {
        id: "legacy",
        createdAt: 1,
        updatedAt: 2,
        draft: "",
        exchanges: [
          {
            id: "old",
            question: "q",
            answer: { ...answer, answer: "漢".repeat(4000) },
          },
        ],
      },
    ],
  };
  await page.addInitScript(
    ({ key, seed }) => localStorage.setItem(key, JSON.stringify(seed)),
    { key: CHAT_STORAGE_KEY, seed: legacy },
  );
  await page.goto("/");
  const section = page.getByRole("region", { name: "Mức sử dụng context" });
  await expect(section.getByRole("meter")).toHaveCount(0);
  await expect(section).toContainText("Chưa có số đo");
  await page
    .getByRole("textbox", { name: "Câu hỏi của bạn" })
    .fill("漢".repeat(4000));
  await expect(section.getByRole("meter")).toHaveAttribute(
    "aria-label",
    "Ước tính lượt tiếp theo context",
  );
  await expect(section.locator(".context-usage-warning")).toContainText("95%");
  await expect(
    page.getByRole("button", { name: "Gửi câu hỏi", exact: true }),
  ).toBeEnabled();
});
