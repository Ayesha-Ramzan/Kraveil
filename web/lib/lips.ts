// What the portrait's mouth should be doing, from whichever audio is playing.
//
// Every source (a spoken typed reply, device Live audio, the laptop's level
// frames, the local pipeline's "speaking" text) writes shapes here, and the
// portrait reads here, so the lips cannot belong to a source gone quiet.

import { STEP_MS } from "./visemes.ts";

interface Segment {
  start: number;
  shapes: number[];
}

export class Lips {
  private segments: Segment[] = [];
  private listeners = new Set<() => void>();
  private readonly now: () => number;

  constructor(now: () => number = () => performance.now()) {
    this.now = now;
  }

  /** Audio that will be heard from `start` (ms, same clock as `now`). */
  schedule(shapes: number[], start: number = this.now()): void {
    if (!shapes.length) return;
    const now = this.now();
    this.segments = this.segments.filter((s) => s.start + s.shapes.length * STEP_MS > now);
    this.segments.push({ start, shapes });
    this.wake();
  }

  /** Silence: stop, barge-in, session end. */
  clear(): void {
    this.segments = [];
    this.wake();
  }

  shape(): number {
    const now = this.now();
    for (let i = this.segments.length - 1; i >= 0; i -= 1) {
      const { start, shapes } = this.segments[i];
      const at = Math.floor((now - start) / STEP_MS);
      if (at >= 0 && at < shapes.length) return shapes[at];
    }
    return 0;
  }

  /** Anything still to be heard? The reader stops its timer when not. */
  get active(): boolean {
    const now = this.now();
    return this.segments.some((s) => s.start + s.shapes.length * STEP_MS > now);
  }

  subscribe(listener: () => void): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  private wake(): void {
    for (const listener of this.listeners) listener();
  }
}

export const lips = new Lips();
