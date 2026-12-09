"use client";

/**
 * First-run setup (#10): model, microphone, desktop, optional Android pairing,
 * then a summary. Rendered inside a `Pane`, so focus, Esc and the phone layout
 * come from the shell.
 *
 * Rules this file keeps:
 *  - Every failed check says what failed, the likely cause, the exact fix and
 *    offers Retry (`AdviceBlock`). A failing optional step never blocks Finish.
 *  - Nothing here holds or shows an API key.
 *  - Every wait has a deadline: the checks read, and the browser's microphone
 *    prompt, so a lost response cannot wedge a step.
 *  - The microphone test only reads a level meter. No audio is recorded,
 *    stored or sent anywhere; the tracks are stopped when the step ends.
 */

import { useCallback, useEffect, useRef, useState } from "react";

import {
  desktopAdvice,
  HEARD_LEVEL,
  micFailure,
  micLevel,
  modelAdvice,
  modelStepOk,
  offerPrimary,
  parseChecks,
  parseTest,
  saveNote,
  STEPS,
  summary,
  type Advice,
  type Checks,
  type StepId,
  type TestResult,
} from "@/lib/setup";
import { api } from "@/lib/session";
import { useResource } from "@/lib/useApi";
import { Button, Input, Spinner } from "./ui";
import { PhonesView } from "./PhonesView";

const CHECKS_DEADLINE_MS = 12_000;
const MIC_PROMPT_DEADLINE_MS = 20_000;
const MIC_TEST_MS = 15_000;

function AdviceBlock({ advice, onRetry }: { advice: Advice; onRetry?: () => void }) {
  return (
    <div
      role="alert"
      className="rounded-[var(--radius-md)] border p-3 text-[length:var(--text-sm)]"
      style={{ borderColor: "var(--moderate)", background: "var(--surface-raised)" }}
    >
      <p className="font-medium text-[var(--text)]">{advice.what}</p>
      <p className="text-[var(--text-muted)]">Likely cause: {advice.cause}</p>
      <p className="mt-1 break-words font-[family-name:var(--font-mono)] text-[length:var(--text-xs)] text-[var(--text)]">
        {advice.fix}
      </p>
      {onRetry && (
        <div className="mt-2">
          <Button onClick={onRetry}>Retry</Button>
        </div>
      )}
    </div>
  );
}

type MicState = "idle" | "starting" | "testing" | "ok" | "failed";

