/**
 * Interrupted runs (engine #6, web #7): parsing the server's rows defensively
 * and the plain wording of what a run did before Kraveil stopped.
 *
 * The server owns what "interrupted" and "can retry" mean (`runtime.recovery`);
 * nothing here re-derives them. Wording is deliberately cautious: the unknown
 * step is "may have already happened", never "failed".
 */

export interface RunStep {
  name: string;
  args: string;
  agent: string;
}

export interface Recovery {
  tracked: boolean;
  completed: RunStep[];
  stoppedAt: RunStep | null;
  unknown: RunStep | null;
  canRetry: boolean;
  retryRefused: string;
}

export interface Run {
  id: string;
  status: string;
  text: string;
  created: number;
  interrupted: boolean;
  error: string;
  retriedBy: string;
  recovery: Recovery;
}

/** The promise the Retry button makes; the engine really does all of this. */
export const RETRY_PROMISE =
  "Starts a new run. It will check the real state first and ask again for anything risky.";

const str = (v: unknown, max: number): string => (typeof v === "string" ? v.slice(0, max) : "");

function step(raw: unknown): RunStep | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const name = str(r.name, 80);
  if (!name) return null;
  const args = typeof r.args === "string" ? r.args : r.args == null ? "" : JSON.stringify(r.args);
  return { name, args: args.slice(0, 200), agent: str(r.agent, 60) };
}

export function parseRun(raw: unknown): Run | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const id = str(r.id, 40);
  if (!id) return null;
  const rec = (r.recovery && typeof r.recovery === "object" ? r.recovery : {}) as Record<string, unknown>;
  const steps = (v: unknown) => (Array.isArray(v) ? v.map(step).filter((s): s is RunStep => !!s) : []);
  return {
    id,
    status: str(r.status, 30),
    text: str(r.text, 400),
    created: typeof r.created === "number" ? r.created : 0,
    interrupted: r.interrupted === true,
    error: str(r.error, 300),
    retriedBy: str(r.retried_by, 40),
    recovery: {
      tracked: rec.tracked === true,
      completed: steps(rec.completed),
      stoppedAt: step(rec.stopped_at),
      unknown: step(rec.unknown),
      // Anything but an explicit true is "no": a malformed row never offers Retry.
      canRetry: rec.can_retry === true,
      retryRefused: str(rec.retry_refused, 200),
    },
  };
}

/** Interrupted runs first (newest first); ordinary failures are not listed here. */
export function interruptedRuns(rows: unknown): Run[] {
  const list = Array.isArray(rows) ? rows : [];
  return list
    .map(parseRun)
    .filter((r): r is Run => !!r && r.interrupted)
    .sort((a, b) => b.created - a.created);
}

export function stepLabel(s: RunStep): string {
  return s.args ? `${s.name}(${s.args})` : `${s.name}()`;
}

/** One-line state for the list. */
export function runSummary(run: Run): string {
  const rec = run.recovery;
  if (run.retriedBy) return "Interrupted · already retried";
  if (!rec.tracked) return "Interrupted · no record of what it did";
  if (rec.unknown) return `Interrupted · "${rec.unknown.name}" may have already happened`;
  return "Interrupted · nothing risky was in progress";
}

/** The reply to a retry click, whatever the transport did. */
export type RetryOutcome =
  | { ok: true; message: string }
  | { ok: false; message: string };

export function retryOutcome(result: { started?: unknown; can_confirm?: unknown } | null, error: string): RetryOutcome {
  if (error) return { ok: false, message: error };
  if (result && result.started === true) {
    return {
      ok: true,
      message:
        result.can_confirm === false
          ? "Started. No browser is attached, so anything that needs approval will be declined."
          : "Started. Watch the chat: anything risky will ask you first.",
    };
  }
  return { ok: false, message: "The server did not confirm the retry. Check the list before trying again." };
}
