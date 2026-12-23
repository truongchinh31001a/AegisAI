import { readFile } from "node:fs/promises";
import {
  expect,
  test,
  type Page,
  type Route,
  type TestInfo,
} from "@playwright/test";
import { CHAT_STORAGE_KEY } from "../lib/conversations";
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

async function download(page: Page, testInfo: TestInfo, filename: string) {
  const downloading = page.waitForEvent("download");
  await page.getByRole("button", { name: "Xuất hội thoại Markdown" }).click();
  const file = await downloading;
  expect(file.suggestedFilename()).toMatch(/^aegis-.*\.md$/);
  const path = testInfo.outputPath(filename);
  await file.saveAs(path);
  return readFile(path, "utf8");
}

test("exports only the selected chat and can snapshot a pending request without interrupting Ollama", async ({
  page,
  isMobile,
}, testInfo) => {
  const seed = {
    version: 1,
    activeId: "one",
    conversations: [
      {
        id: "one",
        title: "Ghi chú Markdown",
        createdAt: 1,
        updatedAt: 2,
        pinned: true,
        draft: "BAN_NHAP_CHUA_GUI",
        exchanges: [
          {
            id: "first",
            question: "Câu hỏi tiếng Việt đầu tiên",
            answer: { ...answer, answer: "Câu trả lời ban đầu" },
          },
        ],
      },
      {
        id: "two",
        title: "Hội thoại khác",
        createdAt: 1,
        updatedAt: 3,
        draft: "",
        exchanges: [{ id: "other", question: "KHONG_XUAT_CHAT_KHAC", answer }],
      },
    ],
  };
  await page.addInitScript(
    ({ key, data }) => {
      if (!localStorage.getItem(key))
        localStorage.setItem(key, JSON.stringify(data));
    },
    { key: CHAT_STORAGE_KEY, data: seed },
  );
  const requests: unknown[] = [];
  let held: Route | undefined;
  await page.route("**/api/aegis/ask", (route) => {
    requests.push(route.request().postDataJSON());
    if (requests.length === 1) {
      held = route;
      return;
    }
    return route.fulfill({
      json: { ...answer, answer: "Tiếp nối đúng ngữ cảnh." },
    });
  });
  await page.goto("/");
  await expect(
    page.getByRole("textbox", { name: "Câu hỏi của bạn" }),
  ).toHaveValue("BAN_NHAP_CHUA_GUI");
  await page
    .getByRole("combobox", { name: "Chế độ giao diện" })
    .selectOption(isMobile ? "dark" : "light");
  const initial = await download(page, testInfo, "initial.md");
  expect(initial).toContain("# Ghi chú Markdown");
  expect(initial).toContain("Câu trả lời ban đầu");
  expect(initial).not.toContain("BAN_NHAP_CHUA_GUI");
  expect(initial).not.toContain("KHONG_XUAT_CHAT_KHAC");
  expect(requests).toHaveLength(0);
  await page
    .getByRole("textbox", { name: "Câu hỏi của bạn" })
    .fill("Câu hỏi đang chạy");
  await page.getByRole("button", { name: "Gửi câu hỏi", exact: true }).click();
  await expect.poll(() => Boolean(held)).toBe(true);
  const pending = await download(page, testInfo, "pending.md");
  expect(pending).toContain("## Lượt 2");
  expect(pending).toContain("Chưa có câu trả lời tại thời điểm xuất");
  await expect(
    page.getByRole("button", { name: "Dừng chờ câu trả lời" }),
  ).toBeVisible();
  expect(requests).toHaveLength(1);
  await held!.fulfill({
    json: { ...answer, answer: "Câu trả lời đã hoàn tất" },
  });
  await expect(page.locator(".answer-text").last()).toHaveText(
    "Câu trả lời đã hoàn tất",
  );
  const completed = await download(page, testInfo, "completed.md");
  expect(completed).toContain("Câu trả lời đã hoàn tất");
  expect(completed).not.toContain("Chưa có câu trả lời tại thời điểm xuất");
  await page.screenshot({
    path: testInfo.outputPath("markdown-export.png"),
    fullPage: true,
    animations: "disabled",
  });
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBe(true);
  await page.getByRole("textbox", { name: "Câu hỏi của bạn" }).fill("Hỏi tiếp");
  await page.getByRole("button", { name: "Gửi câu hỏi", exact: true }).click();
  await expect(page.locator(".answer-text").last()).toHaveText(
    "Tiếp nối đúng ngữ cảnh.",
  );
  expect(requests[1]).toEqual({
    question: "Hỏi tiếp",
    history: [
      { role: "user", content: "Câu hỏi tiếng Việt đầu tiên" },
      { role: "assistant", content: "Câu trả lời ban đầu" },
      { role: "user", content: "Câu hỏi đang chạy" },
      { role: "assistant", content: "Câu trả lời đã hoàn tất" },
    ],
  });
  if (isMobile)
    await page.getByRole("button", { name: "Mở menu", exact: true }).click();
  await page
    .getByRole("link", { name: "Mở hội thoại: Hội thoại khác" })
    .click();
  const other = await download(page, testInfo, "other.md");
  expect(other).toContain("KHONG_XUAT_CHAT_KHAC");
  expect(other).not.toContain("Câu hỏi đang chạy");
  expect(requests).toHaveLength(2);
  await page.reload();
  await expect(page.locator(".conversation-title")).toHaveText(
    "Hội thoại khác",
  );
  await expect(page.locator(".answer-text")).toHaveText(answer.answer);
});