/** Level meter from the browser microphone. Nothing is recorded or uploaded. */
function MicStep({
  voice,
  onResult,
}: {
  voice: { sttBackend: string; sttStatus: string; tts: boolean };
  onResult: (r: "ok" | "failed") => void;
}) {
  const [state, setState] = useState<MicState>("idle");
  const [level, setLevel] = useState(0);
  const [advice, setAdvice] = useState<Advice | null>(null);
  const stopRef = useRef<() => void>(() => {});
  const runRef = useRef(0);

  // Leaving the step (or the wizard) always releases the microphone.
  useEffect(() => () => { runRef.current += 1; stopRef.current(); }, []);

  const start = useCallback(async () => {
    stopRef.current();
    const run = ++runRef.current;
    setAdvice(null);
    setLevel(0);
    setState("starting");
    const secure = typeof window !== "undefined" && window.isSecureContext;
    if (!secure || !navigator.mediaDevices?.getUserMedia) {
      setAdvice(micFailure("", false));
      setState("failed");
      onResult("failed");
      return;
    }
    let stream: MediaStream | null = null;
    try {
      // The permission prompt can sit unanswered forever; give up after a while.
      stream = await Promise.race([
        navigator.mediaDevices.getUserMedia({ audio: true }),
        new Promise<never>((_, reject) =>
          setTimeout(() => reject(Object.assign(new Error("no answer"), { name: "PromptTimeout" })), MIC_PROMPT_DEADLINE_MS),
        ),
      ]);
    } catch (exc) {
      if (run !== runRef.current) return;
      const name = exc instanceof Error ? exc.name : "";
      setAdvice(
        name === "PromptTimeout"
          ? { what: "The browser did not answer the microphone request.", cause: "The permission prompt was never answered.", fix: "Answer the prompt (or allow the microphone in site settings), then press Retry." }
          : micFailure(name, true),
      );
      setState("failed");
      onResult("failed");
      return;
    }
    if (run !== runRef.current) {            // cancelled while the prompt was open
      stream.getTracks().forEach((t) => t.stop());
      return;
    }
    const ctx = new AudioContext();
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 512;
    ctx.createMediaStreamSource(stream).connect(analyser);   // not connected to the speakers
    const data = new Uint8Array(analyser.fftSize);
    let raf = 0;
    let heard = false;
    const startedAt = Date.now();
    const stop = () => {
      cancelAnimationFrame(raf);
      stream?.getTracks().forEach((t) => t.stop());
      void ctx.close().catch(() => {});
      stopRef.current = () => {};
    };
    stopRef.current = stop;
    setState("testing");
    const tick = () => {
      if (run !== runRef.current) return;
      analyser.getByteTimeDomainData(data);
      const l = micLevel(data);
      setLevel(l);
      if (l > HEARD_LEVEL && !heard) {
        heard = true;
        stop();
        setState("ok");
        onResult("ok");
        return;
      }
      if (Date.now() - startedAt > MIC_TEST_MS) {
        stop();
        setAdvice({
          what: "The microphone is open but heard nothing.",
          cause: "It may be muted, or the wrong input device is selected.",
          fix: "Unmute it or pick the right input in the system sound settings, speak, then press Retry.",
        });
        setState("failed");
        onResult("failed");
        return;
      }
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
  }, [onResult]);

  return (
    <div className="flex flex-col gap-3">
      <p className="text-[length:var(--text-sm)] text-[var(--text-muted)]">
        Speak a few words. Kraveil only reads the loudness here; nothing is recorded or sent anywhere.
      </p>
      <div
        role="meter"
        aria-label="Microphone level"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(level * 100)}
        className="h-3 w-full overflow-hidden rounded-[var(--radius-full)]"
        style={{ background: "var(--surface-raised)" }}
      >
        <div className="h-full" style={{ width: `${Math.round(level * 100)}%`, background: state === "ok" ? "var(--text)" : "var(--text-muted)", transition: "width 80ms linear" }} />
      </div>
      {state === "ok" && <p role="status" className="text-[length:var(--text-sm)]" style={{ color: "var(--text)" }}>Heard you. The microphone works.</p>}
      {state === "starting" && <Spinner label="Waiting for the browser…" />}
      {state === "testing" && <p className="text-[length:var(--text-sm)] text-[var(--text-muted)]">Listening…</p>}
      {advice && <AdviceBlock advice={advice} onRetry={() => void start()} />}
      {(state === "idle" || state === "ok") && (
        <div><Button onClick={() => void start()} variant={state === "idle" ? "primary" : "default"}>{state === "ok" ? "Test again" : "Test microphone"}</Button></div>
      )}
      <p className="text-[length:var(--text-xs)] text-[var(--text-faint)]">
        On this computer: speech recognition {voice.sttBackend || "not set up"}
        {voice.sttStatus ? ` (${voice.sttStatus})` : ""}; spoken replies {voice.tts ? "available" : "not available"}.
      </p>
    </div>
  );
}

const SAVE_DEADLINE_MS = 15_000;
const TEST_DEADLINE_MS = 40_000;      // the server answers within 30 s, always

/**
 * Pick a provider, paste its key, Save, Test.
 *
 * The key lives in this component's state only until Save answers; it is then
 * cleared and the UI only ever says "Saved ✓". It is never logged, shown again
 * or kept in a URL. Both requests have a deadline and one latch, so a lost
 * reply or a double click cannot wedge the step.
 */
