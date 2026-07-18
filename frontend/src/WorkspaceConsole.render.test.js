// Component-level smoke coverage (PLAN.md P3). Every other frontend test only
// exercises pure state helpers; nothing previously rendered React output, so a
// broken composer/console interaction could ship unnoticed. This mounts the
// real WorkspaceConsole in a minimal jsdom document with a mocked fetch layer
// and drives the two highest-value paths: activity selection and tab
// switching — without pulling in Jest or React Testing Library.
import test from "node:test";
import assert from "node:assert/strict";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "http://localhost/" });
globalThis.window = dom.window;
globalThis.document = dom.window.document;
Object.defineProperty(globalThis, "navigator", { value: dom.window.navigator, configurable: true });
globalThis.HTMLElement = dom.window.HTMLElement;
globalThis.requestAnimationFrame = (cb) => setTimeout(cb, 0);
globalThis.cancelAnimationFrame = (id) => clearTimeout(id);
globalThis.IS_REACT_ACT_ENVIRONMENT = true;

const RUN = {
  id: "42",
  // Still running, and the analyst's last event is a mid-flight tool call
  // (no terminal "Claude completed" yet) — this is what should surface as
  // "currently doing X" rather than a stale or blank status.
  status: "running",
  params: { cwd: "" },
  activity: [
    { seq: 1, kind: "status", title: "Run started", ts: 1000, agent: null, engine: null },
    {
      seq: 2,
      kind: "tool",
      title: "Read",
      detail: JSON.stringify({ file_path: "C:/repo/backend/app/config.py" }),
      agent: "analyst",
      engine: "claude",
      ts: 1001,
    },
  ],
  steps: [],
  result: {},
};

function fetchResponses(url) {
  if (url.includes("/api/workspace/status")) {
    return { changes: [{ path: "README.md", status: " M", untracked: false, staged: false }], is_git: true };
  }
  if (url.includes("/api/verification/checks")) {
    return { checks: [] };
  }
  if (url.includes("/api/workspace/tree")) {
    return { entries: [] };
  }
  return {};
}

globalThis.fetch = async (url) => ({
  ok: true,
  status: 200,
  json: async () => fetchResponses(String(url)),
});

const { default: React, act } = await import("react");
const { default: ReactDOM } = await import("react-dom/client");
const { default: WorkspaceConsole } = await import("./WorkspaceConsole.jsx");

async function mount(element) {
  const container = document.createElement("div");
  document.body.appendChild(container);
  const root = ReactDOM.createRoot(container);
  await act(async () => {
    root.render(element);
  });
  return { container, root };
}

test("WorkspaceConsole renders a human-readable current action per agent, not just raw event titles", async () => {
  const { container, root } = await mount(React.createElement(WorkspaceConsole, { run: RUN, cwd: "" }));
  try {
    // Give the mount-time fetch effects a tick to resolve and re-render.
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    const boardText = container.querySelector(".agent-islands").textContent;
    assert.match(boardText, /analyst/, "the analyst agent card should be visible");
    // The raw event title is "Read"; the summarized action line must be the
    // human-readable form activitySummary.js derives from it, proving the
    // component actually wires the summary in and doesn't just show the log.
    assert.match(boardText, /Читает/, "should show the humanized action, not the bare tool name");
    assert.match(boardText, /Claude/, "should identify the model engine running the agent");
    assert.match(boardText, /Активен/, "should expose the agent status in text, not color alone");
  } finally {
    await act(async () => {
      root.unmount();
    });
    container.remove();
  }
});

test("WorkspaceConsole selecting an activity row updates the viewer, and switching tabs loads Changes", async () => {
  const { container, root } = await mount(React.createElement(WorkspaceConsole, { run: RUN, cwd: "" }));
  try {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    const activityRows = container.querySelectorAll(".activity-row");
    assert.equal(activityRows.length, 2, "both activity events should be listed");

    const readRow = Array.from(activityRows).find((row) => row.textContent.includes("Read"));
    assert.ok(readRow, "the Read tool event should be in the activity list");
    await act(async () => {
      readRow.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
    });
    assert.match(container.querySelector(".viewer-head").textContent, /Read/);

    const changesTab = Array.from(container.querySelectorAll(".console-tabs button")).find((btn) =>
      btn.textContent.includes("Changes")
    );
    assert.ok(changesTab, "Changes tab should exist");
    await act(async () => {
      changesTab.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
    });
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    assert.match(container.querySelector(".console-list").textContent, /README\.md/);
  } finally {
    await act(async () => {
      root.unmount();
    });
    container.remove();
  }
});
