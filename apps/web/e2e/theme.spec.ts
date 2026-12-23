import { expect, test, type Page } from "@playwright/test";
import { answer } from "../tests/fixtures";

test.beforeEach(async ({ context }) => {
  await context.route("**/api/aegis/health", (route) =>
    route.fulfill({
      json: { status: "ok", service: "aegis-ai", version: "0.1.0" },
    }),
  );
  await context.route("**/api/aegis/ready", (route) =>
    route.fulfill({ json: { status: "ready", error_code: null } }),
  );
});

const preference = (page: Page) =>
  page.getByRole("combobox", { name: "Chế độ giao diện" });

test("theme changes keep the draft, answer and request count intact", async ({
  page,
}) => {
  let generations = 0;
  await page.route("**/api/aegis/ask", (route) => {
    generations++;
    return route.fulfill({ json: answer });
  });
  await page.goto("/demo");
  await page.getByRole("textbox").fill("Câu hỏi giữ nguyên khi đổi giao diện");
  await preference(page).selectOption("dark");
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await expect(page.getByRole("textbox")).toHaveValue(
    "Câu hỏi giữ nguyên khi đổi giao diện",
  );
  await expect(
    page.getByRole("button", { name: "Gửi câu hỏi", exact: true }),
  ).toBeEnabled();
  await page.getByRole("button", { name: "Gửi câu hỏi", exact: true }).click();
  await expect(page.getByText(answer.answer)).toBeVisible();
  await preference(page).selectOption("light");
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  await expect(page.getByText(answer.answer)).toBeVisible();
  expect(generations).toBe(1);
  await preference(page).selectOption("dark");
  await page.goto("/system");
  await expect(preference(page)).toHaveValue("dark");
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await expect(preference(page)).toHaveValue("dark");
  expect(generations).toBe(1);
});

test("system preference follows the OS while an explicit choice overrides it", async ({
  page,
}) => {
  await page.emulateMedia({ colorScheme: "light" });
  await page.goto("/");
  await expect(preference(page)).toHaveValue("system");
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  await page.emulateMedia({ colorScheme: "dark" });
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await preference(page).selectOption("light");
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  await page.emulateMedia({ colorScheme: "light" });
  await page.emulateMedia({ colorScheme: "dark" });
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  await preference(page).selectOption("system");
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await page.reload();
  await expect(preference(page)).toHaveValue("system");
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
});

test("theme still works when browser storage is blocked", async ({ page }) => {
  await page.addInitScript(() => {
    Storage.prototype.getItem = () => {
      throw new DOMException("denied", "SecurityError");
    };
    Storage.prototype.setItem = () => {
      throw new DOMException("denied", "SecurityError");
    };
  });
  await page.emulateMedia({ colorScheme: "dark" });
  await page.goto("/");
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await preference(page).selectOption("light");
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  await expect(preference(page)).toHaveValue("light");
});

test("saved dark theme applies even before the React bundles load", async ({
  page,
}) => {
  await page.emulateMedia({ colorScheme: "light" });
  await page.addInitScript(() => localStorage.setItem("aegis-theme", "dark"));
  await page.route("**/_next/**/*.js*", (route) => route.abort());
  await page.goto("/", { waitUntil: "domcontentloaded" });
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await expect(page.locator("body")).toHaveCSS(
    "background-color",
    "rgb(11, 18, 32)",
  );
});

test("preference synchronizes across tabs", async ({ page, context }) => {
  await page.goto("/");
  const other = await context.newPage();
  await other.goto("/guide");
  await preference(page).selectOption("dark");
  await expect(other.locator("html")).toHaveAttribute("data-theme", "dark");
  await expect(preference(other)).toHaveValue("dark");
  await preference(other).selectOption("light");
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  await other.close();
});

test("dark pages reflow and keep readable text and controls", async ({
  page,
}, testInfo) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("console", (message) => {
    if (
      message.type() === "error" &&
      /hydrat|did not match|didn't match/i.test(message.text())
    )
      errors.push(message.text());
  });
  await page.addInitScript(() => localStorage.setItem("aegis-theme", "dark"));
  for (const [path, name] of [
    ["/", "workspace"],
    ["/system", "system"],
    ["/guide", "guide"],
  ]) {
    await page.goto(path);
    await expect(preference(page)).toHaveValue("dark");
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    ).toBe(true);
    const ratios = await page
      .locator(".page-heading p, .composer-label > span, .scope-note")
      .evaluateAll((elements) =>
        elements.map((element) => {
          const luminance = (color: string) => {
            const rgb = color
              .match(/[\d.]+/g)!
              .slice(0, 3)
              .map(Number)
              .map((value) => {
                const c = value / 255;
                return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
              });
            return rgb[0] * 0.2126 + rgb[1] * 0.7152 + rgb[2] * 0.0722;
          };
          let surface: Element | null = element;
          let background = "rgba(0, 0, 0, 0)";
          while (surface) {
            background = getComputedStyle(surface).backgroundColor;
            if (background !== "rgba(0, 0, 0, 0)") break;
            surface = surface.parentElement;
          }
          const foreground = luminance(getComputedStyle(element).color);
          const behind = luminance(background);
          return (
            (Math.max(foreground, behind) + 0.05) /
            (Math.min(foreground, behind) + 0.05)
          );
        }),
      );
    expect(ratios.length).toBeGreaterThan(0);
    for (const ratio of ratios) expect(ratio).toBeGreaterThanOrEqual(4.5);
    await page.screenshot({
      path: testInfo.outputPath(`${name}-dark.png`),
      fullPage: true,
    });
  }
  expect(errors).toEqual([]);
});
