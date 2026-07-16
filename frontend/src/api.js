// Backend calls. Vite proxies /api to the FastAPI backend on :8787, so every
// path here is same-origin and needs no CORS handling.

async function req(path, options) {
  const res = await fetch(path, options);
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      if (body.detail) detail = body.detail;
    } catch {
      // Non-JSON error body — keep the status line.
    }
    throw new Error(detail);
  }
  return res.json();
}

export const getHealth = () => req("/api/health");
export const getCapabilities = () => req("/api/capabilities");
export const getWorkspaces = () => req("/api/workspaces");
export const getMcpServers = () => req("/api/mcp");

// ---- conversations (threads) ----
export const listConversations = () => req("/api/conversations");
export const createConversation = (title = "Новый чат") =>
  req("/api/conversations", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title }),
  });
export const getConversation = (id) => req(`/api/conversations/${id}`);
export const renameConversation = (id, title) =>
  req(`/api/conversations/${id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title }),
  });
export const deleteConversation = (id) =>
  req(`/api/conversations/${id}`, { method: "DELETE" });
export const listAgents = () => req("/api/agents");
export const clearFailedRuns = () =>
  req("/api/runs/failed?only_interrupted=false", { method: "DELETE" });

// Upload one file; returns {path, name, is_image, size}. FormData sets its own
// multipart Content-Type, so we must NOT pass a JSON header here.
export async function uploadFile(file) {
  const form = new FormData();
  form.append("file", file);
  const res = await fetch("/api/upload", { method: "POST", body: form });
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const b = await res.json();
      if (b.detail) detail = b.detail;
    } catch {
      /* keep status line */
    }
    throw new Error(detail);
  }
  return res.json();
}

export const saveAgent = (agent) =>
  req("/api/agents", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(agent),
  });

export const deleteAgent = (id) => req(`/api/agents/${id}`, { method: "DELETE" });
export const listRuns = () => req("/api/runs");
export const getRun = (id) => req(`/api/runs/${id}`);
export const getRunHistory = (limit = 100) => req(`/api/runs/history?limit=${limit}`);

export const sendChat = (body) =>
  req("/api/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });

/**
 * Subscribe to a run's live state. The backend re-sends a full snapshot of the
 * run whenever anything changes, so `onSnapshot` always receives complete state
 * rather than a delta to merge.
 *
 * Returns an unsubscribe function; call it on unmount to close the connection.
 */
export function streamRun(runId, onSnapshot, onDone) {
  const es = new EventSource(`/api/runs/${runId}/stream`);

  es.onmessage = (ev) => {
    let snap;
    try {
      snap = JSON.parse(ev.data);
    } catch {
      return;
    }
    onSnapshot(snap);
    // The server closes the stream after a terminal status; close our side too
    // so EventSource does not auto-reconnect to a finished run.
    if (snap.status === "done" || snap.status === "error") {
      es.close();
      onDone?.(snap);
    }
  };

  // A terminal run whose stream the server already closed surfaces here as an
  // error. Close rather than let EventSource reconnect in a loop.
  es.onerror = () => es.close();

  return () => es.close();
}

/** Verify the SSE channel end-to-end (Phase 0 acceptance). Resolves on {done:true}. */
export function pingStream(onPing) {
  return new Promise((resolve, reject) => {
    const es = new EventSource("/api/ping/stream");
    es.onmessage = (ev) => {
      const data = JSON.parse(ev.data);
      if (data.done) {
        es.close();
        resolve(true);
      } else {
        onPing?.(data.ping);
      }
    };
    es.onerror = () => {
      es.close();
      reject(new Error("SSE ping failed"));
    };
  });
}
