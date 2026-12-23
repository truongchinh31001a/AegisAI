import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ThemeSwitcher } from "@/components/theme-switcher";
import {
  getServerThemePreference,
  setThemePreference,
  subscribeToTheme,
  THEME_INIT_SCRIPT,
  THEME_STORAGE_KEY,
} from "@/lib/theme";

let systemDark: boolean;
let changes: Set<() => void>;

beforeEach(() => {
  localStorage.clear();
  delete document.documentElement.dataset.theme;
  delete document.documentElement.dataset.themePreference;
  document.head.innerHTML = '<meta name="theme-color" content="#f6f8fc">';
  systemDark = false;
  changes = new Set();
  vi.stubGlobal(
    "matchMedia",
    vi.fn(() => ({
      get matches() {
        return systemDark;
      },
      addEventListener: (_type: string, listener: () => void) =>
        changes.add(listener),
      removeEventListener: (_type: string, listener: () => void) =>
        changes.delete(listener),
    })),
  );
});
afterEach(() => {
  localStorage.clear();
  delete document.documentElement.dataset.theme;
  delete document.documentElement.dataset.themePreference;
});

function boot() {
  new Function(THEME_INIT_SCRIPT)();
}
function changeSystem(dark: boolean) {
  systemDark = dark;
  for (const listener of changes) listener();
}

describe("theme initialization and persistence", () => {
  it("defaults to the OS scheme without writing a preference", () => {
    systemDark = true;
    boot();
    expect(document.documentElement.dataset.theme).toBe("dark");
    expect(document.documentElement.dataset.themePreference).toBe("system");
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBeNull();
    expect(getServerThemePreference()).toBe("system");
  });
  it.each(["light", "dark"])(
    "restores saved %s before hydration",
    (preference) => {
      systemDark = preference === "light";
      localStorage.setItem(THEME_STORAGE_KEY, preference);
      boot();
      expect(document.documentElement.dataset.theme).toBe(preference);
      expect(document.documentElement.dataset.themePreference).toBe(preference);
    },
  );
  it("ignores invalid stored values", () => {
    localStorage.setItem(THEME_STORAGE_KEY, "untrusted-value");
    boot();
    expect(document.documentElement.dataset.themePreference).toBe("system");
    expect(document.documentElement.dataset.theme).toBe("light");
  });
  it("initializes when reading storage is denied", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new DOMException("denied", "SecurityError");
    });
    systemDark = true;
    expect(boot).not.toThrow();
    expect(document.documentElement.dataset.theme).toBe("dark");
  });
  it("keeps switching when persistence fails", () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("full", "QuotaExceededError");
    });
    render(<ThemeSwitcher />);
    fireEvent.change(
      screen.getByRole("combobox", { name: "Chế độ giao diện" }),
      { target: { value: "dark" } },
    );
    expect(document.documentElement.dataset.theme).toBe("dark");
    expect(screen.getByRole("combobox")).toHaveValue("dark");
    expect(document.querySelector('meta[name="theme-color"]')).toHaveAttribute(
      "content",
      "#0b1220",
    );
  });
  it("follows system changes only in system mode and releases listeners", () => {
    const notify = vi.fn();
    const unsubscribe = subscribeToTheme(notify);
    changeSystem(true);
    expect(document.documentElement.dataset.theme).toBe("dark");
    setThemePreference("light");
    changeSystem(true);
    expect(document.documentElement.dataset.theme).toBe("light");
    unsubscribe();
    expect(changes.size).toBe(0);
  });
  it("synchronizes another tab, ignores other keys and handles storage clearing", () => {
    const unsubscribe = subscribeToTheme(vi.fn());
    window.dispatchEvent(
      new StorageEvent("storage", { key: "other", newValue: "dark" }),
    );
    expect(document.documentElement.dataset.theme).toBe("light");
    window.dispatchEvent(
      new StorageEvent("storage", { key: THEME_STORAGE_KEY, newValue: "dark" }),
    );
    expect(document.documentElement.dataset.theme).toBe("dark");
    window.dispatchEvent(
      new StorageEvent("storage", { key: null, newValue: null }),
    );
    expect(document.documentElement.dataset.themePreference).toBe("system");
    expect(document.documentElement.dataset.theme).toBe("light");
    unsubscribe();
  });
  it("exposes a labelled native control and preserves its value on remount", () => {
    const view = render(<ThemeSwitcher />);
    const control = screen.getByRole("combobox", { name: "Chế độ giao diện" });
    fireEvent.change(control, { target: { value: "dark" } });
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("dark");
    view.unmount();
    render(<ThemeSwitcher />);
    expect(screen.getByRole("combobox")).toHaveValue("dark");
    act(() => {
      changeSystem(false);
    });
    expect(document.documentElement.dataset.theme).toBe("dark");
  });
  it("catches a cross-tab change that arrived before hydration subscribed", () => {
    boot();
    expect(document.documentElement.dataset.theme).toBe("light");
    localStorage.setItem(THEME_STORAGE_KEY, "dark");
    render(<ThemeSwitcher />);
    expect(document.documentElement.dataset.theme).toBe("dark");
    expect(screen.getByRole("combobox")).toHaveValue("dark");
  });
});
