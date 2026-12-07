import assert from "node:assert/strict";
import { test } from "node:test";

import {
  canStart, canStop, clamp01, parseWake, readOnlyReason, sensitivityWord, statusLine,
} from "./wake.ts";

const raw = (over: Record<string, unknown> = {}, settings: Record<string, unknown> = {}) => ({
  status: { running: false, state: "off", message: "wake sound off" },
  settings: { double_clap: false, finger_snap: false, sensitivity: 0.5, default_sensitivity: 0.5, listen: false, ...settings },
  can_control: true, note: "", mic: "laptop", ...over,
});

test("everything off parses to nothing startable", () => {
  const v = parseWake(raw())!;
  assert.equal(v.doubleClap, false);
  assert.equal(canStart(v), false);          // no trigger on
  assert.equal(canStop(v), false);
});

test("start needs a trigger, the owner, and nothing running", () => {
  assert.equal(canStart(parseWake(raw({}, { double_clap: true }))), true);
  assert.equal(canStart(parseWake(raw({}, { finger_snap: true }))), true);
  assert.equal(canStart(parseWake(raw({ can_control: false }, { double_clap: true }))), false);
  assert.equal(canStart(parseWake(raw({ status: { running: true } }, { double_clap: true }))), false);
  assert.equal(canStop(parseWake(raw({ status: { running: true } }))), true);
  assert.equal(canStop(parseWake(raw({ status: { running: true }, can_control: false }))), false);
});

test("a malformed answer never enables a control that opens the microphone", () => {
  for (const bad of [null, "x", 3, [], {}, { status: 1 }]) assert.equal(parseWake(bad), null);
  assert.equal(canStart(null), false);
  assert.equal(canStop(null), false);
  assert.equal(parseWake(raw({ can_control: "true" }, { double_clap: true }))!.canControl, false);
  assert.equal(parseWake(raw({ can_control: 1 }))!.canControl, false);
});

test("sensitivity is clamped and described", () => {
  assert.equal(clamp01(5), 1);
  assert.equal(clamp01(-2), 0);
  assert.equal(clamp01("loud"), 0.5);
  assert.equal(clamp01(NaN), 0.5);
  assert.equal(parseWake(raw({}, { sensitivity: 9 }))!.sensitivity, 1);
  assert.equal(sensitivityWord(0.5), "Balanced");
  assert.equal(sensitivityWord(0.9), "Wakes very easily");
  assert.equal(sensitivityWord(0.1), "Hard to wake");
});

test("status line joins the engine message and the no-browser note", () => {
  assert.equal(statusLine(null), "");
  assert.equal(statusLine(parseWake(raw())), "wake sound off");
  assert.match(statusLine(parseWake(raw({ note: "no browser is open" }))), /wake sound off · no browser/);
});

test("read-only reason only for a viewer that cannot control", () => {
  assert.equal(readOnlyReason(parseWake(raw())), "");
  assert.match(readOnlyReason(parseWake(raw({ can_control: false }))), /paired phone/);
  assert.equal(readOnlyReason(null), "");
});
