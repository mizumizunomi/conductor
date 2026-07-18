import test from "node:test";
import assert from "node:assert/strict";
import { describeEvent, formatActorCounts, summarizeActivity } from "./activitySummary.js";

test("describeEvent turns a Read tool call into a human action line", () => {
  const line = describeEvent({
    kind: "tool",
    title: "Read",
    detail: JSON.stringify({ file_path: "C:\\repo\\backend\\app\\config.py" }),
  });
  assert.equal(line, "Читает: config.py");
});

test("describeEvent falls back gracefully when detail is not JSON", () => {
  assert.equal(describeEvent({ kind: "tool", title: "Bash", detail: "not json" }), "Выполняет");
  assert.equal(describeEvent({ kind: "reasoning" }), "Обдумывает следующий шаг");
  assert.equal(describeEvent({ kind: "status", title: "Codex thread started" }), "Начинает работу");
  assert.equal(describeEvent({ kind: "status", title: "Claude completed" }), "Завершил работу");
  assert.equal(describeEvent(null), "");
});

test("summarizeActivity groups events per actor in order of first appearance", () => {
  const activity = [
    { seq: 1, kind: "status", title: "Run started", ts: 100 },
    { seq: 2, kind: "tool", title: "Read", agent: "analyst", engine: "claude", ts: 101, detail: "{}" },
    { seq: 3, kind: "command", title: "npm test", agent: "code-executor", engine: "codex", ts: 102 },
    { seq: 4, kind: "tool", title: "Grep", agent: "analyst", engine: "claude", ts: 103, detail: "{}" },
  ];
  const summary = summarizeActivity(activity, { running: false });
  assert.deepEqual(
    summary.map((actor) => actor.name),
    ["system", "analyst", "code-executor"]
  );
  const analyst = summary.find((actor) => actor.name === "analyst");
  assert.equal(analyst.counts.tools, 2);
  assert.equal(analyst.eventCount, 2);
});

test("a terminal status event marks its actor done even while the run is still active", () => {
  const activity = [
    { seq: 1, kind: "tool", title: "Read", agent: "analyst", ts: 10, detail: "{}" },
    { seq: 2, kind: "status", title: "Claude completed", agent: "analyst", ts: 11 },
  ];
  const [analyst] = summarizeActivity(activity, { running: true });
  assert.equal(analyst.status, "done");
});

test("an actor with a very recent event is running while the run is active", () => {
  const activity = [
    { seq: 1, kind: "tool", title: "Read", agent: "analyst", ts: 100, detail: "{}" },
  ];
  const [analyst] = summarizeActivity(activity, { running: true });
  assert.equal(analyst.status, "running");
  assert.equal(analyst.currentAction, "Читает");
});

test("parallel actors stay active until their own terminal event arrives", () => {
  const activity = [
    { seq: 1, kind: "tool", title: "Read", agent: "analyst", ts: 0, detail: "{}" },
    { seq: 2, kind: "tool", title: "Write", agent: "code-executor", ts: 200, detail: "{}" },
  ];
  const summary = summarizeActivity(activity, { running: true });
  const analyst = summary.find((actor) => actor.name === "analyst");
  const executor = summary.find((actor) => actor.name === "code-executor");
  assert.equal(analyst.status, "running");
  assert.equal(executor.status, "running");
});

test("summaries expose engine, phase, and the last meaningful action for agent cards", () => {
  const activity = [
    { seq: 1, kind: "tool", title: "Grep", detail: JSON.stringify({ pattern: "TODO" }), agent: "analyst", engine: "claude", phase: "analysis", ts: 10 },
    { seq: 2, kind: "status", title: "Claude completed", detail: "done", agent: "analyst", engine: "claude", phase: "analysis", ts: 11 },
  ];
  const [actor] = summarizeActivity(activity, { running: true });
  assert.equal(actor.engine, "claude");
  assert.equal(actor.phase, "analysis");
  assert.equal(actor.currentAction, "Ищет: TODO");
  assert.equal(actor.lastEvent.seq, 2);
  assert.equal(actor.recentEvents.length, 2);
});

test("an error event marks the actor as error regardless of run state", () => {
  const activity = [{ seq: 1, kind: "error", title: "Codex error", agent: "code-executor", ts: 5 }];
  const [actor] = summarizeActivity(activity, { running: true });
  assert.equal(actor.status, "error");
});

test("summarizeActivity returns an empty list for no activity", () => {
  assert.deepEqual(summarizeActivity([]), []);
  assert.deepEqual(summarizeActivity(null), []);
});

test("formatActorCounts renders only non-zero buckets", () => {
  assert.equal(formatActorCounts({ tools: 3, commands: 0, files: 1, reasoning: 0, errors: 0 }), "3 tool · 1 file");
  assert.equal(formatActorCounts(null), "");
});
