/**
 * Light / dark theme (v3). Light is the default; dark is the v2 look, kept as a
 * persisted choice in Settings.
 *
 * `data-theme` lives on <html> and is set by BOOT_SCRIPT before first paint
 * (layout.tsx), so a dark user never sees a flash of white. Everything else
 * reads the attribute: `useTheme` subscribes to it, so two components can never
 * disagree about the theme.
 */

export type Theme = "light" | "dark";

export const THEME_KEY = "kraveil.theme";
export const DEFAULT_THEME: Theme = "light";
export const THEME_EVENT = "kraveil-theme";

/** Anything that is not exactly "dark" is the default: a stale or hand-edited value never breaks the page. */
export function parseTheme(value: unknown): Theme {
  return value === "dark" ? "dark" : DEFAULT_THEME;
}

/** The page's `<meta name="theme-color">` per theme (the browser bar on a phone). */
export const THEME_COLOR: Record<Theme, string> = { light: "#ffffff", dark: "#080808" };

/** Inline in <head>: runs before the first paint. Mirrors parseTheme, in ES5. */
export const BOOT_SCRIPT =
  `try{var t=localStorage.getItem(${JSON.stringify(THEME_KEY)});` +
  `document.documentElement.setAttribute("data-theme",t==="dark"?"dark":"light")}catch(e){}`;

export function readTheme(doc: Pick<Document, "documentElement"> | undefined = typeof document === "undefined" ? undefined : document): Theme {
  return parseTheme(doc?.documentElement.getAttribute("data-theme"));
}

/** Apply and persist. Storage may be blocked (private mode): the choice then lasts for this page only. */
export function setTheme(theme: Theme): void {
  document.documentElement.setAttribute("data-theme", theme);
  try {
    localStorage.setItem(THEME_KEY, theme);
  } catch {
    /* not persisted; still applied */
  }
  document
    .querySelector('meta[name="theme-color"]')
    ?.setAttribute("content", THEME_COLOR[theme]);
  window.dispatchEvent(new Event(THEME_EVENT));
}
