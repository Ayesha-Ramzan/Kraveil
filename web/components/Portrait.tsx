"use client";

/**
 * The Orchestrator portrait (v3 home): the character inside concentric red
 * rings, the chest core with its "ORCHESTRATOR · state" pill, and the sub-agents
 * as round nodes on the lower ring, joined to the core by dashed connectors.
 *
 * Everything that must move later is its own element, not baked into the
 * picture: each ring, thick arc and connector is a separate SVG path carrying a
 * `data-*` name and a `stroke-dasharray`, so part 2 only animates
 * `stroke-dashoffset`. This file is static; the only motion is the existing
 * agent-state ring, which the global reduced-motion rule already stops.
 *
 * Live data, no mock: states, tools, tasks and reports come from `AgentsModel`
 * exactly as in v2. Every node is a real button (Tab / arrows), has an ARIA
 * label with the state in words, and opens the agent detail pane. A waiting
 * agent shows a `!` that jumps to its confirmation, so a pending approval is
 * never hidden behind the picture.
 *
 * The stage is a square (the ring's bounding box) sized by a CSS size
 * container, so the whole composition scales with the room the layout gives it
 * (`--s`), from a 390px phone to a 1920px screen.
 */

import { useMemo, type CSSProperties, type KeyboardEvent } from "react";

import {
  ORCHESTRATOR,
  STATE_LABEL,
  type AgentStateName,
  type AgentView,
  type AgentsModel,
} from "@/lib/agents";
import { roveIndex } from "@/lib/panes";
import { CORE, PICTURE, agentIcon, corePill, nodePosition } from "@/lib/portrait";
import { StateRing } from "./agentVisual";
import { Icon } from "./icons";

/** State colours on the always-white stage (both themes): see tokens.css --portrait-*. */
const COLOUR: Record<AgentStateName, string> = {
  idle: "var(--portrait-idle)",
  thinking: "var(--portrait-ink)",
  working: "var(--laser)",
  waiting: "var(--portrait-waiting)",
  done: "var(--portrait-ink)",
  failed: "var(--portrait-failed)",
  declined: "var(--portrait-failed)",
};

function ariaFor(view: AgentView, label: string): string {
  const bits = [`${label}, ${STATE_LABEL[view.state]}`];
  if (view.state === "working" && view.tool) bits.push(`running ${view.tool}`);
  if (view.task && view.state !== "idle") bits.push(view.task);
  return `${bits.join(". ")}. Open details`;
}

/* -- rings ------------------------------------------------------------ */

/**
 * Two thin circles and four thick arcs, as in the mockup. Radii are percentages
 * of the stage; the arcs are one dash on a circle (pathLength 100), rotated into
 * place, so a later `stroke-dashoffset` animation slides them round the ring.
 */
const THICK_ARCS = [
  { id: "outer-a", r: 49.5, len: 3.4, at: 218, width: 1.15 },
  { id: "outer-b", r: 49.5, len: 3.4, at: 322, width: 1.15 },
  { id: "inner-a", r: 43.5, len: 6.4, at: 196, width: 1.5 },
  { id: "inner-b", r: 43.5, len: 6.4, at: 338, width: 1.5 },
];

function Rings() {
  return (
    <svg
      viewBox="0 0 100 100"
      className="pointer-events-none absolute inset-0 h-full w-full overflow-visible"
      aria-hidden
      focusable="false"
    >
      <g data-layer="rings" fill="none" stroke="var(--portrait-accent)" strokeLinecap="round">
        <circle data-ring="thin-outer" cx="50" cy="50" r="49.5" strokeWidth="0.2" strokeOpacity="0.5" />
        <circle data-ring="thin-inner" cx="50" cy="50" r="43.5" strokeWidth="0.2" strokeOpacity="0.42" />
        {THICK_ARCS.map((a) => (
          <circle
            key={a.id}
            data-ring={`arc-${a.id}`}
            cx="50"
            cy="50"
            r={a.r}
            pathLength={100}
            strokeWidth={a.width}
            strokeDasharray={`${a.len} ${100 - a.len}`}
            // Placed by dash offset, not a rotate transform: a rotated element's
            // bounding box is the rotated square (wider than the stage), and
            // part 2 animates this very property to slide the arc round the ring.
            strokeDashoffset={-(a.at / 3.6)}
          />
        ))}
      </g>
    </svg>
  );
}

