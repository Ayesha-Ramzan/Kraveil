"use client";

/**
 * Wake by sound (#21): Double Clap and Finger Snap, a sensitivity slider and
 * Start/Stop for the listener, in Settings.
 *
 * Rules this file keeps:
 *  - Everything starts OFF; turning a trigger on never starts the listener, only
 *    the Start button does (and only the owner's browser can press it).
 *  - A wake only starts listening. Nothing here can run a command.
 *  - Every request has a deadline and one latch, and the panel re-reads the
 *    server afterwards, so a lost reply cannot leave a toggle stuck.
 *  - The state shown is the server's, never an optimistic guess.
 */

import { useEffect, useRef, useState } from "react";

import { api } from "@/lib/session";
import { useResource } from "@/lib/useApi";
import {
  anyTrigger,
  canStart,
  canStop,
  DEFAULT_SENSITIVITY,
  parseWake,
  readOnlyReason,
  sensitivityWord,
  statusLine,
} from "@/lib/wake";
import { Button, Panel } from "./ui";

const READ_DEADLINE_MS = 12_000;
const WRITE_DEADLINE_MS = 15_000;
const POLL_MS = 5_000;

function Toggle({
  label,
  hint,
  on,
  disabled,
  onChange,
}: {
  label: string;
  hint: string;
  on: boolean;
  disabled: boolean;
  onChange: (next: boolean) => void;
}) {
  return (
    <div className="flex items-start gap-3">
      {/* A real switch button, not a 20px checkbox: the whole control is a
          40px-tall target on a phone. */}
      <button
        type="button"
        role="switch"
        aria-checked={on}
        aria-label={label}
        disabled={disabled}
        onClick={() => onChange(!on)}
        className="flex min-h-10 min-w-12 shrink-0 items-center justify-center disabled:cursor-not-allowed disabled:opacity-40"
      >
        <span
          aria-hidden
          className="relative block h-6 w-11 rounded-[var(--radius-full)] border"
          style={{
            borderColor: on ? "var(--accent)" : "var(--border-strong)",
            background: on ? "var(--accent-dim)" : "var(--surface-sunken)",
            transition: "all var(--motion-fast) var(--ease)",
          }}
        >
          <span
            className="absolute top-0.5 block h-4 w-4 rounded-full"
            style={{
              left: on ? "calc(100% - 1.25rem)" : "0.125rem",
              background: on ? "var(--accent)" : "var(--text-muted)",
              transition: "left var(--motion-fast) var(--ease)",
            }}
          />
        </span>
      </button>
      <span className="min-w-0 pt-2">
        <span className="block text-[length:var(--text-sm)] text-[var(--text)]">{label}</span>
        <span className="block text-[length:var(--text-xs)] text-[var(--text-faint)]">{hint}</span>
      </span>
    </div>
  );
}

