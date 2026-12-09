/**
 * First-run setup wizard (#10): pure logic.
 *
 * The server owns what is true (`GET /api/setup/checks`); this file parses it
 * defensively, decides when the wizard opens, and words every failure as
 * "what failed, the likely cause, what to do". Nothing here holds a key.
 */

export type StepId = "model" | "mic" | "desktop" | "phone" | "done";

export const STEPS: { id: StepId; label: string; optional: boolean }[] = [
  { id: "model", label: "Model", optional: false },
  { id: "mic", label: "Microphone", optional: true },
  { id: "desktop", label: "Desktop", optional: true },
  { id: "phone", label: "Android", optional: true },
  { id: "done", label: "Done", optional: false },
];

export interface MissingTool {
  capability: string;
  tool: string;
  hint: string;
}

export interface ProviderChoice {
  id: string;
  label: string;
  hasKey: boolean;
}

export interface Checks {
  choices: ProviderChoice[];
  /** Whether THIS page may send a key. The server enforces it; this only explains. */
  keyAllowed: boolean;
  keyBlockReason: string;
  firstRun: boolean;
  completed: boolean;
  usable: string[];
  /** Providers chat will actually try, first one first. */
  chain: string[];
  providerStatus: string;
  providerError: boolean;
  desktopSummary: string;
  missing: MissingTool[];
  desktopError: boolean;
  sttBackend: string;
  sttStatus: string;
  tts: boolean;
  liveConfigured: boolean;
  phones: number;
}

const str = (v: unknown, max = 200): string => (typeof v === "string" ? v.slice(0, max) : "");
const obj = (v: unknown): Record<string, unknown> =>
  v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : {};

export function parseChecks(raw: unknown): Checks {
  const r = obj(raw);
  const providers = obj(r.providers);
  const desktop = obj(r.desktop);
  const voice = obj(r.voice);
  const missing = (Array.isArray(desktop.missing) ? desktop.missing : [])
    .map(obj)
    .map((m) => ({ capability: str(m.capability, 60), tool: str(m.tool, 80), hint: str(m.hint, 120) }))
    .filter((m) => m.capability);
  const choices = (Array.isArray(providers.choices) ? providers.choices : [])
    .map(obj)
    .map((c) => ({ id: str(c.id, 40), label: str(c.label, 60), hasKey: c.has_key === true }))
    .filter((c) => c.id);
  const keyEntry = obj(r.key_entry);
  return {
    choices,
    // Missing or malformed means "no": a key field is only offered on an explicit yes.
    keyAllowed: keyEntry.allowed === true,
    keyBlockReason: str(keyEntry.reason, 400),
    // Only an explicit true opens the wizard on its own.
    firstRun: r.first_run === true,
    completed: r.completed === true,
    usable: (Array.isArray(providers.usable) ? providers.usable : []).map((p) => str(p, 40)).filter(Boolean),
    chain: (Array.isArray(providers.chain) ? providers.chain : []).map((p) => str(p, 40)).filter(Boolean),
    providerStatus: str(providers.status),
    providerError: typeof providers.error === "string",
    desktopSummary: str(desktop.summary),
    missing,
    desktopError: typeof desktop.error === "string",
    sttBackend: str(voice.stt_backend, 60),
    sttStatus: str(voice.stt_status),
    tts: voice.tts_available === true,
    liveConfigured: voice.live_configured === true,
    phones: typeof r.phones === "number" ? r.phones : 0,
  };
}

/** Auto-open on first run only, and never again once dismissed this session. */
export function shouldAutoOpen(checks: Checks | null, dismissed: boolean): boolean {
  return !!checks && checks.firstRun && !dismissed;
}

/** The model step may be passed once chat has a provider to ask; nothing else gates. */
export function modelStepOk(checks: Checks | null): boolean {
  return !!checks && checks.chain.length > 0;
}

/**
 * Whether to offer "Use this provider for chat". Always for a stored key that
 * chat never asks; for a fallback only once it was just saved or tested. Never
 * after a failed test.
 */
export function offerPrimary(
  checks: Checks,
  provider: string,
  saved: { ok: boolean } | null,
  tested: { ok: boolean } | null,
): boolean {
  const chosen = checks.choices.find((c) => c.id === provider);
  if (!chosen?.hasKey || checks.chain[0] === provider || tested?.ok === false) return false;
  return !checks.chain.includes(provider) || saved?.ok === true || tested?.ok === true;
}

export interface Advice {
  what: string;
  cause: string;
  fix: string;
}

export function modelAdvice(checks: Checks | null): Advice | null {
  if (!checks) return null;
  if (checks.providerError) {
    return {
      what: "Kraveil could not read the model providers.",
      cause: "The server failed while listing them.",
      fix: "Run `kraveil doctor` in a terminal, then press Retry.",
    };
  }
  if (checks.chain.length > 0) return null;
  if (checks.usable.length > 0) {
    return {
      what: "Chat does not use any provider that is set up.",
      cause: `Set up but not in the chat chain: ${checks.usable.join(", ")}.`,
      fix: "Pick a provider below, save its key if needed, then press \"Use … for chat\".",
    };
  }
  return {
    what: "No model provider is set up yet.",
    cause: "There is no API key and no signed-in Cline.",
    fix: "Add a key for one provider (Gemini is the quickest), or run `cline auth`, then press Retry.",
  };
}

