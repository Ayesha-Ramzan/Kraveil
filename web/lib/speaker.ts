// The one voice for typed replies. Starting anything stops what came before,
// so there are never two, and a slow answer to an old request is thrown away.

import type { Lips } from "./lips.ts";
import { analyse, shapesFor } from "./visemes.ts";

export interface Clip {
  samples: Float32Array;
  rate: number;
  /** Start playing; `ended` fires when it finishes by itself. */
  play(ended: () => void): { stop(): void };
}

export interface SpeakerDeps {
  /** The reply as audio, or null for "text only". */
  fetchClip(text: string, signal: AbortSignal): Promise<Clip | null>;
  lips: Lips;
  /** True from the request until the sound ends: the Stop button's cue. */
  onSpeaking(speaking: boolean): void;
}

/** A synthesis that never answers must not leave the Stop button up for good. */
export const SPEAK_TIMEOUT_MS = 30_000;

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
    const timer = setTimeout(() => abort.abort(), SPEAK_TIMEOUT_MS);
    try {
      const clip = await this.deps.fetchClip(text, abort.signal);
      if (mine !== this.generation) return;
      if (!clip) return this.set(false);
      this.playing = clip.play(() => {
        if (mine !== this.generation) return;
        this.playing = null;
        this.deps.lips.clear();
        this.set(false);
      });
      this.deps.lips.schedule(shapesFor(analyse(clip.samples, clip.rate), text));
    } catch {
      // No voice is not an error worth showing: the text is already on screen.
      if (mine === this.generation) this.set(false);
    } finally {
      clearTimeout(timer);
    }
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

  private set(speaking: boolean): void {
    if (this.speaking === speaking) return;
    this.speaking = speaking;
    this.deps.onSpeaking(speaking);
  }
}
