import test from "node:test";
import assert from "node:assert/strict";
import { filterPaletteItems, movePaletteIndex } from "./commandPaletteState.js";

const items = [
  { label: "Open Workspace", hint: "Files and checks", keywords: "code" },
  { label: "New thread", hint: "Start a conversation", keywords: "новый чат" },
  { label: "Export backup", hint: "Download JSON" },
];

test("command palette searches labels, hints and localized keywords", () => {
  assert.equal(filterPaletteItems(items, "checks")[0].label, "Open Workspace");
  assert.equal(filterPaletteItems(items, "новый")[0].label, "New thread");
  assert.equal(filterPaletteItems(items, "json")[0].label, "Export backup");
});

test("command palette navigation stays within result bounds", () => {
  assert.equal(movePaletteIndex(0, -1, 3), 0);
  assert.equal(movePaletteIndex(1, 1, 3), 2);
  assert.equal(movePaletteIndex(2, 1, 3), 2);
  assert.equal(movePaletteIndex(2, 1, 0), 0);
});
