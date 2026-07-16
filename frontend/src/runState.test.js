import test from "node:test";
import assert from "node:assert/strict";
import { isRunning, resolveRunRouting, runsToMessages, sumCounts } from "./runState.js";

test("sumCounts accumulates numeric orchestration telemetry", () => {
  assert.deepEqual(
    sumCounts({ input_tokens: 5 }, [
      { input_tokens: 7, total_cost_usd: 0.1 },
      { input_tokens: 3, label: "ignored" },
    ]),
    { input_tokens: 15, total_cost_usd: 0.1 }
  );
});

test("runsToMessages preserves cancelled runs as visible errors", () => {
  const messages = runsToMessages([
    {
      id: "42",
      status: "cancelled",
      params: { prompt: "stop this", engine: "claude" },
      error: "run cancelled by user",
    },
  ]);
  assert.equal(messages.length, 2);
  assert.equal(messages[1].role, "error");
  assert.equal(messages[1].text, "run cancelled by user");
  assert.equal(messages[1].meta.runId, "42");
});

test("isRunning is scoped to active statuses", () => {
  assert.equal(isRunning({ status: "queued" }), true);
  assert.equal(isRunning({ status: "running" }), true);
  assert.equal(isRunning({ status: "pausing" }), true);
  assert.equal(isRunning({ status: "paused" }), true);
  assert.equal(isRunning({ status: "done" }), false);
});

test("run routing preserves Claude orchestration and Codex continuity mode", () => {
  assert.deepEqual(resolveRunRouting("", "claude", false), {
    codexDirect: false,
    orchestrate: true,
    useAgentDefaults: false,
    agent: undefined,
    engine: "claude",
  });
  assert.deepEqual(resolveRunRouting("__codex_direct__", "codex", false), {
    codexDirect: true,
    orchestrate: false,
    useAgentDefaults: false,
    agent: undefined,
    engine: "codex",
  });
  assert.equal(resolveRunRouting("code-executor", "claude", false).useAgentDefaults, true);
});
