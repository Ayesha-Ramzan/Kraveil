"use client";

/** Browser glue for `Speaker`: fetch the WAV and play it with Web Audio. */

import { API_BASE, getToken } from "./session";
import type { Clip } from "./speaker";

let context: AudioContext | null = null;

/** Call inside the click/Enter that asks: browsers only start audio from one. */
export function primeSpeech(): void {
  if (typeof AudioContext === "undefined") return;
  context ??= new AudioContext();
  void context.resume().catch(() => undefined);
}

export async function fetchClip(text: string, signal: AbortSignal): Promise<Clip | null> {
  const ctx = context;
  if (!ctx) return null;
  const response = await fetch(`${API_BASE}/api/speak`, {
    method: "POST",
    headers: { Authorization: `Bearer ${getToken()}`, "Content-Type": "application/json" },
    body: JSON.stringify({ text }),
    signal,
  });
  if (response.status !== 200) return null;
  const buffer = await ctx.decodeAudioData(await response.arrayBuffer());
  return {
    samples: buffer.getChannelData(0),
    rate: buffer.sampleRate,
    play(ended) {
      const source = ctx.createBufferSource();
      source.buffer = buffer;
      source.connect(ctx.destination);
      source.onended = ended;
      source.start();
      return {
        stop() {
          source.onended = null;
          source.stop();
        },
      };
    },
  };
}
