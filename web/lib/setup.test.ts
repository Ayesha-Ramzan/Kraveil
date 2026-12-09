import assert from "node:assert/strict";
import { test } from "node:test";

import {
  desktopAdvice, micFailure, micLevel, modelAdvice, modelStepOk, offerPrimary, parseChecks, shouldAutoOpen, summary,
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
  const ok = parseChecks(raw({ providers: { usable: ["gemini"], chain: ["gemini"] } }));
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
  const good = summary(parseChecks(raw({ providers: { usable: ["gemini"], chain: ["gemini"] }, desktop: { missing: [] }, phones: 2 })), "ok", false);
  assert.deepEqual(good.map((x) => x.state), ["ok", "ok", "ok", "ok"]);
});

import { parseTest, saveNote } from "./setup.ts";

test("the key field is offered only on an explicit yes from the server", () => {
  assert.equal(parseChecks(raw()).keyAllowed, false);
  assert.equal(parseChecks(raw({ key_entry: "yes" })).keyAllowed, false);
  assert.equal(parseChecks(raw({ key_entry: { allowed: "true" } })).keyAllowed, false);
  const ok = parseChecks(raw({ key_entry: { allowed: true, reason: "" } }));
  assert.equal(ok.keyAllowed, true);
  const no = parseChecks(raw({ key_entry: { allowed: false, reason: "open 127.0.0.1" } }));
  assert.deepEqual([no.keyAllowed, no.keyBlockReason], [false, "open 127.0.0.1"]);
});

test("provider choices parse defensively", () => {
  const c = parseChecks(raw({ providers: { usable: [], choices: [{ id: "gemini", label: "Google Gemini", has_key: true }, { label: "no id" }, 7] } }));
  assert.deepEqual(c.choices, [{ id: "gemini", label: "Google Gemini", hasKey: true }]);
  assert.deepEqual(parseChecks(raw()).choices, []);
});

test("test result: server answer, lost answer, and garbage never read as success", () => {
  assert.equal(parseTest({ ok: true, category: "ok", message: "works" }).ok, true);
  assert.equal(parseTest({ ok: false, category: "bad_key", message: "rejected" }).category, "bad_key");
  assert.equal(parseTest(null, "signal timed out").ok, false);
  assert.match(parseTest(null, "signal timed out").message, /Test again/);
  assert.equal(parseTest({ ok: "true", message: "x" }).ok, false);
  assert.equal(parseTest({}).ok, false);
});

test("save note says saved, never the key, and flags an environment override", () => {
  assert.equal(saveNote({ saved: true, shadowed: false }).message, "Saved ✓");
  assert.match(saveNote({ saved: true, shadowed: true }).message, /environment variable/);
  assert.equal(saveNote({}).ok, false);
  assert.equal(saveNote(null, "The key is empty").message, "The key is empty");
});

test("a key outside the chain is not ready, and is offered for chat", () => {
  const c = parseChecks(raw({ providers: {
    usable: ["zen", "gemini"], chain: ["zen"],
    choices: [{ id: "gemini", label: "G", has_key: true }, { id: "zen", label: "Z", has_key: true }],
  } }));
  assert.equal(offerPrimary(c, "gemini", null, null), true);
  assert.equal(offerPrimary(c, "gemini", { ok: true }, { ok: false }), false);
  assert.equal(offerPrimary(c, "zen", null, { ok: true }), false);
  const fallback = { ...c, chain: ["zen", "gemini"] };
  assert.equal(offerPrimary(fallback, "gemini", null, null), false);
  assert.equal(offerPrimary(fallback, "gemini", null, { ok: true }), true);
  assert.match(modelAdvice({ ...c, chain: [] })!.cause, /not in the chat chain/);
});