/* -- connectors -------------------------------------------------------- */

/** A shallow arc from the chest core out to a node. */
function connectorPath(x: number, y: number): string {
  const mx = (CORE.x + x) / 2;
  const my = (CORE.y + y) / 2;
  // Bulge outward from the stage centre so the lines fan instead of overlapping.
  const dx = mx - 50;
  const dy = my - 50;
  const len = Math.hypot(dx, dy) || 1;
  const k = 6;
  return `M ${CORE.x} ${CORE.y} Q ${mx + (dx / len) * k} ${my + (dy / len) * k} ${x} ${y}`;
}

function connectorStyle(state: AgentStateName): { stroke: string; width: number; opacity: number; dash: string } {
  switch (state) {
    case "working":
      return { stroke: "var(--laser)", width: 0.5, opacity: 1, dash: "1.6 1.2" };
    case "thinking":
      return { stroke: "var(--portrait-ink)", width: 0.38, opacity: 0.75, dash: "1.4 1.4" };
    case "waiting":
      return { stroke: "var(--portrait-waiting)", width: 0.42, opacity: 0.95, dash: "1.2 1.6" };
    case "failed":
    case "declined":
      return { stroke: "var(--portrait-failed)", width: 0.4, opacity: 0.9, dash: "0.8 1.8" };
    case "done":
      return { stroke: "var(--portrait-ink)", width: 0.4, opacity: 0.85, dash: "1.6 1.2" };
    default:
      // Idle: faint, so every link is visible at rest.
      return { stroke: "var(--portrait-accent)", width: 0.26, opacity: 0.55, dash: "1.2 1.7" };
  }
}

function Connectors({ subs }: { subs: AgentView[] }) {
  return (
    <svg
      viewBox="0 0 100 100"
      className="pointer-events-none absolute inset-0 h-full w-full overflow-visible"
      aria-hidden
      focusable="false"
    >
      <g data-layer="connectors" fill="none" strokeLinecap="round">
        {subs.map((view, i) => {
          const { x, y } = nodePosition(i, subs.length);
          const s = connectorStyle(view.state);
          return (
            <path
              key={view.name}
              data-connector={view.name}
              data-state={view.state}
              d={connectorPath(x, y)}
              stroke={s.stroke}
              strokeWidth={s.width}
              strokeOpacity={s.opacity}
              strokeDasharray={s.dash}
            />
          );
        })}
      </g>
    </svg>
  );
}

/* -- nodes -------------------------------------------------------------- */

function WaitingBadge({ name, onReview }: { name: string; onReview: () => void }) {
  return (
    // A 40px hit area around a 24px badge: the badge is small by design, the
    // thing to tap is not.
    <button
      type="button"
      aria-label={`Review the confirmation ${name} is waiting on`}
      onClick={onReview}
      className="absolute -right-4 -top-4 flex h-10 w-10 items-center justify-center"
    >
      <span
        aria-hidden
        className="flex h-6 w-6 items-center justify-center rounded-full text-[length:var(--text-sm)] font-bold"
        style={{
          background: "var(--portrait-waiting)",
          color: "var(--ink-on-coral)",
          animation: "halo 1.6s ease-in-out infinite",
        }}
      >
        !
      </span>
    </button>
  );
}

