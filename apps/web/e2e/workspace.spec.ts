import { expect, test } from "@playwright/test";
import { answer } from "../tests/fixtures";

test.beforeEach(async ({ page }) => {
  await page.route("**/api/aegis/health", (route) =>
    route.fulfill({
      json: { status: "ok", service: "aegis-ai", version: "0.1.0" },
    }),
  );
  await page.route("**/api/aegis/ready", (route) =>
    route.fulfill({ json: { status: "ready", error_code: null } }),
  );
});

test("suggestion, answer, navigation and responsive layout", async ({
  page,
  isMobile,
}, testInfo) => {
  await page.route("**/api/aegis/ask", (route) =>
    route.fulfill({ json: answer }),
  );
  await page.goto("/");
  await expect(
    page.getByRole("heading", { name: /Bạn muốn khám phá/ }),
  ).toBeVisible();
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBe(true);
  // All four suggestions must fit inside the conversation, above the composer.
  const conversationBounds = await page
    .locator(".conversation-body")
    .boundingBox();
  const lastSuggestionBounds = await page
    .locator(".suggestion-card")
    .last()
    .boundingBox();
  expect(
    lastSuggestionBounds!.y + lastSuggestionBounds!.height,
  ).toBeLessThanOrEqual(conversationBounds!.y + conversationBounds!.height + 1);
  await page.screenshot({
    path: testInfo.outputPath("workspace.png"),
    fullPage: true,
  });
  await page.getByRole("button", { name: /Giải thích một khái niệm/ }).click();
  await expect(page.getByRole("textbox")).toHaveValue(/RAG/);
  await page.getByRole("button", { name: "Gửi câu hỏi" }).click();
  await expect(page.getByText(answer.answer)).toBeVisible();
  await expect(page.getByText("18 token", { exact: true })).toBeVisible();
  await expect(page.getByText("Chưa xác minh", { exact: true })).toBeVisible();
  if (isMobile)
    await page.getByRole("button", { name: "Mở menu", exact: true }).click();
  await page
    .getByRole("link", { name: "Trạng thái hệ thống", exact: true })
    .click();
  await expect(
    page.getByRole("heading", { name: "Sẵn sàng cho câu hỏi tiếp theo." }),
  ).toBeVisible();
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBe(true);
  await page.screenshot({
    path: testInfo.outputPath("system.png"),
    fullPage: true,
  });
  if (isMobile)
    await page.getByRole("button", { name: "Mở menu", exact: true }).click();
  await page
    .getByRole("link", { name: "Hướng dẫn sử dụng", exact: true })
    .click();
  await expect(
    page.getByRole("heading", { name: "Mỗi câu hỏi, một khởi đầu." }),
  ).toBeVisible();
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBe(true);
  await page.screenshot({
    path: testInfo.outputPath("guide.png"),
    fullPage: true,
  });
});

test("offline backend is visible and disables generation", async ({ page }) => {
  await page.route("**/api/aegis/health", (route) =>
    route.fulfill({
      status: 503,
      json: { error: { code: "API_UNAVAILABLE" } },
    }),
  );
  await page.route("**/api/aegis/ready", (route) =>
    route.fulfill({
      status: 503,
      json: { error: { code: "API_UNAVAILABLE" } },
    }),
  );
  await page.goto("/");
  await expect(
    page.getByText(/Hãy khởi động backend để bắt đầu/),
  ).toBeVisible();
  await page.getByRole("textbox").fill("Xin chào");
  await expect(
    page.getByRole("button", { name: "Gửi câu hỏi" }),
  ).toBeDisabled();
});