export function WakePanel() {
  const { data, error, reload } = useResource<unknown>("/api/wake", POLL_MS, READ_DEADLINE_MS);
  const view = data ? parseWake(data) : null;
  const [busy, setBusy] = useState("");
  const [problem, setProblem] = useState("");
  const [draft, setDraft] = useState<number | null>(null);
  const latch = useRef(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  // A pending slider commit must not fire after the panel is gone.
  useEffect(() => () => { if (timer.current) clearTimeout(timer.current); }, []);

  /** One write at a time; whatever happens the panel re-reads the server. */
  const write = async (what: string, run: () => Promise<unknown>, after?: () => void) => {
    if (latch.current) return;
    latch.current = true;
    setBusy(what);
    setProblem("");
    try {
      await run();
    } catch (exc) {
      const timedOut = exc instanceof DOMException && (exc.name === "TimeoutError" || exc.name === "AbortError");
      setProblem(
        timedOut
          ? "No answer from the server. The change may not have been saved; the state above is what the server reports."
          : exc instanceof Error ? exc.message : String(exc),
      );
    } finally {
      latch.current = false;
      setBusy("");
      after?.();
      reload();
    }
  };

  /** Save the slider shortly after the LAST change, so dragging or stepping with
   *  the keyboard is one write, and the slider keeps focus while it saves. If
   *  another write is still in flight, try again shortly instead of dropping it. */
  const commitSensitivity = (value: number) => {
    if (latch.current) {
      timer.current = setTimeout(() => commitSensitivity(value), 400);
      return;
    }
    void write(
      "sensitivity",
      () => post("/api/settings", { voice: { wake_triggers: { sensitivity: value } } }),
      () => setDraft((d) => (d === value ? null : d)),   // a newer drag stays on screen
    );
  };

  const slide = (value: number) => {
    setDraft(value);
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => commitSensitivity(value), 600);
  };

  const post = (path: string, body: unknown) =>
    api<unknown>(path, {
      method: "POST",
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(WRITE_DEADLINE_MS),
    });

  const setting = (patch: Record<string, unknown>) => () =>
    post("/api/settings", { voice: { wake_triggers: patch } });

  const readOnly = readOnlyReason(view);
  const controls = !!view && view.canControl && busy === "";

  return (
    <Panel title="Wake by sound">
      <div className="flex flex-col gap-4">
        <p className="text-[length:var(--text-sm)] text-[var(--text-muted)]">
          Two quick claps or a finger snap start voice listening, like pressing the voice button.
          They only start listening: what you say next goes through the usual approvals.
        </p>

        {!view ? (
          <p className="text-[length:var(--text-sm)] text-[var(--text-muted)]">
            {error ? `Could not read the wake status: ${error}` : "Reading the wake status…"}
          </p>
        ) : (
          <>
            <div className="flex flex-col gap-3">
              <Toggle
                label="Double clap"
                hint="Two claps in quick succession."
                on={view.doubleClap}
                disabled={!controls}
                onChange={(next) => void write("trigger", setting({ double_clap: next }))}
              />
              <Toggle
                label="Finger snap"
                hint="One sharp snap."
                on={view.fingerSnap}
                disabled={!controls}
                onChange={(next) => void write("trigger", setting({ finger_snap: next }))}
              />
            </div>

            <div className="flex flex-col gap-1">
              <label htmlFor="wake-sensitivity" className="text-[length:var(--text-sm)] text-[var(--text)]">
                Sensitivity: {sensitivityWord(draft ?? view.sensitivity)} ({(draft ?? view.sensitivity).toFixed(2)})
              </label>
              <input
                id="wake-sensitivity"
                type="range"
                min={0}
                max={1}
                step={0.05}
                value={draft ?? view.sensitivity}
                // Enabled while its own save runs (so keyboard focus survives);
                // disabled only for the owner-only rule or another control's write.
                disabled={!view.canControl || (busy !== "" && busy !== "sensitivity")}
                onChange={(e) => slide(Number(e.target.value))}
                className="w-full accent-[var(--accent)] max-sm:min-h-10"
              />
              <div className="relative h-4 text-[length:var(--text-xs)] text-[var(--text-faint)]">
                <span className="absolute left-0">lower</span>
                <span
                  className="absolute -translate-x-1/2"
                  style={{ left: `${DEFAULT_SENSITIVITY * 100}%` }}
                  title="Default"
                >
                  ▲ default
                </span>
                <span className="absolute right-0">higher</span>
              </div>
              <p className="text-[length:var(--text-xs)] text-[var(--text-faint)]">
                Higher = wakes more easily (and may wake on other sounds).
              </p>
            </div>

            <div className="flex flex-col gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <Button
                  variant="primary"
                  onClick={() => void write("start", () => post("/api/wake", { action: "start" }))}
                  disabled={!controls || !canStart(view)}
                  title={anyTrigger(view) ? "" : "Turn on Double clap or Finger snap first"}
                >
                  {busy === "start" ? "Starting…" : "Start listening"}
                </Button>
                <Button
                  onClick={() => void write("stop", () => post("/api/wake", { action: "stop" }))}
                  disabled={!controls || !canStop(view)}
                >
                  {busy === "stop" ? "Stopping…" : "Stop"}
                </Button>
              </div>
              {!anyTrigger(view) && !view.running && (
                <p className="text-[length:var(--text-xs)] text-[var(--text-faint)]">
                  Turn on a trigger above to enable Start.
                </p>
              )}
              <p role="status" className="text-[length:var(--text-sm)] text-[var(--text)]">
                {statusLine(view)}
              </p>
            </div>

            {readOnly && (
              <p className="text-[length:var(--text-xs)] text-[var(--moderate)]">{readOnly}</p>
            )}
          </>
        )}

        {problem && (
          <p role="alert" className="text-[length:var(--text-xs)]" style={{ color: "var(--critical)" }}>
            {problem}
          </p>
        )}

        <p className="text-[length:var(--text-xs)] text-[var(--text-faint)]">
          Listens on this computer&apos;s microphone (through the server), not your browser&apos;s.
          Sound is analysed on this computer and thrown away: nothing is saved or uploaded.
          It stays off until you press Start, and it pauses while a voice session or Kraveil&apos;s
          own voice is active.
        </p>
      </div>
    </Panel>
  );
}