function ModelStep({
  checks,
  advice,
  onRecheck,
}: {
  checks: Checks;
  advice: Advice | null;
  onRecheck: () => void;
}) {
  const [provider, setProvider] = useState(
    () => (checks.choices.find((c) => !c.hasKey) ?? checks.choices[0])?.id ?? "",
  );
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState<"" | "save" | "test" | "primary">("");
  const [primaryError, setPrimaryError] = useState("");
  const [saved, setSaved] = useState<{ ok: boolean; message: string } | null>(null);
  const [tested, setTested] = useState<TestResult | null>(null);
  const latch = useRef(false);
  const chosen = checks.choices.find((c) => c.id === provider);

  const call = async <T,>(path: string, body: unknown, deadline: number): Promise<{ data: T | null; error: string }> => {
    try {
      const data = await api<T>(path, {
        method: "POST",
        body: JSON.stringify(body),
        signal: AbortSignal.timeout(deadline),
      });
      return { data, error: "" };
    } catch (exc) {
      return { data: null, error: exc instanceof Error ? exc.message : String(exc) };
    }
  };

  const makePrimary = async () => {
    if (latch.current) return;
    latch.current = true;
    setBusy("primary");
    setPrimaryError("");
    try {
      const { error } = await call<unknown>("/api/setup/primary", { provider }, SAVE_DEADLINE_MS);
      setPrimaryError(error);
    } finally {
      latch.current = false;
      setBusy("");
      onRecheck();          // also after a lost reply: show what the server has
    }
  };

  const save = async () => {
    if (latch.current || !checks.keyAllowed) return;
    if (!key.trim()) {
      setSaved({ ok: false, message: "Paste the key first." });
      return;
    }
    latch.current = true;
    setBusy("save");
    setTested(null);
    try {
      const { data, error } = await call<unknown>("/api/setup/key", { provider, key }, SAVE_DEADLINE_MS);
      const note = saveNote(data, error);
      setSaved(note);
      if (note.ok) {
        setKey("");                       // the secret does not outlive the request
        onRecheck();
      }
    } finally {
      latch.current = false;
      setBusy("");
    }
  };

  const test = async () => {
    if (latch.current) return;
    latch.current = true;
    setBusy("test");
    try {
      const { data, error } = await call<unknown>("/api/setup/test-provider", { provider }, TEST_DEADLINE_MS);
      const result = parseTest(data, error);
      setTested(result);
      if (result.ok) onRecheck();
    } finally {
      latch.current = false;
      setBusy("");
    }
  };

  return (
    <div className="flex flex-col gap-3">
      <h3 className="text-[length:var(--text-md)] font-semibold">Model provider</h3>
      {modelStepOk(checks) ? (
        <p role="status" className="text-[length:var(--text-sm)]" style={{ color: "var(--text)" }}>
          Ready: {checks.chain.join(", ")}. Chat asks them in this order.
        </p>
      ) : (
        advice && <AdviceBlock advice={advice} onRetry={onRecheck} />
      )}

      {checks.choices.length > 0 && (
        <div className="flex flex-col gap-2">
          <label className="text-[length:var(--text-xs)] text-[var(--text-muted)]" htmlFor="setup-provider">
            Provider
          </label>
          <select
            id="setup-provider"
            value={provider}
            onChange={(e) => { setProvider(e.target.value); setSaved(null); setTested(null); setPrimaryError(""); }}
            className="rounded-[var(--radius-full)] border border-[var(--border-strong)] bg-[var(--surface-sunken)] px-3.5 py-1.5 text-[length:var(--text-sm)] max-sm:min-h-10"
          >
            {checks.choices.map((c) => (
              <option key={c.id} value={c.id}>
                {c.label}{c.hasKey ? " — key set" : ""}
              </option>
            ))}
          </select>
          {checks.keyAllowed ? (
            <Input
              secret
              label="API key"
              value={key}
              onChange={setKey}
              onEnter={() => void save()}
              placeholder={chosen?.hasKey ? "Paste a new key to replace the stored one" : "Paste the API key"}
              mono
              className="w-full"
            />
          ) : (
            // The server refuses this page (clear-text network or a paired phone);
            // the field is not even drawn, and the owner can carry on.
            <AdviceBlock
              advice={{
                what: "A key cannot be entered on this page.",
                cause: checks.keyBlockReason || "This page is not allowed to send a key.",
                fix: "Open Kraveil as http://127.0.0.1:8787 on this computer, or add the key to api_keys.json. You can continue without it.",
              }}
            />
          )}
          <div className="flex flex-wrap items-center gap-2">
            {checks.keyAllowed && (
              <Button onClick={() => void save()} disabled={busy !== ""} variant="primary">
                {busy === "save" ? "Saving…" : "Save key"}
              </Button>
            )}
            <Button onClick={() => void test()} disabled={busy !== "" || !chosen?.hasKey}>
              {busy === "test" ? "Testing…" : "Test"}
            </Button>
          </div>
          {saved && (
            <p role="status" className="text-[length:var(--text-xs)]" style={{ color: saved.ok ? "var(--text)" : "var(--critical)" }}>
              {saved.message}
            </p>
          )}
          {tested && (
            <p role="status" className="text-[length:var(--text-sm)]" style={{ color: tested.ok ? "var(--text)" : "var(--moderate)" }}>
              {tested.ok ? "✓ " : ""}{tested.message}
            </p>
          )}
          {offerPrimary(checks, provider, saved, tested) && (
            <div className="flex flex-col items-start gap-1.5">
              <p className="text-[length:var(--text-sm)]" style={{ color: "var(--moderate)" }}>
                {checks.chain.includes(provider)
                  ? `${chosen?.label} is only a fallback for chat.`
                  : `Chat does not use ${chosen?.label} yet.`}
              </p>
              <Button onClick={() => void makePrimary()} disabled={busy !== ""} variant="primary">
                {busy === "primary" ? "Switching…" : `Use ${chosen?.label} for chat`}
              </Button>
            </div>
          )}
          {primaryError && (
            <p role="alert" className="text-[length:var(--text-xs)]" style={{ color: "var(--critical)" }}>
              {primaryError}
            </p>
          )}
          <p className="text-[length:var(--text-xs)] text-[var(--text-faint)]">
            The key is stored on this computer only (mode 0600) and is never shown again. Test makes one tiny request to the provider.
          </p>
        </div>
      )}
    </div>
  );
}

