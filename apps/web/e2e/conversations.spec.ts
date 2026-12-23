import { expect, test, type Page, type Route } from "@playwright/test";
import { answer } from "../tests/fixtures";
import { CHAT_STORAGE_KEY } from "../lib/conversations";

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
async function send(page: Page, question: string) {
  await page.getByRole("textbox").fill(question);
  await page.getByRole("button", { name: "Gửi câu hỏi", exact: true }).click();
}

test("pins and unpins without interrupting generation and remembers ordering after reload", async ({
  page,
  isMobile,
}, testInfo) => {
  const seed = {
    version: 1,
    activeId: "older",
    conversations: [
      {
        id: "older",
        title: "Quan trọng",
        createdAt: 1,
        updatedAt: 1,
        draft: "",
        exchanges: [{ id: "old-turn", question: "Câu hỏi gốc", answer }],
      },
      {
        id: "newer",
        title: "Mới hơn",
        createdAt: 2,
        updatedAt: 9_999_999_999_999,
        draft: "",
        exchanges: [{ id: "new-turn", question: "Hội thoại khác", answer }],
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
  const completed = { ...answer, answer: "Hoàn tất câu hỏi đang chờ." };
  await page.route("**/api/aegis/ask", (route) => {
    requests.push(route.request().postDataJSON());
    if (requests.length === 1) {
      held = route;
      return;
    }
    return route.fulfill({
      json: { ...answer, answer: "Câu trả lời tiếp nối." },
    });
  });
  await page.goto("/");
  await expect(
    page.getByRole("textbox", { name: "Câu hỏi của bạn" }),
  ).toBeVisible();
  await page
    .getByRole("combobox", { name: "Chế độ giao diện" })
    .selectOption(isMobile ? "dark" : "light");
  await send(page, "Tiếp tục hội thoại đang mở");
  await expect.poll(() => Boolean(held)).toBe(true);
  await menu(page, isMobile);
  const links = page.locator(".history-list a");
  await expect(links).toHaveText(["Mới hơn", "Quan trọng"]);
  const row = page.locator(".history-list li").filter({
    has: page.getByRole("link", { name: "Mở hội thoại: Quan trọng" }),
  });
  const pin = row.getByRole("button", { name: "Ghim hội thoại: Quan trọng" });
  await row.hover();
  await pin.click();
  await expect(pin).toHaveAttribute("aria-pressed", "true");
  await expect(links).toHaveText(["Quan trọng", "Mới hơn"]);
  expect(requests).toHaveLength(1);
  if (isMobile)
    await page.getByRole("button", { name: "Đóng menu", exact: true }).click();
  await expect(
    page.getByRole("button", { name: "Dừng chờ câu trả lời" }),
  ).toBeVisible();
  await held!.fulfill({ json: completed });
  await expect(page.locator(".answer-text").last()).toHaveText(
    completed.answer,
  );
  await page.reload();
  await expect(page.locator(".conversation-title")).toHaveText("Quan trọng");
  await expect(page.locator(".answer-text").last()).toHaveText(
    completed.answer,
  );
  await menu(page, isMobile);
  await expect(pin).toHaveAttribute("aria-pressed", "true");
  await expect(links).toHaveText(["Quan trọng", "Mới hơn"]);
  const search = page.getByRole("searchbox", { name: "Tìm kiếm hội thoại" });
  await search.fill("moi hon");
  await expect(links).toHaveText(["Mới hơn"]);
  await page.getByRole("button", { name: "Xóa tìm kiếm" }).click();
  await page.screenshot({
    path: testInfo.outputPath("pinned-conversations.png"),
    fullPage: true,
    animations: "disabled",
  });
  await row.hover();
  await pin.click();
  await expect(pin).toHaveAttribute("aria-pressed", "false");
  await expect(links).toHaveText(["Mới hơn", "Quan trọng"]);
  await page.reload();
  await expect(page.locator(".conversation-title")).toHaveText("Quan trọng");
  await menu(page, isMobile);
  await expect(pin).toHaveAttribute("aria-pressed", "false");
  await expect(links).toHaveText(["Mới hơn", "Quan trọng"]);
  if (isMobile)
    await page.getByRole("button", { name: "Đóng menu", exact: true }).click();
  expect(requests).toHaveLength(1);
  await send(page, "Bạn vừa trả lời gì?");
  await expect(page.locator(".answer-text").last()).toHaveText(
    "Câu trả lời tiếp nối.",
  );
  expect(requests[1]).toEqual({
    question: "Bạn vừa trả lời gì?",
    history: [
      { role: "user", content: "Câu hỏi gốc" },
      { role: "assistant", content: answer.answer },
      { role: "user", content: "Tiếp tục hội thoại đang mở" },
      { role: "assistant", content: completed.answer },
    ],
  });
});

test("searches and renames during generation, persists the name and preserves follow-up context", async ({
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
    return route.fulfill({ json: { ...answer, answer: "Bước tiếp theo" } });
  });
  await page.goto("/");
  await expect(
    page.getByRole("textbox", { name: "Câu hỏi của bạn" }),
  ).toBeVisible();
  await page
    .getByRole("combobox", { name: "Chế độ giao diện" })
    .selectOption(isMobile ? "dark" : "light");
  await send(page, "Kế hoạch học tập");
  await expect.poll(() => Boolean(held)).toBe(true);
  await menu(page, isMobile);
  const row = page.locator(".history-list li");
  await row.hover();
  await row
    .getByRole("button", { name: "Đổi tên hội thoại: Kế hoạch học tập" })
    .click();
  const input = page.getByRole("textbox", { name: "Tên hội thoại" });
  await expect(input).toBeFocused();
  await input.fill(" ");
  await page.getByRole("button", { name: "Lưu tên hội thoại" }).click();
  await expect(page.locator(".history-name-error")).toContainText(
    "1 đến 80 ký tự",
  );
  await input.fill("  Lộ trình TypeScript  ");
  await page.screenshot({
    path: testInfo.outputPath("rename-conversation.png"),
    fullPage: true,
    animations: "disabled",
  });
  await input.press("Enter");
  await expect(
    page.getByRole("link", { name: "Mở hội thoại: Lộ trình TypeScript" }),
  ).toBeVisible();
  const search = page.getByRole("searchbox", { name: "Tìm kiếm hội thoại" });
  await search.fill("KHÔNG KHỚP");
  await expect(
    page.getByText("Không tìm thấy hội thoại phù hợp."),
  ).toBeVisible();
  await search.fill("lo trinh");
  await expect(
    page.getByRole("link", { name: "Mở hội thoại: Lộ trình TypeScript" }),
  ).toBeVisible();
  expect(requests).toHaveLength(1);
  if (isMobile)
    await page.getByRole("button", { name: "Đóng menu", exact: true }).click();
  await expect(
    page.getByRole("button", { name: "Dừng chờ câu trả lời" }),
  ).toBeVisible();
  await held!.fulfill({ json: answer });
  await expect(page.locator(".answer-text")).toHaveText(answer.answer);
  await page
    .getByRole("textbox", { name: "Câu hỏi của bạn" })
    .fill("Bản nháp giữ nguyên");
  await page.reload();
  await expect(
    page.getByRole("textbox", { name: "Câu hỏi của bạn" }),
  ).toHaveValue("Bản nháp giữ nguyên");
  await expect(page.locator(".conversation-title")).toHaveText(
    "Lộ trình TypeScript",
  );
  await expect(page.locator(".answer-text")).toHaveText(answer.answer);
  await menu(page, isMobile);
  await expect(search).toHaveValue("");
  await search.fill("cau tra loi");
  await expect(
    page.getByRole("link", { name: "Mở hội thoại: Lộ trình TypeScript" }),
  ).toBeVisible();
  await page.screenshot({
    path: testInfo.outputPath("search-conversation.png"),
    fullPage: true,
    animations: "disabled",
  });
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBe(true);
  await page.getByRole("button", { name: "Xóa tìm kiếm" }).click();
  await expect(search).toBeFocused();
  if (isMobile)
    await page.getByRole("button", { name: "Đóng menu", exact: true }).click();
  expect(requests).toHaveLength(1);
  await send(page, "Bước tiếp theo là gì?");
  await expect(page.locator(".answer-text").last()).toHaveText(
    "Bước tiếp theo",
  );
  expect(requests[1]).toEqual({
    question: "Bước tiếp theo là gì?",
    history: [
      { role: "user", content: "Kế hoạch học tập" },
      { role: "assistant", content: answer.answer },
    ],
  });
});

test("persists chats and drafts, isolates context and deletes only the selected chat", async ({
  page,
  isMobile,
}, testInfo) => {
  const requests: unknown[] = [];
  await page.route("**/api/aegis/ask", (route) => {
    requests.push(route.request().postDataJSON());
    return route.fulfill({
      json: { ...answer, answer: `Trả lời số ${requests.length}` },
    });
  });
  await page.goto("/");
  await send(page, "Tên tôi là Lan");
  await expect(page.locator(".answer-text")).toHaveText("Trả lời số 1");
  await page.getByRole("textbox").fill("Tên tôi là gì?");
  await page.reload();
  await expect(page.getByRole("textbox")).toHaveValue("Tên tôi là gì?");
  await expect(page.locator(".answer-text")).toHaveText("Trả lời số 1");
  expect(requests).toHaveLength(1);
  await send(page, "Tên tôi là gì?");
  await expect(page.locator(".answer-text").last()).toHaveText("Trả lời số 2");
  expect(requests[1]).toEqual({
    question: "Tên tôi là gì?",
    history: [
      { role: "user", content: "Tên tôi là Lan" },
      { role: "assistant", content: "Trả lời số 1" },
    ],
  });
  await menu(page, isMobile);
  await page.getByRole("link", { name: "Hội thoại mới", exact: true }).click();
  await expect(page.locator(".answer-text")).toHaveCount(0);
  await send(page, "Hội thoại riêng");
  await expect(page.locator(".answer-text")).toHaveText("Trả lời số 3");
  expect(requests[2]).toEqual({ question: "Hội thoại riêng" });
  await menu(page, isMobile);
  await page
    .getByRole("link", { name: "Mở hội thoại: Tên tôi là Lan", exact: true })
    .click();
  await expect(page.locator(".answer-text")).toHaveCount(2);
  await expect(page.getByText("Trả lời số 3", { exact: true })).toHaveCount(0);
  await page.reload();
  await expect(page.locator(".answer-text")).toHaveCount(2);
  await menu(page, isMobile);
  await expect(page.getByRole("link", { name: /Mở hội thoại:/ })).toHaveCount(
    2,
  );
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBe(true);
  await page.screenshot({
    path: testInfo.outputPath("conversation-history.png"),
    fullPage: true,
  });
  page.once("dialog", (dialog) => dialog.accept());
  const row = page.locator(".history-list li").filter({
    has: page.getByRole("link", {
      name: "Mở hội thoại: Tên tôi là Lan",
      exact: true,
    }),
  });
  await row.hover();
  await row.getByRole("button", { name: /Xóa hội thoại:/ }).click();
  await expect(
    page.getByRole("link", {
      name: "Mở hội thoại: Tên tôi là Lan",
      exact: true,
    }),
  ).toHaveCount(0);
  await page.reload();
  await expect(page.locator(".answer-text")).toHaveText("Trả lời số 3");
  expect(requests).toHaveLength(3);
});

test("preserves a failed or interrupted in-flight request after reload without replaying it", async ({
  page,
}) => {
  const held: Route[] = [];
  await page.route("**/api/aegis/ask", (route) => {
    held.push(route);
  });
  await page.goto("/");
  await send(page, "Yêu cầu đang xử lý");
  await expect(
    page.getByRole("button", { name: "Dừng chờ câu trả lời" }),
  ).toBeVisible();
  await expect.poll(() => held.length).toBe(1);
  await page.reload();
  // Browser navigation can reject fetch before pagehide, persisting its network
  // failure first; otherwise the loader marks the pending record interrupted.
  await expect(page.locator("article [role=alert]")).toContainText(
    /gián đoạn|Không kết nối được API|Đã dừng chờ/,
  );
  await expect(
    page.getByRole("button", { name: "Dừng chờ câu trả lời" }),
  ).toHaveCount(0);
  await expect(
    page.getByRole("button", { name: "Thử lại câu hỏi", exact: true }),
  ).toBeEnabled();
  expect(held).toHaveLength(1);
  await held[0].abort().catch(() => {});
});

test("still answers with a visible warning when chat storage is blocked", async ({
  page,
}) => {
  await page.addInitScript(() => {
    const original = Storage.prototype.setItem;
    Storage.prototype.setItem = function (key, value) {
      if (key === "aegis-conversations-v1")
        throw new DOMException("blocked", "QuotaExceededError");
      original.call(this, key, value);
    };
  });
  let calls = 0;
  await page.route("**/api/aegis/ask", (route) => {
    calls++;
    return route.fulfill({ json: answer });
  });
  await page.goto("/");
  await send(page, "Vẫn hỏi đáp được");
  await expect(page.locator(".answer-text")).toHaveText(answer.answer);
  await expect(page.locator(".history-warning[role=alert]")).toContainText(
    "Không lưu được lịch sử",
  );
  await expect(page.getByRole("button", { name: "Thử lưu lại" })).toBeVisible();
  expect(calls).toBe(1);
  await page.reload();
  await expect(page.locator(".answer-text")).toHaveCount(0);
  expect(calls).toBe(1);
});
