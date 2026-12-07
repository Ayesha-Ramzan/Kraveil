/**
 * Wake by sound in Settings (#21): pure logic.
 *
 * The server owns the truth (`GET /api/wake`); this parses it defensively and
 * decides which controls are enabled. A wake only starts the voice listening
 * flow; nothing here can run a command, and a malformed answer never enables a
 * control that opens the laptop microphone.
 */

export interface WakeView {
  running: boolean;
  state: string;
  message: string;
  doubleClap: boolean;
  fingerSnap: boolean;
  sensitivity: number;
  defaultSensitivity: number;
  listen: boolean;
  /** Only the owner's browser may start, stop or change the listener. */
  canControl: boolean;
  note: string;
}

export const DEFAULT_SENSITIVITY = 0.5;

const obj = (v: unknown): Record<string, unknown> =>
  v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : {};
const str = (v: unknown, max = 300): string => (typeof v === "string" ? v.slice(0, max) : "");

export function clamp01(n: unknown, fallback = DEFAULT_SENSITIVITY): number {
  return typeof n === "number" && Number.isFinite(n) ? Math.min(1, Math.max(0, n)) : fallback;
}

export function parseWake(raw: unknown): WakeView | null {
  const r = obj(raw);
  if (!r.status || typeof r.status !== "object") return null;
  const status = obj(r.status);
  const settings = obj(r.settings);
  return {
    running: status.running === true,
    state: str(status.state, 30),
    message: str(status.message),
    doubleClap: settings.double_clap === true,
    fingerSnap: settings.finger_snap === true,
    sensitivity: clamp01(settings.sensitivity),
    defaultSensitivity: clamp01(settings.default_sensitivity),
    listen: settings.listen === true,
    // An explicit yes only: a malformed answer leaves every control off.
    canControl: r.can_control === true,
    note: str(r.note),
  };
}

export const anyTrigger = (v: WakeView): boolean => v.doubleClap || v.fingerSnap;

/** Start needs a trigger on, the owner's browser, and nothing already running. */
export const canStart = (v: WakeView | null): boolean =>
  !!v && v.canControl && anyTrigger(v) && !v.running;

export const canStop = (v: WakeView | null): boolean => !!v && v.canControl && v.running;

/** One line for the status area: the engine's message, plus why a wake did nothing. */
export function statusLine(v: WakeView | null): string {
  if (!v) return "";
  return [v.message, v.note].filter(Boolean).join(" · ");
}

/** The slider's words, so the number is never the only signal. */
export function sensitivityWord(n: number): string {
  if (n < 0.2) return "Hard to wake";
  if (n < 0.45) return "Lower";
  if (n <= 0.55) return "Balanced";
  if (n <= 0.8) return "Higher";
  return "Wakes very easily";
}

/** Why the controls are disabled, in words; "" when they are not. */
export function readOnlyReason(v: WakeView | null): string {
  if (!v || v.canControl) return "";
  return "Only the owner's browser on this computer can change this; a paired phone can only look.";
}
