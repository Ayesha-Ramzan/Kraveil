import assert from "node:assert/strict";
import { test } from "node:test";

import {
  desktopAdvice, micFailure, micLevel, modelAdvice, modelStepOk, parseChecks, shouldAutoOpen, summary,
} from "./setup.ts";

const raw = (over: Record<string, unknown> = {}) => ({
  first_run: true, completed: false,
  providers: { usable: [], status: "No LLM provider is configured." },
  desktop: { summary: "arch niri", missing: [{ capability: "clipboard", tool: "wl-copy", hint: "sudo pacman -S wl-clipboard" }] },
  voice: { stt_backend: "whisper", stt_status: "ok", tts_available: true, live_configured: false },
  phones: 0, ...over,
});

test("opens on first run only, and not again once dismissed", () => {
  assert.equal(shouldAutoOpen(parseChecks(raw()), false), true);
  assert.equal(shouldAutoOpen(parseChecks(raw()), true), false);
  assert.equal(shouldAutoOpen(parseChecks(raw({ first_run: false })), false), false);
  assert.equal(shouldAutoOpen(parseChecks(raw({ first_run: "yes" })), false), false);
  assert.equal(shouldAutoOpen(null, false), false);
});

test("garbage from the server never throws or opens anything", () => {
  for (const bad of [null, "x", 5, [], { providers: 3, desktop: [], voice: "z" }]) {
    const c = parseChecks(bad);
    assert.equal(c.firstRun, false);
    assert.deepEqual(c.usable, []);
    assert.deepEqual(c.missing, []);
  }
});

test("model step passes with any usable provider and explains otherwise", () => {
  assert.equal(modelStepOk(parseChecks(raw())), false);
  assert.match(modelAdvice(parseChecks(raw()))!.fix, /cline auth|key/);
  const ok = parseChecks(raw({ providers: { usable: ["gemini"] } }));
  assert.equal(modelStepOk(ok), true);
  assert.equal(modelAdvice(ok), null);
  assert.match(modelAdvice(parseChecks(raw({ providers: { error: "X" } })))!.fix, /doctor/);
});

test("desktop advice carries the exact install command", () => {
  const a = desktopAdvice(parseChecks(raw()));
  assert.equal(a.length, 1);
  assert.equal(a[0].fix, "sudo pacman -S wl-clipboard");
  assert.match(desktopAdvice(parseChecks(raw({ desktop: { error: "E" } })))[0].fix, /doctor/);
  assert.deepEqual(desktopAdvice(null), []);
});

test("mic failures are plain and actionable", () => {
  assert.match(micFailure("NotAllowedError", true).fix, /site settings/);
  assert.match(micFailure("NotFoundError", true).what, /No microphone/);
  assert.match(micFailure("NotReadableError", true).cause, /Another program/);
  assert.match(micFailure("Whatever", true).cause, /Whatever/);
  assert.match(micFailure("NotAllowedError", false).fix, /127\.0\.0\.1/);   // insecure origin wins
});

test("mic level: silence is 0, loud is clamped to 1", () => {
  assert.equal(micLevel([]), 0);
  assert.equal(micLevel(new Uint8Array(64).fill(128)), 0);
  assert.equal(micLevel(new Uint8Array(64).fill(255)), 1);
  assert.ok(micLevel(Uint8Array.from({ length: 64 }, (_, i) => (i % 2 ? 140 : 116))) > 0.08);
});

test("summary is honest about what was skipped or broken", () => {
  const s = summary(parseChecks(raw()), "untested", true);
  assert.equal(s[0].state, "warn");
  assert.equal(s[1].text, "Skipped.");
  assert.match(s[2].text, /clipboard/);
  assert.equal(s[3].text, "Skipped.");
  const good = summary(parseChecks(raw({ providers: { usable: ["gemini"] }, desktop: { missing: [] }, phones: 2 })), "ok", false);
  assert.deepEqual(good.map((x) => x.state), ["ok", "ok", "ok", "ok"]);
});
