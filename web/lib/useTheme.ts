"use client";

import { useSyncExternalStore } from "react";

import { DEFAULT_THEME, THEME_EVENT, readTheme, type Theme } from "./theme";

function subscribe(onChange: () => void): () => void {
  window.addEventListener(THEME_EVENT, onChange);
  // Another tab changing the stored theme does not fire our event; the
  // attribute is only changed by setTheme, so this tab stays the source.
  return () => window.removeEventListener(THEME_EVENT, onChange);
}

/** The live theme, read from <html data-theme>. Server snapshot = the default. */
export function useTheme(): Theme {
  return useSyncExternalStore(subscribe, () => readTheme(), () => DEFAULT_THEME);
}
