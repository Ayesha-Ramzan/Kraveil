/**
 * The Orchestrator portrait (v3 home): where the agent nodes sit, which icon an
 * agent gets, and the words for the NOW / LAST REPORT cards.
 *
 * Pure, so placement and wording are testable without a DOM. Coordinates are
 * percentages of the square stage (the ring circle's bounding box), y down.
 */

import { ORCHESTRATOR, STATE_LABEL, type AgentView } from "./agents.ts";
import type { IconName } from "../components/icons";

/** The ring the nodes sit on: just inside the outer arc, like the mockup. */
export const RING_RADIUS = 49;
export const CENTRE = { x: 50, y: 50 } as const;
/** First and last node angle, in degrees, screen orientation (0 = right, 90 = down). */
export const FIRST_DEG = 145;
export const LAST_DEG = 35;

/** Angles for `n` nodes: one sits at the bottom, more spread from lower-left to lower-right. */
export function nodeAngles(n: number): number[] {
  if (n <= 0) return [];
  if (n === 1) return [90];
  return Array.from({ length: n }, (_, i) => FIRST_DEG + ((LAST_DEG - FIRST_DEG) * i) / (n - 1));
}

export function nodePosition(index: number, count: number): { x: number; y: number } {
  const deg = nodeAngles(count)[index] ?? 90;
  const rad = (deg * Math.PI) / 180;
  return {
    x: CENTRE.x + RING_RADIUS * Math.cos(rad),
    y: CENTRE.y + RING_RADIUS * Math.sin(rad),
  };
}

/**
 * The picture's box on the stage, in percent of the stage side (top, width), and
 * where its chest core is inside the picture (the glowing disc in
 * bot-open.webp, measured on the 1205x1306 file: x 49.4%, y 84.6%).
 */
export const PICTURE = { top: 3, width: 78, aspect: 1306 / 1205, coreX: 0.494, coreY: 0.846 } as const;

/** Where the chest core sits on the stage, derived so the overlay always lands on the disc. */
export const CORE = {
  x: 50 + (PICTURE.coreX - 0.5) * PICTURE.width,
  y: PICTURE.top + PICTURE.coreY * PICTURE.width * PICTURE.aspect,
} as const;

/**
 * The forehead mark on the OPEN picture, in the picture's own pixels (measured
 * on `bot-clean-eyes-open.png`: the red outline spans x 569-636, y 286-344).
 * The shine overlay is an SVG in the picture's coordinate system, so it lands on
 * the mark at every size without any screen-pixel arithmetic.
 */
export const TRIANGLE: readonly (readonly [number, number])[] = [
  [567, 285],
  [638, 285],
  [603, 347],
];

/** A box around the mark with room for the glow, in the same picture pixels. */
export const MARK_BOX = { x: 530, y: 255, width: 150, height: 120 } as const;

/**
 * Motion of the rings, in seconds per revolution (negative = the other way).
 * Neighbouring rings alternate direction; all inside the brief's 40-90 s.
 */
export const RING_SECONDS: Record<string, number> = {
  "thin-outer": 90,
  "thin-inner": -75,
  "arc-outer-a": -60,
  "arc-outer-b": -60,
  "arc-inner-a": 48,
  "arc-inner-b": 48,
};

/**
 * The ring dashes and connector flow move only while this is true (owner
 * decision on #26: continuous dash motion cost too much CPU at idle). Waiting on
 * a confirmation and a finished outcome are not work.
 */
export function anyAgentBusy(states: readonly string[]): boolean {
  return states.some((s) => s === "working" || s === "thinking");
}

/** One flow cycle of a connector, in seconds: a working agent flows faster. */
export function connectorSeconds(state: string): number {
  switch (state) {
    case "working":
      return 4.5;
    case "thinking":
    case "waiting":
      return 6;
    default:
      return 8;
  }
}

const ICONS: Record<string, IconName> = {
  "system-ops": "target",
  research: "search",
  reviewer: "shield",
  growth: "spark",
};

/** Known agents get their mockup icon; anything else a neutral one, never a blank. */
export function agentIcon(name: string): IconName {
  return ICONS[name] ?? "brain";
}

/** The sub-agent that reported most recently, or undefined when none has. */
export function lastReporter(subs: AgentView[]): AgentView | undefined {
  return subs
    .filter((s) => s.report)
    .sort((a, b) => b.since - a.since)[0];
}

/** The NOW card: what the core is doing, or that it is standing by. */
export function nowLine(core: Pick<AgentView, "state" | "task">): string {
  return core.task && core.state !== "idle" ? core.task : "Standing by.";
}

/** "ORCHESTRATOR · Idle": the pill text on the chest. */
export function corePill(state: AgentView["state"], tool?: string): string {
  const word = state === "working" && tool ? tool : STATE_LABEL[state];
  return `ORCHESTRATOR · ${word}`;
}

export const isOrchestrator = (name: string): boolean => name === ORCHESTRATOR;
