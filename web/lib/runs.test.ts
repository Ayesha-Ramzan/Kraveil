import assert from "node:assert/strict";
import { test } from "node:test";

import { interruptedRuns, parseRun, retryOutcome, runSummary, stepLabel } from "./runs.ts";

const row = (over: Record<string, unknown> = {}) => ({
  id: "r1", status: "failed", text: "clean up", created: 5, interrupted: true,
  recovery: {
    tracked: true, completed: [{ name: "list_dir", args: "/tmp" }],
    stopped_at: { name: "delete_file", args: "a" }, unknown: { name: "delete_file", args: "a" },
    can_retry: true, retry_refused: "",
  },
  ...over,
});

test("only interrupted runs are listed, newest first", () => {
  const out = interruptedRuns([
    row({ id: "old", created: 1 }), row({ id: "bad", interrupted: false }),
    row({ id: "new", created: 9 }), null, { nope: 1 },
  ]);
  assert.deepEqual(out.map((r) => r.id), ["new", "old"]);
  assert.deepEqual(interruptedRuns("garbage"), []);
});

test("a malformed recovery never offers Retry", () => {
  assert.equal(parseRun(row({ recovery: null }))!.recovery.canRetry, false);
  assert.equal(parseRun(row({ recovery: { can_retry: "yes" } }))!.recovery.canRetry, false);
  assert.equal(parseRun(row())!.recovery.canRetry, true);
});

test("summary says may-have-happened, not failed", () => {
  assert.match(runSummary(parseRun(row())!), /may have already happened/);
  assert.match(runSummary(parseRun(row({ recovery: { tracked: false } }))!), /no record/);
  assert.match(runSummary(parseRun(row({ retried_by: "r2" }))!), /already retried/);
});

test("step labels and object args", () => {
  const r = parseRun(row({ recovery: { unknown: { name: "x", args: { a: 1 } } } }))!;
  assert.equal(stepLabel(r.recovery.unknown!), 'x({"a":1})');
  assert.equal(stepLabel({ name: "y", args: "", agent: "" }), "y()");
});

test("retry outcome: error, started, and a reply that confirms nothing", () => {
  assert.equal(retryOutcome(null, "Already retried").ok, false);
  assert.equal(retryOutcome({ started: true, can_confirm: true }, "").ok, true);
  assert.match(retryOutcome({ started: true, can_confirm: false }, "").message, /declined/);
  assert.equal(retryOutcome({}, "").ok, false);
});