/** One advice block per missing capability, with the exact install command. */
export function desktopAdvice(checks: Checks | null): Advice[] {
  if (!checks) return [];
  if (checks.desktopError) {
    return [{
      what: "The desktop could not be checked.",
      cause: "The server failed while detecting the compositor and tools.",
      fix: "Run `kraveil doctor` in a terminal.",
    }];
  }
  return checks.missing.map((m) => ({
    what: `${m.capability} is not available.`,
    cause: `Needs ${m.tool}.`,
    fix: m.hint,
  }));
}

/** Microphone failures from `getUserMedia`, in plain words. */
export function micFailure(name: string, secure: boolean): Advice {
  if (!secure) {
    return {
      what: "The browser will not open the microphone on this address.",
      cause: "Browsers only allow it on localhost or https, and this page is plain http on a network address.",
      fix: "Open Kraveil as http://127.0.0.1:8787 on this computer, or skip this step: voice from your phone does not use the browser.",
    };
  }
  switch (name) {
    case "NotAllowedError":
    case "SecurityError":
      return {
        what: "Microphone access was blocked.",
        cause: "The browser permission for this page is set to block.",
        fix: "Allow the microphone in the address-bar site settings, then press Retry.",
      };
    case "NotFoundError":
    case "OverconstrainedError":
      return {
        what: "No microphone was found.",
        cause: "No input device is connected or the system has muted it.",
        fix: "Plug in or enable a microphone, then press Retry.",
      };
    case "NotReadableError":
    case "AbortError":
      return {
        what: "The microphone could not be opened.",
        cause: "Another program is probably using it.",
        fix: "Close other apps that record audio, then press Retry.",
      };
    default:
      return {
        what: "The microphone test failed.",
        cause: name ? `The browser reported ${name}.` : "The browser gave no reason.",
        fix: "Press Retry, or skip this step.",
      };
  }
}

/** Loudness 0..1 from byte time-domain samples (128 is silence). */
export function micLevel(samples: ArrayLike<number>): number {
  if (!samples.length) return 0;
  let sum = 0;
  for (let i = 0; i < samples.length; i += 1) {
    const centred = (samples[i] - 128) / 128;
    sum += centred * centred;
  }
  // Speech sits well below full scale; scale so ordinary talking fills most of the bar.
  return Math.min(1, Math.sqrt(sum / samples.length) * 3);
}

/** Heard something clearly above the noise floor at least once. */
export const HEARD_LEVEL = 0.08;

/** The "Done" page: one honest line per step. */
export function summary(
  checks: Checks | null,
  mic: "ok" | "skipped" | "failed" | "untested",
  phoneSkipped: boolean,
): { label: string; state: "ok" | "warn" | "skipped"; text: string }[] {
  const model = modelStepOk(checks);
  return [
    {
      label: "Model",
      state: model ? "ok" : "warn",
      text: model ? `Ready: ${checks!.chain.join(", ")}` : "No provider yet. Kraveil cannot answer until you add one.",
    },
    {
      label: "Microphone",
      state: mic === "ok" ? "ok" : mic === "failed" ? "warn" : "skipped",
      text: mic === "ok" ? "Heard you." : mic === "failed" ? "Not working yet." : "Skipped.",
    },
    {
      label: "Desktop",
      state: checks && checks.missing.length === 0 && !checks.desktopError ? "ok" : "warn",
      text: !checks || checks.desktopError ? "Could not be checked."
        : checks.missing.length === 0 ? "All capabilities present."
        : `Missing: ${checks.missing.map((m) => m.capability).join(", ")}.`,
    },
    {
      label: "Android",
      state: checks && checks.phones > 0 ? "ok" : "skipped",
      text: checks && checks.phones > 0 ? `${checks.phones} phone(s) paired.` : phoneSkipped ? "Skipped." : "Not paired.",
    },
  ];
}

export interface TestResult {
  ok: boolean;
  category: string;
  message: string;
}

/** The server's answer to Test, or a plain failure when it was not an answer. */
export function parseTest(raw: unknown, error = ""): TestResult {
  if (error) {
    return { ok: false, category: "client", message: `Could not run the test: ${error}. Press Test again.` };
  }
  const r = obj(raw);
  if (typeof r.ok !== "boolean" || typeof r.message !== "string") {
    return { ok: false, category: "client", message: "The server did not answer the test. Press Test again." };
  }
  return { ok: r.ok, category: str(r.category, 30), message: str(r.message, 300) };
}

/** What to say after Save. Never repeats the key; only "saved". */
export function saveNote(raw: unknown, error = ""): { ok: boolean; message: string } {
  if (error) return { ok: false, message: error };
  const r = obj(raw);
  if (r.saved !== true) return { ok: false, message: "The server did not confirm the save. Press Save again." };
  return r.shadowed === true
    ? {
        ok: true,
        message:
          "Saved ✓ — but an environment variable for this provider overrides it, so Test uses that key. Unset the variable (and restart Kraveil) to use the saved one.",
      }
    : { ok: true, message: "Saved ✓" };
}