function AgentNode({
  view,
  x,
  y,
  onOpen,
  onReview,
}: {
  view: AgentView;
  x: number;
  y: number;
  onOpen: (name: string) => void;
  onReview: () => void;
}) {
  const colour = COLOUR[view.state];
  const hot = view.state === "working";
  const word = view.state === "working" && view.tool ? view.tool : STATE_LABEL[view.state];
  return (
    <div
      className="absolute"
      style={{ left: `${x}%`, top: `${y}%`, width: 0, height: 0 }}
      data-node={view.name}
    >
      <div
        className="absolute left-1/2 top-0 -translate-x-1/2 -translate-y-1/2"
        style={{ width: "var(--node)", height: "var(--node)" }}
      >
        <button
          type="button"
          data-agent-node={view.name}
          aria-label={ariaFor(view, view.name)}
          onClick={() => onOpen(view.name)}
          className="absolute inset-0 flex items-center justify-center rounded-full"
          style={{
            background: "var(--portrait-bg)",
            color: colour,
            border: `2px solid ${colour}`,
            boxShadow: hot
              ? "0 0 0 4px rgb(var(--laser-rgb) / 0.14), 0 6px 18px rgb(var(--laser-rgb) / 0.3)"
              : "0 4px 14px rgb(20 20 30 / 0.12)",
            transition: "box-shadow var(--motion-slow) var(--ease), border-color var(--motion-base) var(--ease)",
          }}
        >
          <Icon name={agentIcon(view.name)} size={22} />
        </button>
        {hot || view.state === "thinking" ? (
          <span aria-hidden className="pointer-events-none absolute -inset-[5px]">
            <StateRing state={view.state} size="100%" colour={colour} />
          </span>
        ) : null}
        {view.state === "waiting" && <WaitingBadge name={view.name} onReview={onReview} />}
        <div
          className="pointer-events-none absolute left-1/2 top-full mt-1.5 -translate-x-1/2 text-center leading-tight"
          style={{ width: "calc(var(--node) * 2.1)" }}
        >
          <div
            className="truncate text-[length:var(--text-xs)] font-bold uppercase"
            style={{ letterSpacing: "0.04em", color: "var(--portrait-ink)" }}
          >
            {view.name}
          </div>
          <div className="truncate text-[length:var(--text-xs)]" style={{ color: colour }}>
            {word}
          </div>
        </div>
      </div>
    </div>
  );
}

/* -- the stage ----------------------------------------------------------- */