export function SetupWizard({ onFinish }: { onFinish: () => void }) {
  const checks = useResource<unknown>("/api/setup/checks", 0, CHECKS_DEADLINE_MS);
  const [step, setStep] = useState<StepId>("model");
  const [mic, setMic] = useState<"ok" | "skipped" | "failed" | "untested">("untested");
  const [phoneSkipped, setPhoneSkipped] = useState(false);
  const parsed = checks.data ? parseChecks(checks.data) : null;
  const index = STEPS.findIndex((s) => s.id === step);
  const next = () => setStep(STEPS[Math.min(index + 1, STEPS.length - 1)].id);
  const back = () => setStep(STEPS[Math.max(index - 1, 0)].id);
  const recheck = () => checks.reload();

  const readFailed = !!checks.error && !parsed;
  const model = modelAdvice(parsed);
  const desktop = desktopAdvice(parsed);

  return (
    <div className="flex h-full min-h-0 flex-col gap-3">
      <ol className="flex shrink-0 flex-wrap gap-1.5" aria-label="Setup steps">
        {STEPS.map((s, i) => (
          <li
            key={s.id}
            aria-current={s.id === step ? "step" : undefined}
            className="rounded-[var(--radius-full)] border px-2.5 py-1 text-[length:var(--text-xs)]"
            style={{
              borderColor: s.id === step ? "var(--accent)" : "var(--border)",
              color: s.id === step ? "var(--accent)" : "var(--text-faint)",
            }}
          >
            {i + 1}. {s.label}
          </li>
        ))}
      </ol>

      <div className="min-h-0 flex-1 overflow-y-auto pb-4">
        {readFailed ? (
          <AdviceBlock
            advice={{
              what: "The setup checks could not be read.",
              cause: `The server did not answer in time (${checks.error}).`,
              fix: "Make sure `kraveil serve` is running, then press Retry. You can also skip setup and use Kraveil as it is.",
            }}
            onRetry={recheck}
          />
        ) : checks.loading && !parsed ? (
          <Spinner label="Checking this computer…" />
        ) : step === "model" ? (
          parsed && <ModelStep checks={parsed} advice={model} onRecheck={recheck} />
        ) : step === "mic" ? (
          <div className="flex flex-col gap-3">
            <h3 className="text-[length:var(--text-md)] font-semibold">Microphone</h3>
            <MicStep voice={parsed ?? { sttBackend: "", sttStatus: "", tts: false }} onResult={setMic} />
          </div>
        ) : step === "desktop" ? (
          <div className="flex flex-col gap-3">
            <h3 className="text-[length:var(--text-md)] font-semibold">Desktop</h3>
            {parsed?.desktopSummary && <p className="text-[length:var(--text-xs)] text-[var(--text-faint)]">{parsed.desktopSummary}</p>}
            {desktop.length === 0 ? (
              <p role="status" className="text-[length:var(--text-sm)]" style={{ color: "var(--text)" }}>
                Windows, screenshots, typing and clipboard are all available.
              </p>
            ) : (
              desktop.map((a, i) => <AdviceBlock key={i} advice={a} onRetry={i === 0 ? recheck : undefined} />)
            )}
          </div>
        ) : step === "phone" ? (
          <div className="flex flex-col gap-3">
            <h3 className="text-[length:var(--text-md)] font-semibold">Pair the Android app (optional)</h3>
            <PhonesView />
          </div>
        ) : (
          <div className="flex flex-col gap-3">
            <h3 className="text-[length:var(--text-md)] font-semibold">All set</h3>
            <ul className="flex flex-col gap-1.5">
              {summary(parsed, mic, phoneSkipped).map((row) => (
                <li key={row.label} className="flex flex-wrap gap-2 text-[length:var(--text-sm)]">
                  <span className="w-24 shrink-0 font-medium">{row.label}</span>
                  <span style={{ color: row.state === "ok" ? "var(--text)" : row.state === "warn" ? "var(--moderate)" : "var(--text-faint)" }}>{row.text}</span>
                </li>
              ))}
            </ul>
            <p className="text-[length:var(--text-xs)] text-[var(--text-faint)]">
              You can run this again any time from Settings.
            </p>
          </div>
        )}
      </div>

      <div className="flex shrink-0 flex-wrap items-center gap-2 border-t border-[var(--border)] pt-3">
        {index > 0 && step !== "done" && <Button variant="ghost" onClick={back}>Back</Button>}
        <span className="flex-1" />
        {step === "model" && (
          <>
            <Button variant="ghost" onClick={onFinish}>Skip setup</Button>
            <Button variant="primary" onClick={next} disabled={!modelStepOk(parsed)}>Next</Button>
          </>
        )}
        {(step === "mic" || step === "desktop" || step === "phone") && (
          <>
            <Button
              variant="ghost"
              onClick={() => {
                if (step === "mic" && mic === "untested") setMic("skipped");
                if (step === "phone") setPhoneSkipped(true);
                next();
              }}
            >
              Skip
            </Button>
            <Button variant="primary" onClick={next}>Next</Button>
          </>
        )}
        {step === "done" && <Button variant="primary" onClick={onFinish}>Finish</Button>}
      </div>
    </div>
  );
}
