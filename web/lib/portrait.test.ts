import assert from "node:assert/strict";
import { test } from "node:test";

import { agentIcon, anyAgentBusy, corePill,lastReporter, nodeAngles, nodePosition, nowLine } from "./portrait.ts";
import type { AgentView } from "./agents.ts";

const view = (over: Partial<AgentView>): AgentView =>
  ({ name: "x", state: "idle", task: "", tool: "", report: null, since: 0, ...over }) as AgentView;

test("nodes spread from lower-left to lower-right, one sits at the bottom", () => {
  assert.deepEqual(nodeAngles(0), []);
  assert.deepEqual(nodeAngles(1), [90]);
  assert.deepEqual(nodeAngles(3), [145, 90, 35]);
  const four = nodeAngles(4);
  assert.equal(four.length, 4);
  assert.equal(four[0], 145);
  assert.equal(four[3], 35);
  assert.ok(four[0] > four[1] && four[1] > four[2] && four[2] > four[3]);
});

test("three nodes land left, bottom and right of the ring", () => {
  const [a, b, c] = [0, 1, 2].map((i) => nodePosition(i, 3));
  assert.ok(a.x < 50 && c.x > 50);
  assert.ok(Math.abs(b.x - 50) < 0.001 && b.y > a.y && b.y > c.y);
  assert.ok(Math.abs(a.y - c.y) < 0.001, "left and right are level");
  assert.ok(Math.abs(a.x + c.x - 100) < 0.001, "and mirror each other");
  for (const p of [a, b, c]) {
    assert.ok(Math.hypot(p.x - 50, p.y - 50) <= 49.001, "never outside the ring");
  }
});

test("known agents have their icon and unknown ones still get one", () => {
  assert.equal(agentIcon("system-ops"), "target");
  assert.equal(agentIcon("research"), "search");
  assert.equal(agentIcon("reviewer"), "shield");
  assert.equal(agentIcon("growth"), "spark");
  assert.equal(agentIcon("something-new"), "brain");
});

test("last report is the most recent one, none when nobody reported", () => {
  assert.equal(lastReporter([view({}), view({})]), undefined);
  const a = view({ name: "a", since: 5, report: { outcome: "done", summary: "x" } });
  const b = view({ name: "b", since: 9, report: { outcome: "failed", summary: "y" } });
  assert.equal(lastReporter([a, view({ name: "c", since: 99 }), b])?.name, "b");
});

test("dashes move only while an agent is thinking or working", () => {
  assert.equal(anyAgentBusy(["idle", "idle"]), false);
  assert.equal(anyAgentBusy(["idle", "waiting", "done", "failed", "declined"]), false);
  assert.equal(anyAgentBusy(["idle", "thinking"]), true);
  assert.equal(anyAgentBusy(["working", "idle"]), true);
});

test("NOW card and pill words", () => {
  assert.equal(nowLine({ state: "idle", task: "old task" }), "Standing by.");
  assert.equal(nowLine({ state: "working", task: "list disks" }), "list disks");
  assert.equal(nowLine({ state: "working", task: "" }), "Standing by.");
  assert.equal(corePill("idle"), "ORCHESTRATOR · Idle");
  assert.match(corePill("working", "disk_usage"), /disk_usage/);
  assert.match(corePill("waiting"), /^ORCHESTRATOR · /);
});
