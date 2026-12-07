"use client";

/** Appearance: light (default) or the v2 dark look. Saved in this browser only. */

import { setTheme, type Theme } from "@/lib/theme";
import { useTheme } from "@/lib/useTheme";
import { Chip, Panel } from "./ui";

const CHOICES: { id: Theme; label: string; hint: string }[] = [
  { id: "light", label: "Light", hint: "White portrait layout (default)" },
  { id: "dark", label: "Dark", hint: "The earlier dark look" },
];

export function ThemePanel() {
  const theme = useTheme();
  return (
    <Panel title="Appearance">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-[length:var(--text-sm)] text-[var(--text-muted)]">
          Theme for this browser. The choice is saved here and applies at once.
        </p>
        <div role="group" aria-label="Theme" className="flex gap-2">
          {CHOICES.map((c) => (
            <Chip key={c.id} active={theme === c.id} title={c.hint} onClick={() => setTheme(c.id)}>
              {c.label}
            </Chip>
          ))}
        </div>
      </div>
    </Panel>
  );
}