export function Portrait({
  model,
  voiceThinking,
  onOpenAgent,
  onReview,
}: {
  model: AgentsModel;
  /** Live voice is mid-answer; the Orchestrator shows it even with no frames. */
  voiceThinking?: boolean;
  onOpenAgent: (name: string) => void;
  onReview: () => void;
}) {
  const subs = useMemo(
    () => model.order.filter((n) => n !== ORCHESTRATOR).map((n) => model.agents[n]),
    [model.order, model.agents],
  );
  const core0 = model.agents[ORCHESTRATOR];
  const core: AgentView =
    voiceThinking && core0.state === "idle" ? { ...core0, state: "thinking" } : core0;
  const live = core.state !== "idle";

  const onKeyDown = (event: KeyboardEvent<HTMLElement>) => {
    const nodes = Array.from(event.currentTarget.querySelectorAll<HTMLElement>("[data-agent-node]"));
    const at = nodes.indexOf(document.activeElement as HTMLElement);
    if (at < 0) return;
    const next = roveIndex(at, event.key, nodes.length);
    if (next === null) return;
    event.preventDefault();
    nodes[next].focus();
  };

  const stage: CSSProperties & Record<string, string> = {
    // Square ring box; the bottom label of the lowest node needs ~4.5rem below it.
    "--s": "max(15rem, min(100cqw, calc(100cqh - 5.5rem)))",
    "--node": "clamp(46px, calc(var(--s) * 0.125), 74px)",
    width: "var(--s)",
    height: "var(--s)",
  };

  return (
    <section
      aria-label="Agents"
      className="relative h-full min-h-0 w-full"
      style={{ containerType: "size" }}
      onKeyDown={onKeyDown}
    >
      <div className="absolute inset-x-0 top-3 flex justify-center">
        <div className="portrait-stage relative" style={stage}>
          <Rings />

          {/* The character. Transparent background (see make_bot_assets.py), so the
              rings show behind her; a soft fade at the bottom and sides hides the
              crop of the bust. */}
          {/* eslint-disable-next-line @next/next/no-img-element -- static export, pre-optimised webp */}
          <img
            src="/kraveil/bot-open.webp"
            alt=""
            aria-hidden
            draggable={false}
            decoding="async"
            fetchPriority="high"
            className="pointer-events-none absolute select-none"
            style={{
              left: "50%",
              top: PICTURE.top + "%",
              width: PICTURE.width + "%",
              transform: "translateX(-50%)",
              // The bust is cropped by the picture's edge: fade the top (the
              // hair touches it), the bottom (the chest) and the sides.
              WebkitMaskImage:
                "linear-gradient(to bottom, transparent 0, #000 3.5%, #000 80%, transparent 99%), linear-gradient(to right, transparent 0, #000 3%, #000 97%, transparent 100%)",
              maskImage:
                "linear-gradient(to bottom, transparent 0, #000 3.5%, #000 80%, transparent 99%), linear-gradient(to right, transparent 0, #000 3%, #000 97%, transparent 100%)",
              WebkitMaskComposite: "source-in",
              maskComposite: "intersect",
            }}
          />

          <Connectors subs={subs} />

          {/* The chest core: the picture's glowing disc is the visual; this is
              its hit area and its live-state ring. The labelled, focusable
              control is the pill under it, so there is one tab stop. */}
          <div
            className="absolute"
            style={{
              left: `${CORE.x}%`,
              top: `${CORE.y}%`,
              width: "14.6%",
              height: "14.6%",
              transform: "translate(-50%, -50%)",
            }}
          >
            <button
              type="button"
              tabIndex={-1}
              aria-hidden
              onClick={() => onOpenAgent(ORCHESTRATOR)}
              className="absolute inset-0 rounded-full"
              style={{ minWidth: 0, minHeight: 0, background: "transparent" }}
            />
            {live && (
              <span aria-hidden className="pointer-events-none absolute -inset-[6%]">
                <StateRing state={core.state} size="100%" colour={COLOUR[core.state]} />
              </span>
            )}
          </div>

          <div
            className="absolute -translate-x-1/2 -translate-y-1/2"
            style={{ left: "50%", top: "88%" }}
          >
            <div className="relative">
              {/* The button is a 40px-tall hit area; the slim red pill is its content. */}
              <button
                type="button"
                data-agent-node={ORCHESTRATOR}
                aria-label={ariaFor(core, "Orchestrator")}
                onClick={() => onOpenAgent(ORCHESTRATOR)}
                className="flex min-h-10 items-center justify-center whitespace-nowrap px-1"
              >
                <span
                  className="rounded-full px-[1em] py-[0.38em] font-bold"
                  style={{
                    background: "var(--gradient-accent)",
                    color: "#ffffff",
                    fontSize: "clamp(0.62rem, calc(var(--s) * 0.028), 0.82rem)",
                    letterSpacing: "0.05em",
                    boxShadow: "0 0 0 1px rgb(255 255 255 / 0.5), 0 4px 16px rgb(var(--laser-rgb) / 0.4)",
                  }}
                >
                  {corePill(core.state, core.tool)}
                </span>
              </button>
              {core.state === "waiting" && <WaitingBadge name="Kraveil" onReview={onReview} />}
            </div>
          </div>

          {subs.map((view, i) => {
            const { x, y } = nodePosition(i, subs.length);
            return (
              <AgentNode key={view.name} view={view} x={x} y={y} onOpen={onOpenAgent} onReview={onReview} />
            );
          })}
        </div>
      </div>
    </section>
  );
}
