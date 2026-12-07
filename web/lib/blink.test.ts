import assert from "node:assert/strict";
import test from "node:test";

import {
  BLINK_MS,
  DOUBLE_CHANCE,
  MAX_GAP_MS,
  MIN_GAP_MS,
  blinkKeyframes,
  isDoubleBlink,
  nextBlinkDelay,
} from "./blink.ts";

test("the gap between blinks is 3-7 s and covers the whole range", () => {
  assert.equal(nextBlinkDelay(0), MIN_GAP_MS);
  assert.ok(nextBlinkDelay(0.999999) <= MAX_GAP_MS);
  assert.ok(nextBlinkDelay(0.999999) >= MAX_GAP_MS - 1);
  assert.equal(nextBlinkDelay(0.5), 5000);
  // Out-of-range input cannot produce a hot loop or a stall.
  assert.equal(nextBlinkDelay(-3), MIN_GAP_MS);
  assert.ok(nextBlinkDelay(9) <= MAX_GAP_MS);
});

test("about one blink in six is a double blink", () => {
  assert.equal(isDoubleBlink(0), true);
  assert.equal(isDoubleBlink(DOUBLE_CHANCE - 0.001), true);
  assert.equal(isDoubleBlink(DOUBLE_CHANCE), false);
  assert.equal(isDoubleBlink(0.9), false);
});

test("one blink closes ~110 ms, holds ~40 ms, opens ~180 ms", () => {
  assert.equal(BLINK_MS, 330);
  const k = blinkKeyframes();
  assert.equal(k.length, 4);
  assert.deepEqual(k.map((f) => f.opacity), [0, 1, 1, 0]);
  const at = k.map((f) => Math.round((f.offset ?? 0) * BLINK_MS));
  assert.deepEqual(at, [0, 110, 150, 330]);
});
