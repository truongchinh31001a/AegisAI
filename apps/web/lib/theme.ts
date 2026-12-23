export type ThemePreference = "light" | "dark" | "system";

export const THEME_STORAGE_KEY = "aegis-theme";
const THEME_EVENT = "aegis:theme-change";
const DARK_QUERY = "(prefers-color-scheme: dark)";

function isPreference(value: unknown): value is ThemePreference {
  return value === "light" || value === "dark" || value === "system";
}

function readSavedPreference(): ThemePreference | null {
  try {
    const value = window.localStorage.getItem(THEME_STORAGE_KEY);
    return isPreference(value) ? value : "system";
  } catch {
    return null;
  }
}

export function getThemePreference(): ThemePreference {
  const value = document.documentElement.dataset.themePreference;
  return isPreference(value) ? value : "system";
}

export function getServerThemePreference(): ThemePreference {
  return "system";
}

function applyPreference(preference: ThemePreference): void {
  const systemDark = window.matchMedia?.(DARK_QUERY).matches ?? false;
  const resolved =
    preference === "system" ? (systemDark ? "dark" : "light") : preference;
  document.documentElement.dataset.themePreference = preference;
  document.documentElement.dataset.theme = resolved;
  document
    .querySelector('meta[name="theme-color"]')
    ?.setAttribute("content", resolved === "dark" ? "#0b1220" : "#f6f8fc");
}

export function setThemePreference(preference: ThemePreference): void {
  applyPreference(preference);
  try {
    window.localStorage.setItem(THEME_STORAGE_KEY, preference);
  } catch {
    // Storage can be denied or full. The choice still works in this tab.
  }
  window.dispatchEvent(new Event(THEME_EVENT));
}

export function subscribeToTheme(listener: () => void): () => void {
  const query = window.matchMedia?.(DARK_QUERY);
  const notify = () => {
    applyPreference(getThemePreference());
    listener();
  };
  const onStorage = (event: StorageEvent) => {
    if (event.key !== THEME_STORAGE_KEY && event.key !== null) return;
    applyPreference(isPreference(event.newValue) ? event.newValue : "system");
    listener();
  };

  // Another tab may change storage between the head script and hydration.
  // Re-read here so an early storage event cannot leave this tab stale.
  applyPreference(readSavedPreference() ?? getThemePreference());
  window.addEventListener(THEME_EVENT, notify);
  window.addEventListener("storage", onStorage);
  query?.addEventListener("change", notify);
  return () => {
    window.removeEventListener(THEME_EVENT, notify);
    window.removeEventListener("storage", onStorage);
    query?.removeEventListener("change", notify);
  };
}

// Fixed application code only. Runs in <head> before paint; storage is validated
// rather than interpolated into HTML. Keep the resolution rules above in sync.
export const THEME_INIT_SCRIPT = `(() => {
  let preference = 'system';
  try {
    const saved = localStorage.getItem('aegis-theme');
    if (saved === 'light' || saved === 'dark' || saved === 'system') preference = saved;
  } catch {}
  const systemDark = window.matchMedia?.('(prefers-color-scheme: dark)').matches ?? false;
  const resolved = preference === 'system' ? (systemDark ? 'dark' : 'light') : preference;
  document.documentElement.dataset.themePreference = preference;
  document.documentElement.dataset.theme = resolved;
  document.querySelector('meta[name="theme-color"]')?.setAttribute('content', resolved === 'dark' ? '#0b1220' : '#f6f8fc');
})();`;
