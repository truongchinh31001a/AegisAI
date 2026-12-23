import { readFile } from "node:fs/promises";
import { devices, expect, test, type Page, type Route } from "@playwright/test";
import { CHAT_STORAGE_KEY } from "../lib/conversations";
import { MAX_BACKUP_BYTES } from "../lib/conversation-backup";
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
async function menu(page: Page, mobile: boolean) {
  if (mobile)
    await page.getByRole("button", { name: "Mở menu", exact: true }).click();
}
const backupFile = (data: unknown) => ({
  name: "aegis-backup.json",
  mimeType: "application/json",
  buffer: Buffer.from(JSON.stringify(data)),
});
const seed = {
  version: 1,
  activeId: "first",
  conversations: [
    {
      id: "first",
      title: "Ghi chú tiếng Việt 😀",
      pinned: true,
      createdAt: 1,
      updatedAt: 2,
      draft: "Nháp gốc",
      exchanges: [{ id: "one", question: "Xin chào", answer }],
    },
    {
      id: "second",
      title: "Hội thoại khác",
      createdAt: 2,
      updatedAt: 3,
      draft: "",
      exchanges: [
        {
          id: "two",
          question: "Một lỗi đã lưu",
          error: "Đã dừng chờ",
          cancelled: true,
        },
      ],
    },
  ],
};

test("downloads a complete backup and restores metadata, drafts and answers after clearing history", async ({
  page,
  isMobile,
}, testInfo) => {
  await page.addInitScript(
    ({ key, data }) => localStorage.setItem(key, JSON.stringify(data)),
    { key: CHAT_STORAGE_KEY, data: seed },
  );
  let generations = 0;
  await page.route("**/api/aegis/ask", (route) => {
    generations++;
    return route.abort();
  });
  await page.goto("/");
  await expect(
    page.getByRole("textbox", { name: "Câu hỏi của bạn" }),
  ).toHaveValue("Nháp gốc");
  await page
    .getByRole("combobox", { name: "Chế độ giao diện" })
    .selectOption(isMobile ? "dark" : "light");
  await page
    .getByRole("textbox", { name: "Câu hỏi của bạn" })
    .fill("Bản nháp mới nhất 😀");
  await menu(page, isMobile);
  const downloading = page.waitForEvent("download");
  await page.getByRole("button", { name: "Xuất lịch sử JSON" }).click();
  const downloaded = await downloading;
  expect(downloaded.suggestedFilename()).toMatch(/^aegis-history-.*\.json$/);
  const path = testInfo.outputPath("backup.json");
  await downloaded.saveAs(path);
  const data = JSON.parse(await readFile(path, "utf8"));
  expect(data.conversations).toHaveLength(2);
  expect(data.conversations[0]).toMatchObject({
    title: "Ghi chú tiếng Việt 😀",
    pinned: true,
    draft: "Bản nháp mới nhất 😀",
  });
  expect(data.conversations[0].exchanges[0].answer).toEqual(answer);
  // Start a fresh browser context on the same application to exercise a real restore.
  const clean = await page
    .context()
    .browser()!
    .newContext({
      ...(isMobile
        ? devices["iPhone 13"]
        : { viewport: { width: 1440, height: 1000 } }),
      baseURL: "http://127.0.0.1:3000",
    });
  const restored = await clean.newPage();
  await restored.route("**/api/aegis/health", (route) =>
    route.fulfill({
      json: { status: "ok", service: "aegis-ai", version: "0.1.0" },
    }),
  );
  await restored.route("**/api/aegis/ready", (route) =>
    route.fulfill({ json: { status: "ready", error_code: null } }),
  );
  await restored.route("**/api/aegis/ask", (route) => {
    generations++;
    return route.abort();
  });
  try {
    await restored.goto("/");
    await expect(
      restored.getByRole("textbox", { name: "Câu hỏi của bạn" }),
    ).toBeVisible();
    await restored
      .getByRole("combobox", { name: "Chế độ giao diện" })
      .selectOption(isMobile ? "dark" : "light");
    await menu(restored, isMobile);
    const upload = restored.getByLabel("Chọn file lịch sử JSON");
    await upload.setInputFiles(path);
    await expect(restored.getByText("2 hội thoại trong file.")).toBeVisible();
    await expect(
      restored.getByRole("link", { name: /Mở hội thoại:/ }),
    ).toHaveCount(0);
    await restored.getByRole("button", { name: "Hủy nhập" }).click();
    await upload.setInputFiles(path);
    await restored
      .getByRole("button", { name: "Nhập hội thoại", exact: true })
      .click();
    await expect(restored.locator(".history-backup-message")).toContainText(
      "Đã thêm 2 hội thoại",
    );
    await expect(
      restored.getByRole("button", {
        name: "Ghim hội thoại: Ghi chú tiếng Việt 😀",
      }),
    ).toHaveAttribute("aria-pressed", "true");
    await restored.screenshot({
      path: testInfo.outputPath("restored-history.png"),
      fullPage: true,
      animations: "disabled",
    });
    await restored.reload();
    await expect(restored.locator(".conversation-title")).toHaveText(
      "Ghi chú tiếng Việt 😀",
    );
    await expect(
      restored.getByRole("textbox", { name: "Câu hỏi của bạn" }),
    ).toHaveValue("Bản nháp mới nhất 😀");
    await expect(restored.locator(".answer-text")).toHaveText(answer.answer);
    expect(generations).toBe(0);
  } finally {
    await clean.close();
  }
});

