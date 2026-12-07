// The one voice for typed replies. The reply is read piece by piece, each
// fetched while the one before plays, so speech starts soon. Starting anything
// stops what came before, so there are never two, and a slow answer to an old
// request is thrown away.

import type { Lips } from "./lips.ts";
import { analyse, shapesFor } from "./visemes.ts";

export interface Clip {
  samples: Float32Array;
  rate: number;
  /** Start playing; `ended` fires when it finishes by itself. */
  play(ended: () => void): { stop(): void };
}

export interface SpeakerDeps {
  /** What will be read, in order. Empty means "text only". */
  fetchParts(text: string, signal: AbortSignal): Promise<string[]>;
  /** One part as audio, or null when it cannot be spoken. */
  fetchClip(part: string, signal: AbortSignal): Promise<Clip | null>;
  lips: Lips;
  /** True from the request until the sound ends: the Stop button's cue. */
  onSpeaking(speaking: boolean): void;
}

/** Just past the engine's own bound, so a lost answer cannot leave Stop up. */
export const SPEAK_TIMEOUT_MS = 65_000;

export class Speaker {
  private generation = 0;
  private abort: AbortController | null = null;
  private playing: { stop(): void } | null = null;
  private speaking = false;
  private readonly deps: SpeakerDeps;

  constructor(deps: SpeakerDeps) {
    this.deps = deps;
  }

  async speak(text: string): Promise<void> {
    this.stop();
    if (!text.trim()) return;
    const mine = this.generation;
    const abort = new AbortController();
    this.abort = abort;
    this.set(true);
    try {
      const parts = await this.bounded(abort, (signal) => this.deps.fetchParts(text, signal));
      const fetch = (part: string) =>
        this.bounded(abort, (signal) => this.deps.fetchClip(part, signal)).catch(() => null);
      let next = parts.length && mine === this.generation ? fetch(parts[0]) : null;
      for (let i = 0; next && mine === this.generation; i += 1) {
        const clip = await next;
        // A part that fails ends the reading: skipping one would garble it.
        if (!clip || mine !== this.generation) break;
        next = i + 1 < parts.length ? fetch(parts[i + 1]) : null;
        await this.play(clip, parts[i], mine);
      }
    } catch {
      // No voice is not an error worth showing: the text is already on screen.
    }
    if (mine === this.generation) this.set(false);
  }

  stop(): void {
    this.generation += 1;
    this.abort?.abort();
    this.abort = null;
    if (this.playing) {
      this.playing.stop();
      this.playing = null;
      // Only when something of ours was sounding: Live audio owns the lips too.
      this.deps.lips.clear();
    }
    this.set(false);
  }

  private play(clip: Clip, text: string, mine: number): Promise<void> {
    // After `stop()` this never settles, and the loop waiting on it is dropped.
    return new Promise((resolve) => {
      this.playing = clip.play(() => {
        if (mine !== this.generation) return;
        this.playing = null;
        this.deps.lips.clear();
        resolve();
      });
      this.deps.lips.schedule(shapesFor(analyse(clip.samples, clip.rate), text));
    });
  }

  private async bounded<T>(all: AbortController, run: (signal: AbortSignal) => Promise<T>): Promise<T> {
    const one = new AbortController();
    const cancel = () => one.abort();
    all.signal.addEventListener("abort", cancel);
    const timer = setTimeout(cancel, SPEAK_TIMEOUT_MS);
    try {
      return await run(one.signal);
    } finally {
      clearTimeout(timer);
      all.signal.removeEventListener("abort", cancel);
    }
  }

  private set(speaking: boolean): void {
    if (this.speaking === speaking) return;
    this.speaking = speaking;
    this.deps.onSpeaking(speaking);
  }
}
