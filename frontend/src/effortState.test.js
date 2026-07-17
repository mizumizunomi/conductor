import test from "node:test";
import assert from "node:assert/strict";

import { effortOptions, effortProfile, effortTitle, normalizeEffort } from "./effortState.js";

test("Claude and Codex expose different effort scales", () => {
  assert.deepEqual(effortProfile(null, "claude").levels, [
    "low", "medium", "high", "extra_high", "max", "ultracode",
  ]);
  assert.deepEqual(effortProfile(null, "codex").levels, [
    "low", "medium", "high", "xhigh", "ultra",
  ]);
});

test("effort normalization never leaks a profile across engines", () => {
  assert.equal(normalizeEffort(null, "codex", "ultracode"), "high");
  assert.equal(normalizeEffort(null, "claude", "ultra"), "high");
  assert.equal(normalizeEffort(null, "codex", "xhigh"), "xhigh");
});

test("display metadata exposes native mapping and deep profiles", () => {
  const codex = effortOptions(null, "codex");
  assert.deepEqual(codex.at(-1), { value: "ultra", label: "Ultra", native: "ultra" });
  assert.match(effortTitle(null, "claude", "ultracode"), /verification/);
});
