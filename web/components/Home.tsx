"use client";

/**
 * The v3 home: left column (hero + switch + audio), centre portrait, right
 * column (NOW, LAST REPORT, then TRY ASKING or the live conversation).
 *
 * The conversation is NOT dropped for the picture: once there is a turn, the
 * transcript takes TRY ASKING's place under the two cards and the column
 * widens. On a phone everything stacks in one scrolling column (portrait,
 * hero, cards, transcript), and the command deck stays fixed at the bottom.
 *
 * Nothing here owns state: the agent model, the Console slots and the open
 * handlers all come from the page, so moving a block cannot change what it does.
 */

import type { ReactNode } from "react";

import type { AgentsModel } from "@/lib/agents";
import { ORCHESTRATOR } from "@/lib/agents";
import { lastReporter, nowLine } from "@/lib/portrait";
import { StatePill } from "./agentVisual";
import type { ConsoleSlots } from "./Console";
import { Portrait } from "./Portrait";

function Card({ label, aside, children }: { label: string; aside?: ReactNode; children: ReactNode }) {
  return (
    <div role="group" aria-label={label} className="glass-card min-w-0 rounded-[var(--radius-lg)] px-4 py-3">
      <div className="flex items-center justify-between gap-2">
        <span className="eyebrow font-[family-name:var(--font-mono)] font-bold">{label}</span>
        {aside}
      </div>
      {children}
    </div>
  );
}

export function Home({
  model,
  voiceThinking,
  slots,
  onOpenAgent,
  onReview,
}: {
  model: AgentsModel;
  voiceThinking: boolean;
  slots: ConsoleSlots;
  onOpenAgent: (name: string) => void;
  onReview: () => void;
}) {
  const subs = model.order.filter((n) => n !== ORCHESTRATOR).map((n) => model.agents[n]);
  const core0 = model.agents[ORCHESTRATOR];
  const core = voiceThinking && core0.state === "idle" ? { ...core0, state: "thinking" as const } : core0;
  const report = lastReporter(subs);

  return (
    <div
      className={
        "home mx-auto grid h-full min-h-0 w-full max-w-3xl grid-cols-1 gap-x-8 gap-y-4 overflow-y-auto px-4 pb-4 pt-3 sm:px-8 xl:max-w-none " +
        // Wide: three independent columns. The right one widens when a
        // transcript needs the room.
        "xl:overflow-hidden " +
        (slots.hasTurns
          ? "xl:grid-cols-[minmax(17rem,20rem)_minmax(0,1fr)_minmax(24rem,30rem)]"
          : "xl:grid-cols-[minmax(15rem,21rem)_minmax(0,1fr)_minmax(16rem,21rem)]")
      }
    >
      {/* Portrait first in the DOM on a phone (it is the point of the page),
          second column on a wide screen. */}
      <div
        className="order-1 h-[calc(100vw-2rem+6.5rem)] max-h-[38rem] sm:h-[36rem] xl:order-2 xl:h-full xl:max-h-none"
        data-region="portrait"
      >
        <Portrait model={model} voiceThinking={voiceThinking} onOpenAgent={onOpenAgent} onReview={onReview} />
      </div>

      {/* xl:p-2 / -m-2: the scroll box would otherwise clip the cards' shadows. */}
      <div className="order-2 flex xl:min-h-0 min-w-0 flex-col gap-4 xl:order-1 xl:-m-2 xl:overflow-y-auto xl:p-2" data-region="left">
        {slots.hero}
        {slots.tray}
      </div>

      <div className="order-3 flex xl:min-h-0 min-w-0 flex-col gap-3 xl:-m-2 xl:overflow-hidden xl:p-2" data-region="right">
        <Card label="Now" aside={<StatePill state={core.state} compact />}>
          <p className="mt-1.5 line-clamp-2 text-[length:var(--text-base)] font-semibold text-[var(--text-strong)]">
            {nowLine(core)}
          </p>
        </Card>
        <Card
          label="Last report"
          aside={
            report?.report ? (
              <span
                className="truncate text-[length:var(--text-xs)] font-semibold uppercase text-[var(--text-muted)]"
                style={{ letterSpacing: "var(--tracking-label)" }}
              >
                {report.name} · {report.report.outcome}
              </span>
            ) : undefined
          }
        >
          <p className="mt-1.5 line-clamp-2 text-[length:var(--text-sm)] text-[var(--text-muted)]">
            {report?.report ? report.report.summary : "No sub-agent has reported yet."}
          </p>
        </Card>
        {slots.hasTurns ? (
          // The conversation: scrolls inside the column on a wide screen, in the
          // page on a phone (where the column itself scrolls).
          <div className="min-h-0 flex-1 xl:overflow-hidden" data-region="stream">
            {slots.stream}
          </div>
        ) : (
          slots.suggestions
        )}
      </div>
    </div>
  );
}
