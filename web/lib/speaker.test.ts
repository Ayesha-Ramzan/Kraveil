import assert from "node:assert/strict";
import { test } from "node:test";

import { Lips, STEP_MS, envelope, mouthFrame } from "./lips.ts";
import { Speaker, type Clip } from "./speaker.ts";

test("envelope follows loudness and silence closes the mouth", () => {
  const rate = 1000;
  const samples = new Float32Array(100);
  samples.fill(0.5, 0, 50);
  assert.deepEqual(envelope(samples, rate), [1, 0]);
  assert.equal(mouthFrame(0, 4), 0);
  assert.equal(mouthFrame(Number.NaN, 4), 0);
  assert.equal(mouthFrame(1, 4), 4);
  assert.equal(mouthFrame(0.1, 4), 1);
});

test("lips read the timeline and rest when it ends or is cleared", () => {
  let now = 0;
  const lips = new Lips(() => now);
  lips.schedule([0.5, 0.9], 100);
  assert.equal(lips.level(), 0);
  assert.ok(lips.active);
  now = 100 + STEP_MS;
  assert.equal(lips.level(), 0.9);
  now = 100 + 2 * STEP_MS;
  assert.equal(lips.level(), 0);
  assert.ok(!lips.active);
  lips.talk(true);
  assert.ok(lips.active);
  lips.clear();
  assert.ok(!lips.active);
});

function rig() {
  const log: string[] = [];
  const waiting = new Map<string, (clip: Clip | null) => void>();
  const ends = new Map<string, () => void>();
  const clip = (name: string): Clip => ({
    samples: new Float32Array(100).fill(0.5),
    rate: 1000,
    play(ended) {
      log.push(`play ${name}`);
      ends.set(name, ended);
      return { stop: () => log.push(`stop ${name}`) };
    },
  });
  const lips = new Lips(() => 0);
  let speaking = false;
  const speaker = new Speaker({
    fetchClip: (text) => new Promise((resolve) => waiting.set(text, resolve)),
    lips,
    onSpeaking: (value) => (speaking = value),
  });
  const answer = async (text: string, value: Clip | null = clip(text)) => {
    waiting.get(text)?.(value);
    await new Promise((resolve) => setImmediate(resolve));
  };
  return { log, speaker, lips, answer, ends, speaking: () => speaking };
}

test("a new reply stops the previous one: never two voices", async () => {
  const r = rig();
  void r.speaker.speak("a");
  await r.answer("a");
  void r.speaker.speak("b");
  await r.answer("b");
  assert.deepEqual(r.log, ["play a", "stop a", "play b"]);
});

test("an answer that arrives after Stop or a newer request is not played", async () => {
  const r = rig();
  void r.speaker.speak("old");
  void r.speaker.speak("new");
  await r.answer("old");
  r.speaker.stop();
  await r.answer("new");
  assert.deepEqual(r.log, []);
  assert.equal(r.speaking(), false);
  assert.ok(!r.lips.active);
});

test("speaking ends with the sound; no audio means text only", async () => {
  const r = rig();
  void r.speaker.speak("a");
  assert.equal(r.speaking(), true);
  await r.answer("a");
  assert.ok(r.lips.active);
  r.ends.get("a")?.();
  assert.equal(r.speaking(), false);
  assert.ok(!r.lips.active);
  void r.speaker.speak("b");
  await r.answer("b", null);
  assert.equal(r.speaking(), false);
});