test("imports conflicts as copies while Ollama is running and keeps follow-up context isolated", async ({
  page,
  isMobile,
}, testInfo) => {
  const requests: unknown[] = [];
  let held: Route | undefined;
  await page.route("**/api/aegis/ask", (route) => {
    requests.push(route.request().postDataJSON());
    if (requests.length === 1) {
      held = route;
      return;
    }
    return route.fulfill({
      json: { ...answer, answer: "Tiếp nối đúng hội thoại." },
    });
  });
  await page.goto("/");
  await page
    .getByRole("textbox", { name: "Câu hỏi của bạn" })
    .fill("Cuộc hỏi đáp đang chạy");
  await page.getByRole("button", { name: "Gửi câu hỏi", exact: true }).click();
  await expect.poll(() => Boolean(held)).toBe(true);
  const activeId = await page.evaluate(
    (key) => JSON.parse(localStorage.getItem(key)!).activeId,
    CHAT_STORAGE_KEY,
  );
  await page
    .getByRole("textbox", { name: "Câu hỏi của bạn" })
    .fill("Nháp đang viết");
  const incoming = {
    version: 1,
    activeId,
    conversations: [
      { ...seed.conversations[0], id: activeId, title: "Bản nhập trùng ID" },
      {
        id: "interrupted",
        title: "Lượt cũ chưa xong",
        createdAt: 1,
        updatedAt: 2,
        draft: "",
        exchanges: [{ id: "pending", question: "Không tự gửi lại câu này" }],
      },
    ],
  };
  await menu(page, isMobile);
  const upload = page.getByLabel("Chọn file lịch sử JSON");
  await upload.setInputFiles(backupFile(incoming));
  await expect(page.getByText("2 hội thoại trong file.")).toBeVisible();
  await page.screenshot({
    path: testInfo.outputPath("import-preview.png"),
    fullPage: true,
    animations: "disabled",
  });
  await page
    .getByRole("button", { name: "Nhập hội thoại", exact: true })
    .click();
  await expect(page.locator(".history-backup-message")).toContainText(
    "Đã thêm 2 hội thoại",
  );
  await expect(page.locator(".history-backup-message")).toContainText(
    "1 bản được tách",
  );
  expect(
    await page.evaluate(
      (key) => JSON.parse(localStorage.getItem(key)!).activeId,
      CHAT_STORAGE_KEY,
    ),
  ).toBe(activeId);
  if (isMobile)
    await page.getByRole("button", { name: "Đóng menu", exact: true }).click();
  await expect(
    page.getByRole("button", { name: "Dừng chờ câu trả lời" }),
  ).toBeVisible();
  expect(requests).toHaveLength(1);
  await held!.fulfill({ json: answer });
  await expect(page.locator(".answer-text")).toHaveText(answer.answer);
  await expect(
    page.getByRole("textbox", { name: "Câu hỏi của bạn" }),
  ).toHaveValue("Nháp đang viết");
  await menu(page, isMobile);
  await upload.setInputFiles(backupFile(incoming));
  await page
    .getByRole("button", { name: "Nhập hội thoại", exact: true })
    .click();
  await expect(page.locator(".history-backup-message")).toContainText(
    "Đã thêm 0 hội thoại, bỏ qua 2",
  );
  if (isMobile)
    await page.getByRole("button", { name: "Đóng menu", exact: true }).click();
  await page
    .getByRole("textbox", { name: "Câu hỏi của bạn" })
    .fill("Hỏi tiếp câu trước");
  await page.getByRole("button", { name: "Gửi câu hỏi", exact: true }).click();
  await expect(page.locator(".answer-text").last()).toHaveText(
    "Tiếp nối đúng hội thoại.",
  );
  expect(requests[1]).toEqual({
    question: "Hỏi tiếp câu trước",
    history: [
      { role: "user", content: "Cuộc hỏi đáp đang chạy" },
      { role: "assistant", content: answer.answer },
    ],
  });
});

test("rejects invalid or oversized files without altering history", async ({
  page,
  isMobile,
}) => {
  await page.addInitScript(
    ({ key, data }) => localStorage.setItem(key, JSON.stringify(data)),
    { key: CHAT_STORAGE_KEY, data: seed },
  );
  await page.goto("/");
  await expect(
    page.getByRole("textbox", { name: "Câu hỏi của bạn" }),
  ).toBeVisible();
  await menu(page, isMobile);
  const before = await page.evaluate(
    (key) => localStorage.getItem(key),
    CHAT_STORAGE_KEY,
  );
  const upload = page.getByLabel("Chọn file lịch sử JSON");
  await upload.setInputFiles({
    name: "broken.json",
    mimeType: "application/json",
    buffer: Buffer.from("{PRIVATE_CANARY"),
  });
  await expect(page.locator(".history-backup-error")).toContainText(
    "không đúng định dạng",
  );
  await expect(page.locator(".history-backup-error")).not.toContainText(
    "PRIVATE_CANARY",
  );
  await upload.setInputFiles({
    name: "large.json",
    mimeType: "application/json",
    buffer: Buffer.alloc(MAX_BACKUP_BYTES + 1, " "),
  });
  await expect(page.locator(".history-backup-error")).toContainText(
    "File quá lớn",
  );
  expect(
    await page.evaluate((key) => localStorage.getItem(key), CHAT_STORAGE_KEY),
  ).toBe(before);
  await expect(page.getByRole("link", { name: /Mở hội thoại:/ })).toHaveCount(
    2,
  );
});
