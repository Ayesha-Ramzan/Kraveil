// What the portrait's mouth should be doing, from whichever audio is playing.
//
// Every source (a spoken typed reply, device Live audio, the laptop's level
// frames, the local pipeline's "speaking" phase) writes here, and the portrait
// reads here, so the lips cannot belong to a source that has gone quiet.

export const STEP_MS = 50;
/** Speech RMS rarely passes 0.25 of full scale; the server uses the same gain. */
const GAIN = 4;
/** Below this the mouth stays closed: room noise and tails are not speech. */
const FLOOR = 0.06;

/** Loudness (0..1) of each STEP_MS window. */
export function envelope(samples: Float32Array, rate: number): number[] {
  const size = Math.max(1, Math.round((rate * STEP_MS) / 1000));
  const levels: number[] = [];
  for (let at = 0; at < samples.length; at += size) {
    const end = Math.min(at + size, samples.length);
    let sum = 0;
    for (let i = at; i < end; i += 1) sum += samples[i] * samples[i];
    levels.push(Math.min(1, Math.sqrt(sum / (end - at)) * GAIN));
  }
  return levels;
}

/** 0 = closed (draw nothing), 1..frames = how far open. */
export function mouthFrame(level: number, frames: number): number {
  if (!(level > FLOOR)) return 0;
  return Math.min(frames, 1 + Math.floor(((level - FLOOR) / (1 - FLOOR)) * frames));
}

/** A talking rhythm for audio whose level cannot be measured. */
export function syntheticLevel(ms: number): number {
  const wave = Math.sin(ms / 70) * 0.6 + Math.sin(ms / 173) * 0.4;
  return Math.max(0, wave) * 0.75;
}

interface Segment {
  start: number;
  levels: number[];
}

export class Lips {
  private segments: Segment[] = [];
  private talking = false;
  private listeners = new Set<() => void>();
  private readonly now: () => number;

  constructor(now: () => number = () => performance.now()) {
    this.now = now;
  }

  /** Audio that will be heard from `start` (ms, same clock as `now`). */
  schedule(levels: number[], start: number = this.now()): void {
    if (!levels.length) return;
    const now = this.now();
    this.segments = this.segments.filter((s) => s.start + s.levels.length * STEP_MS > now);
    this.segments.push({ start, levels });
    this.wake();
  }

  /** Movement without levels, until told otherwise (the local pipeline). */
  talk(on: boolean): void {
    if (this.talking === on) return;
    this.talking = on;
    this.wake();
  }

  /** Silence: stop, barge-in, session end. */
  clear(): void {
    this.segments = [];
    this.talking = false;
    this.wake();
  }

  level(): number {
    const now = this.now();
    for (let i = this.segments.length - 1; i >= 0; i -= 1) {
      const { start, levels } = this.segments[i];
      const at = Math.floor((now - start) / STEP_MS);
      if (at >= 0 && at < levels.length) return levels[at];
    }
    return this.talking ? syntheticLevel(now) : 0;
  }

  /** Anything still to be heard? The reader stops its timer when not. */
  get active(): boolean {
    const now = this.now();
    return this.talking || this.segments.some((s) => s.start + s.levels.length * STEP_MS > now);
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