for (const [code, status, message] of [
  [
    "PROVIDER_UNAVAILABLE",
    503,
    "Mô hình chưa sẵn sàng. Kiểm tra kết nối và thử lại sau.",
  ],
  ["TIMEOUT", 504, "Mô hình phản hồi quá lâu. Bạn có thể gửi lại câu hỏi."],
] as const) {
  test(`/demo shows ${code} and retries only after explicit user action`, async ({
    page,
  }) => {
    let ready = true;
    const questions: unknown[] = [];
    await page.route("**/api/aegis/ready", (route) =>
      route.fulfill({
        status: ready ? 200 : 503,
        json: {
          status: ready ? "ready" : "failed",
          error_code: ready ? null : "PROVIDER_UNAVAILABLE",
        },
      }),
    );
    await page.route("**/api/aegis/ask", (route) => {
      questions.push(route.request().postDataJSON());
      if (questions.length === 1) {
        ready = code !== "PROVIDER_UNAVAILABLE";
        return route.fulfill({ status, json: { error: { code } } });
      }
      return route.fulfill({ json: answer });
    });
    await page.goto("/demo");
    await page.getByRole("textbox").fill("Câu hỏi kiểm tra phục hồi");
    await page.getByRole("button", { name: "Gửi câu hỏi" }).click();
    await expect(page.getByText(message, { exact: true })).toBeVisible();
    await expect(page.getByRole("textbox")).toHaveValue(
      "Câu hỏi kiểm tra phục hồi",
    );
    const retry = page.getByRole("button", { name: "Thử lại câu hỏi" });
    if (code === "PROVIDER_UNAVAILABLE") {
      await expect(retry).toBeDisabled();
      expect(questions).toHaveLength(1);
      ready = true;
      await page.getByRole("button", { name: "Kiểm tra lại kết nối" }).click();
    }
    await expect(retry).toBeEnabled();
    expect(questions).toHaveLength(1);
    await retry.click();
    await expect(page.getByText(answer.answer)).toBeVisible();
    expect(questions).toEqual([
      { question: "Câu hỏi kiểm tra phục hồi" },
      { question: "Câu hỏi kiểm tra phục hồi" },
    ]);
  });
}

test("automatically recovers readiness without reload or replaying a question", async ({
  page,
}) => {
  let phase: "failed" | "warming" | "ready" = "failed";
  let generations = 0;
  await page.route("**/api/aegis/ready", (route) =>
    route.fulfill({
      status: phase === "ready" ? 200 : 503,
      json: {
        status: phase,
        error_code: phase === "failed" ? "PROVIDER_UNAVAILABLE" : null,
      },
    }),
  );
  await page.route("**/api/aegis/ask", (route) => {
    generations += 1;
    return route.fulfill({ json: answer });
  });
  await page.goto("/demo");
  await page.getByRole("textbox").fill("Câu hỏi chờ mô hình phục hồi");
  const send = page.getByRole("button", { name: "Gửi câu hỏi" });
  await expect(send).toBeDisabled();
  await expect(
    page.getByText("Mô hình chưa sẵn sàng", { exact: true }).first(),
  ).toBeVisible();
  phase = "warming";
  await expect(
    page.locator(".connection-notice").getByText(/Đang khởi động mô hình/),
  ).toBeVisible();
  await expect(send).toBeDisabled();
  phase = "ready";
  await expect(send).toBeEnabled();
  expect(generations).toBe(0);
  await expect(page.getByRole("textbox")).toHaveValue(
    "Câu hỏi chờ mô hình phục hồi",
  );
  await send.click();
  await expect(page.getByText(answer.answer)).toBeVisible();
  expect(generations).toBe(1);
});

