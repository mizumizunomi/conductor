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
export const getProviderUsage = (refresh = false) =>
  req(`/api/provider-usage?refresh=${refresh}`);
export const getWorkspaces = () => req("/api/workspaces");
export const getMcpServers = () => req("/api/mcp");

function workspaceQuery(cwd, path) {
  const query = new URLSearchParams();
  if (cwd) query.set("cwd", cwd);
  if (path != null && path !== "") query.set("path", path);
  return query.toString();
}

export const getWorkspaceTree = (cwd, path = "") =>
  req(`/api/workspace/tree?${workspaceQuery(cwd, path)}`);
export const getWorkspaceFile = (cwd, path) =>
  req(`/api/workspace/file?${workspaceQuery(cwd, path)}`);
export const getWorkspaceStatus = (cwd) =>
  req(`/api/workspace/status?${workspaceQuery(cwd)}`);
export const getWorkspaceDiff = (cwd, path = "") =>
  req(`/api/workspace/diff?${workspaceQuery(cwd, path)}`);
export const searchWorkspace = (cwd, query, limit = 100) => {
  const params = new URLSearchParams();
  if (cwd) params.set("cwd", cwd);
  params.set("q", query);
  params.set("limit", String(limit));
  return req(`/api/workspace/search?${params}`);
};
export const getVerificationChecks = (cwd) =>
  req(`/api/verification?${workspaceQuery(cwd)}`);
export const startVerification = (body) =>
  req("/api/verification", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });

export async function downloadBackup() {
  const res = await fetch("/api/export");
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
  const blob = await res.blob();
  const disposition = res.headers.get("Content-Disposition") || "";
  const filename = disposition.match(/filename="?([^";]+)"?/i)?.[1] || "conductor-backup.json";
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

// ---- conversations (threads) ----
export const listConversations = (archived = false) =>
  req(`/api/conversations?archived=${archived}`);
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
export const archiveConversation = (id) =>
  req(`/api/conversations/${id}/archive`, { method: "POST" });
export const restoreConversation = (id) =>
  req(`/api/conversations/${id}/restore`, { method: "POST" });
export const pinConversation = (id, pinned) =>
  req(`/api/conversations/${id}/pin`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ pinned }),
  });
export const listAgents = () => req("/api/agents");
export const getAgentScorecards = () => req("/api/agents/scorecards");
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
export const getAgentMemory = (id) => req(`/api/agents/${id}/memory`);
export const addAgentMemory = (id, note) =>
  req(`/api/agents/${id}/memory`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ note }),
  });
export const clearAgentMemory = (id) =>
  req(`/api/agents/${id}/memory`, { method: "DELETE" });
export const listKnowledge = (status = "pending") =>
  req(`/api/knowledge?status=${encodeURIComponent(status)}`);
export const acceptKnowledge = (id) =>
  req(`/api/knowledge/${id}/accept`, { method: "POST" });
export const rejectKnowledge = (id) =>
  req(`/api/knowledge/${id}/reject`, { method: "POST" });
export const listRuns = () => req("/api/runs");
export const getRun = (id) => req(`/api/runs/${id}`);
export const cancelRun = (id) => req(`/api/runs/${id}/cancel`, { method: "POST" });
export const pauseRun = (id) => req(`/api/runs/${id}/pause`, { method: "POST" });
export const resumeRun = (id) => req(`/api/runs/${id}/resume`, { method: "POST" });
export const retryRun = (id) => req(`/api/runs/${id}/retry`, { method: "POST" });
export const getRunEvaluation = (id) => req(`/api/runs/${id}/evaluation`);
export const saveRunEvaluation = (id, verdict, note = "") =>
  req(`/api/runs/${id}/evaluation`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ verdict, note }),
  });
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
    if (["done", "error", "cancelled"].includes(snap.status)) {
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
