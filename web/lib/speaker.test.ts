import assert from "node:assert/strict";
import { test } from "node:test";

import { Lips } from "./lips.ts";
import { Speaker, type Clip } from "./speaker.ts";
import { SHAPE, STEP_MS, analyse, ease, shapesFor, shapesFromText, spokenText } from "./visemes.ts";

const loud = (n: number) => ({ levels: Array<number>(n).fill(0.9), bright: Array<number>(n).fill(0.3) });

test("silence closes the mouth, whatever the text says", () => {
  const rate = 1000;
  const samples = new Float32Array(100);
  samples.fill(0.5, 0, 50);
  assert.deepEqual(analyse(samples, rate).levels, [1, 0]);
  const heard = { levels: [0.9, 0, 0.9], bright: [0.3, 0, 0.3] };
  assert.deepEqual(shapesFor(heard, "aa"), [SHAPE.wide, SHAPE.closed, SHAPE.wide]);
});

test("the words choose the shapes, in order, and m/b/p close the lips", () => {
  assert.deepEqual(shapesFor(loud(3), "o a e"), [SHAPE.round, SHAPE.wide, SHAPE.teeth]);
  const mama = shapesFor(loud(4), "mama");
  assert.deepEqual(mama, [SHAPE.closed, SHAPE.wide, SHAPE.closed, SHAPE.wide]);
  // Quiet syllables do not drop the jaw.
  assert.deepEqual(shapesFor({ levels: [0.1], bright: [0.3] }, "a"), [SHAPE.small]);
});

test("without text the sound chooses: hiss, dark, loud, soft", () => {
  const heard = { levels: [0.4, 0.4, 0.9, 0.4, 0.1], bright: [1, 0.05, 0.3, 0.3, 0.3] };
  assert.deepEqual(shapesFor(heard), [SHAPE.teeth, SHAPE.round, SHAPE.wide, SHAPE.mid, SHAPE.small]);
});

test("unspoken markup and the tail of a long reply are not mouthed", () => {
  assert.equal(spokenText("See [docs](http://x.y) ```rm -rf``` **Now**"), "see docs now");
  assert.ok(shapesFor(loud(20), "o".repeat(20) + "a".repeat(500)).includes(SHAPE.round));
  const words = shapesFromText("hum ab");
  assert.equal(words.at(-1), SHAPE.closed);
  assert.deepEqual(shapesFromText(""), []);
});

test("closed to wide passes through half open", () => {
  assert.equal(ease(SHAPE.closed, SHAPE.wide), SHAPE.mid);
  assert.equal(ease(SHAPE.mid, SHAPE.wide), SHAPE.wide);
  assert.equal(ease(SHAPE.wide, SHAPE.closed), SHAPE.closed);
});

test("lips read the timeline and rest when it ends or is cleared", () => {
  let now = 0;
  const lips = new Lips(() => now);
  lips.schedule([1, 3], 100);
  assert.equal(lips.shape(), 0);
  assert.ok(lips.active);
  now = 100 + STEP_MS;
  assert.equal(lips.shape(), 3);
  now = 100 + 2 * STEP_MS;
  assert.equal(lips.shape(), 0);
  assert.ok(!lips.active);
  lips.schedule([2]);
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
    fetchParts: async (text) => text.split("|"),
    fetchClip: (text) => new Promise((resolve) => waiting.set(text, resolve)),
    lips,
    onSpeaking: (value) => (speaking = value),
  });
  const tick = () => new Promise((resolve) => setImmediate(resolve));
  const answer = async (text: string, value: Clip | null = clip(text)) => {
    await tick(); // the parts list comes first
    waiting.get(text)?.(value);
    await tick();
  };
  const end = async (text: string) => {
    ends.get(text)?.();
    await tick();
  };
  return { log, speaker, lips, answer, end, waiting, speaking: () => speaking };
}

test("parts play in order, the next one fetched while this one plays", async () => {
  const r = rig();
  void r.speaker.speak("one|two|three");
  await r.answer("one");
  assert.ok(r.waiting.has("two") && !r.waiting.has("three"));
  await r.answer("two");
  assert.deepEqual(r.log, ["play one"]);
  await r.end("one");
  assert.deepEqual(r.log, ["play one", "play two"]);
  await r.answer("three", null);
  await r.end("two");
  assert.equal(r.speaking(), false);
  assert.deepEqual(r.log, ["play one", "play two"]);
});

test("Stop between parts ends the whole reading", async () => {
  const r = rig();
  void r.speaker.speak("one|two");
  await r.answer("one");
  r.speaker.stop();
  await r.answer("two");
  await r.end("one");
  assert.deepEqual(r.log, ["play one", "stop one"]);
});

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
  await r.end("a");
  assert.equal(r.speaking(), false);
  assert.ok(!r.lips.active);
  void r.speaker.speak("b");
  await r.answer("b", null);
  assert.equal(r.speaking(), false);
});