test("composer remains readable and usable across workspace widths", async ({
  page,
  isMobile,
}) => {
  test.skip(
    isMobile,
    "The desktop project checks all responsive widths with reduced motion.",
  );
  await page.emulateMedia({ reducedMotion: "reduce" });
  for (const [width, height] of [
    [375, 950],
    [768, 950],
    [1024, 600],
    [1440, 950],
  ]) {
    await page.setViewportSize({ width, height });
    await page.goto("/");
    await expect(
      page.getByText("Ollama sẵn sàng", { exact: true }),
    ).toBeVisible();
    const field = page.getByRole("textbox", { name: "Câu hỏi của bạn" });
    await expect(page.locator('label[for="question"]')).toBeVisible();
    expect(
      await field.evaluate((element) =>
        Number.parseFloat(getComputedStyle(element).fontSize),
      ),
    ).toBeGreaterThanOrEqual(16);
    const send = page.getByRole("button", { name: "Gửi câu hỏi", exact: true });
    const bounds = await send.boundingBox();
    expect(bounds?.width).toBeGreaterThanOrEqual(44);
    expect(bounds?.height).toBeGreaterThanOrEqual(44);
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    ).toBe(true);
    const contrast = await page
      .locator(".composer-label > span")
      .evaluate((element) => {
        const luminance = (color: string) => {
          const rgb = color
            .match(/[\d.]+/g)!
            .slice(0, 3)
            .map(Number)
            .map((value) => {
              const channel = value / 255;
              return channel <= 0.04045
                ? channel / 12.92
                : ((channel + 0.055) / 1.055) ** 2.4;
            });
          return rgb[0] * 0.2126 + rgb[1] * 0.7152 + rgb[2] * 0.0722;
        };
        const foreground = luminance(getComputedStyle(element).color);
        const background = luminance(
          getComputedStyle(element.closest("form")!).backgroundColor,
        );
        return (
          (Math.max(foreground, background) + 0.05) /
          (Math.min(foreground, background) + 0.05)
        );
      });
    expect(contrast).toBeGreaterThanOrEqual(4.5);
    if (width > 760) {
      const footer = page.locator(".sidebar-footer");
      await footer.scrollIntoViewIfNeeded();
      await expect(footer).toBeVisible();
      const footerBounds = await footer.boundingBox();
      // Chromium scroll positions may differ by a fraction of a CSS pixel.
      expect(
        Math.round(footerBounds!.y + footerBounds!.height),
      ).toBeLessThanOrEqual(height);
    }
  }
});

test("shows recovery attempts and countdown on assistant and system pages", async ({
  page,
  isMobile,
}, testInfo) => {
  let phase: "failed" | "warming" | "ready" = "failed";
  await page.route("**/api/aegis/ready", (route) =>
    route.fulfill({
      status: phase === "ready" ? 200 : 503,
      json: {
        status: phase,
        error_code: phase === "failed" ? "PROVIDER_UNAVAILABLE" : null,
        recovery: {
          retry_count: phase === "ready" ? 0 : phase === "warming" ? 3 : 2,
          retry_in_progress: phase === "warming",
          next_retry_in_seconds: phase === "failed" ? 20 : null,
        },
      },
    }),
  );
  await page.goto("/demo");
  const details = page.getByRole("status", { name: "Tiến trình tự phục hồi" });
  await expect(page.locator(".connection-notice")).toContainText(
    "Đang tự phục hồi",
  );
  await expect(details).toContainText("Số lần thử lại: 2");
  await expect(details).toContainText(/Thử tiếp sau \d+ giây/);
  await expect(
    page.getByRole("button", { name: "Gửi câu hỏi" }),
  ).toBeDisabled();
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBe(true);
  await page.screenshot({
    path: testInfo.outputPath("recovery-waiting.png"),
    fullPage: true,
  });
  if (isMobile)
    await page.getByRole("button", { name: "Mở menu", exact: true }).click();
  await page
    .getByRole("link", { name: "Trạng thái hệ thống", exact: true })
    .click();
  await expect(
    page.getByRole("heading", { name: "Đang tự phục hồi", exact: true }),
  ).toBeVisible();
  await expect(details).toContainText("Số lần thử lại: 2");
  phase = "warming";
  await expect(details).toContainText("Số lần thử lại: 3");
  await expect(details).toContainText("Đang warm-up lại…");
  await expect(details).not.toContainText("Thử tiếp sau");
  await page.screenshot({
    path: testInfo.outputPath("recovery-warmup.png"),
    fullPage: true,
  });
  phase = "ready";
  await expect(details).toHaveCount(0);
  await expect(
    page.getByRole("heading", { name: "Sẵn sàng cho câu hỏi tiếp theo." }),
  ).toBeVisible();
});
