import test from "node:test";
import assert from "node:assert/strict";
import { capacityState, capacityTone, providerForEngine } from "./usageState.js";

const snapshot = {
  providers: [
    { id: "claude", status: "available", remaining_percent: 24 },
    { id: "codex", status: "available", remaining_percent: 91 },
  ],
};

test("providerForEngine selects the matching account snapshot", () => {
  assert.equal(providerForEngine(snapshot, "codex").remaining_percent, 91);
  assert.equal(providerForEngine(snapshot, "missing"), null);
});

test("capacityTone uses conservative actionable thresholds", () => {
  assert.equal(capacityTone({ status: "available", remaining_percent: 26 }), "healthy");
  assert.equal(capacityTone({ status: "available", remaining_percent: 25 }), "warning");
  assert.equal(capacityTone({ status: "available", remaining_percent: 10 }), "critical");
  assert.equal(capacityTone({ status: "unavailable", remaining_percent: 0 }), "unknown");
});

test("capacityState warns without choosing a fallback engine", () => {
  assert.deepEqual(capacityState(snapshot, "claude"), {
    provider: snapshot.providers[0],
    tone: "warning",
    remaining: 24,
    shouldWarn: true,
  });
  assert.equal(capacityState(snapshot, "codex").shouldWarn, false);
});
