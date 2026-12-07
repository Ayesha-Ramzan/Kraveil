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

function post(path: string, text: string, signal: AbortSignal): Promise<Response> {
  return fetch(`${API_BASE}${path}`, {
    method: "POST",
    headers: { Authorization: `Bearer ${getToken()}`, "Content-Type": "application/json" },
    body: JSON.stringify({ text }),
    signal,
  });
}

export async function fetchParts(text: string, signal: AbortSignal): Promise<string[]> {
  if (!context) return [];
  const response = await post("/api/speak/parts", text, signal);
  if (!response.ok) return [];
  const body = (await response.json()) as { parts?: unknown };
  return Array.isArray(body.parts) ? body.parts.filter((p): p is string => typeof p === "string") : [];
}

export async function fetchClip(text: string, signal: AbortSignal): Promise<Clip | null> {
  const ctx = context;
  if (!ctx) return null;
  const response = await post("/api/speak", text, signal);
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
