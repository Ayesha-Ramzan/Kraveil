"use client";

/**
 * Runs Kraveil was stopped in the middle of (engine #6), inside the activity
 * view. Each one says what finished, where it stopped and what MAY already have
 * happened, and offers one explicit Retry.
 *
 * Retry is only ever a click: nothing here retries on load or on a timer. The
 * button cannot double-submit (a ref latch, not just disabled state) and the
 * request has a deadline, so a lost reply ends in an honest "check the list"
 * rather than a button stuck on "Starting…".
 */

import { useRef, useState } from "react";

import { clockTime } from "@/lib/format";
import {
  interruptedRuns,
  retryOutcome,
  RETRY_PROMISE,
  runSummary,
  stepLabel,
  type Run,
} from "@/lib/runs";
import { api } from "@/lib/session";
import { useResource } from "@/lib/useApi";
import { Button, Panel } from "./ui";

const RETRY_DEADLINE_MS = 15_000;

function StepList({ title, tone, steps, empty }: {
  title: string;
  tone: string;
  steps: string[];
  empty: string;
}) {
  return (
    <div className="min-w-0">
      <p className="text-[length:var(--text-xs)] font-medium" style={{ color: tone }}>{title}</p>
      {steps.length === 0 ? (
        <p className="text-[length:var(--text-xs)] text-[var(--text-faint)]">{empty}</p>
      ) : (
        <ul className="font-[family-name:var(--font-mono)] text-[length:var(--text-xs)] text-[var(--text-muted)]">
          {steps.map((s, i) => (
            <li key={i} className="break-words">{s}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

function RunCard({ run, onChanged }: { run: Run; onChanged: () => void }) {
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ ok: boolean; message: string } | null>(null);
  const latch = useRef(false);
  const rec = run.recovery;

  const retry = async () => {
    if (latch.current) return;           // a second click while one is in flight
    latch.current = true;
    setBusy(true);
    setNote(null);
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), RETRY_DEADLINE_MS);
    try {
      const res = await api<{ started?: boolean; can_confirm?: boolean }>(
        `/api/runs/${encodeURIComponent(run.id)}/retry`,
        { method: "POST", signal: ctl.signal },
      );
      setNote(retryOutcome(res, ""));
    } catch (exc) {
      const aborted = exc instanceof DOMException && exc.name === "AbortError";
      setNote(retryOutcome(null, aborted
        ? "No answer from the server. Check the list before trying again."
        : exc instanceof Error ? exc.message : String(exc)));
    } finally {
      clearTimeout(timer);
      latch.current = false;
      setBusy(false);
      onChanged();                       // the list shows the real state either way
    }
  };

  const refused = run.retriedBy
    ? "This interruption was already retried."
    : rec.retryRefused ? rec.retryRefused[0].toUpperCase() + rec.retryRefused.slice(1) + "." : "";

  return (
    <li className="border-b border-[var(--border)] p-4 last:border-b-0">
      <div className="flex flex-wrap items-baseline gap-2">
        <span className="rounded-[var(--radius-full)] border px-2 py-0.5 text-[length:var(--text-xs)]"
          style={{ borderColor: "var(--moderate)", color: "var(--moderate)" }}>
          Interrupted
        </span>
        <span className="text-[length:var(--text-xs)] text-[var(--text-faint)]">
          {run.created ? clockTime(new Date(run.created * 1000).toISOString()) : ""}
        </span>
      </div>
      <p className="mt-1 break-words text-[length:var(--text-sm)] text-[var(--text)]">{run.text}</p>
      <p className="mb-3 text-[length:var(--text-xs)] text-[var(--text-muted)]">{runSummary(run)}</p>

      {!rec.tracked ? (
        <p className="mb-3 text-[length:var(--text-xs)] text-[var(--moderate)]">
          This run was recorded before step tracking existed. Anything it was asked to do may
          already have happened.
        </p>
      ) : (
        <div className="mb-3 grid gap-3 sm:grid-cols-3">
          <StepList title="Done" tone="var(--text-muted)" empty="No step had finished."
            steps={rec.completed.map(stepLabel)} />
          <StepList title="Stopped at" tone="var(--text)" empty="Nothing was in progress."
            steps={rec.stoppedAt ? [stepLabel(rec.stoppedAt)] : []} />
          <StepList title="May have already happened" tone="var(--moderate)"
            empty="Nothing risky was in progress."
            steps={rec.unknown ? [stepLabel(rec.unknown)] : []} />
        </div>
      )}

      {rec.canRetry && !run.retriedBy ? (
        <div className="flex flex-col gap-1.5">
          <div>
            <Button onClick={() => void retry()} disabled={busy} variant="primary">
              {busy ? "Starting…" : "Retry safely"}
            </Button>
          </div>
          <p className="text-[length:var(--text-xs)] text-[var(--text-faint)]">{RETRY_PROMISE}</p>
        </div>
      ) : (
        <p className="text-[length:var(--text-xs)] text-[var(--text-faint)]">
          Retry unavailable: {refused || "not possible for this run."}
        </p>
      )}
      {note && (
        <p role="status" className="mt-2 text-[length:var(--text-xs)]"
          style={{ color: note.ok ? "var(--text-muted)" : "var(--critical)" }}>
          {note.message}
        </p>
      )}
    </li>
  );
}

/** Renders nothing when no run was interrupted: the common case stays quiet. */
export function InterruptedRuns() {
  // Read-only; a failed read hides the panel (the audit log below still works).
  const { data, reload } = useResource<{ runs: unknown }>("/api/runs");
  const runs = interruptedRuns(data?.runs);

  if (runs.length === 0) return null;
  return (
    <Panel title={`Interrupted runs (${runs.length})`} padded={false} className="max-h-[40vh] shrink-0 overflow-y-auto">
      <ul>
        {runs.map((run) => <RunCard key={run.id} run={run} onChanged={reload} />)}
      </ul>
    </Panel>
  );
}
