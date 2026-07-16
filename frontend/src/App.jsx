import { useCallback, useEffect, useRef, useState } from "react";
import * as api from "./api.js";
import AgentForm from "./AgentForm.jsx";
import Markdown from "./Markdown.jsx";

// UI labels for the load dial. The backend owns the real level list
// (/api/capabilities) and the per-engine effort translation; this map only
// supplies display names, so an unknown level still renders as its raw key.
const LOAD_LABEL = {
  low: "Low",
  medium: "Medium",
  high: "High",
  ultracode: "Ultracode",
};

// Claude fast mode is Opus-only (PLAN.md §6); Codex has a native fast tier.
function speedAvailable(engine, model) {
  if (engine === "codex") return true;
  return model === "opus";
}

// Fold one or more runs' `counts` (numeric fields only — tokens, cost) into a
// running total. Non-numeric values (there are none today, but a future count
// might not be) are ignored rather than crashing the sum.
function sumCounts(base, countsList) {
  const total = { ...base };
  for (const counts of countsList) {
    for (const [k, v] of Object.entries(counts ?? {})) {
      if (typeof v === "number") total[k] = (total[k] ?? 0) + v;
    }
  }
  return total;
}

// Turn a list of finished runs (oldest-first) into chat message objects —
// user/agent pairs with metadata. Shared by session boot and thread switching.
function runsToMessages(runs) {
  return runs
    .filter((r) => r.status === "done" || r.status === "error")
    .flatMap((r) => {
      const promptText = r.params?.prompt;
      if (!promptText) return [];
      const engineLabel = r.params?.engine || "agent";
      const replyText =
        r.result?.full_text || r.result?.result || r.error || "(пустой ответ)";
      const secs = r.finished_at && r.started_at ? r.finished_at - r.started_at : null;
      const c = r.counts || {};
      return [
        { role: "user", text: promptText },
        {
          role: r.status === "error" ? "error" : engineLabel,
          text: r.status === "error" ? r.error || replyText : replyText,
          meta:
            r.status === "error"
              ? null
              : {
                  secs,
                  engine: engineLabel,
                  inTok: c.input_tokens,
                  outTok: c.output_tokens,
                  cost: c.total_cost_usd ?? c.cost_usd,
                },
        },
      ];
    });
}

export default function App() {
  const [health, setHealth] = useState(null);
  const [caps, setCaps] = useState(null);
  const [agents, setAgents] = useState([]);
  const [bootError, setBootError] = useState(null);

  const [messages, setMessages] = useState([]);
  const [prompt, setPrompt] = useState("");
  const [engine, setEngine] = useState("claude");
  const [model, setModel] = useState("sonnet");
  const [loadIdx, setLoadIdx] = useState(2); // default "high"
  const [speed, setSpeed] = useState("standard");
  const [visibleConsole, setVisibleConsole] = useState(true);

  const [run, setRun] = useState(null); // live snapshot of the active run
  const [busy, setBusy] = useState(false);
  // Running total across the session (not just the current run) — cost/tokens
  // accumulate additively across runs, so a sum here reads as "session so far".
  const [sessionCounts, setSessionCounts] = useState({});

  const [agentId, setAgentId] = useState(""); // "" = no agent, raw prompt
  const [editing, setEditing] = useState(null); // agent being edited, or {} for new
  const [workspaces, setWorkspaces] = useState([]);
  const [cwd, setCwd] = useState(""); // "" = default (Workbench root)
  const [attachments, setAttachments] = useState([]); // [{path, name, is_image}]
  const fileInput = useRef(null);
  const [mcpServers, setMcpServers] = useState([]);
  const [conversations, setConversations] = useState([]);
  const [activeConv, setActiveConv] = useState(null); // conversation id, or null
  // Whether Roman actually touched the engine/model dials. With an agent
  // selected we send them ONLY if he did — otherwise the backend must be free
  // to use the agent's own engine (a codex agent silently running on claude was
  // a real bug). Picking an agent clears this; touching a dial sets it.
  const [dialsOverridden, setDialsOverridden] = useState(false);

  const messagesEnd = useRef(null);
  const unsubscribe = useRef(null);
  const promptRef = useRef(null);

  const loadLevels = caps?.load_levels ?? ["low", "medium", "high", "ultracode"];
  const load = loadLevels[loadIdx] ?? "high";

  // ---- hotkeys: Ctrl/Cmd+K focuses the composer, Escape closes the agent form ----
  useEffect(() => {
    const onKey = (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        promptRef.current?.focus();
      } else if (e.key === "Escape" && editing) {
        setEditing(null);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [editing]);

  // ---- global paste: drop a clipboard image anywhere on the page ----
  // The textarea's onPaste covers pasting while typing; this covers pasting a
  // fresh screenshot without clicking into the field first. Both route to the
  // same upload path. Guarded so it never fires while the agent-form modal is
  // open (that dialog owns its own inputs).
  useEffect(() => {
    const onWinPaste = async (e) => {
      if (editing) return;
      const imgs = Array.from(e.clipboardData?.items || []).filter((it) =>
        it.type.startsWith("image/")
      );
      if (!imgs.length) return;
      e.preventDefault();
      for (const it of imgs) {
        const file = it.getAsFile();
        if (file) await uploadOne(file);
      }
    };
    window.addEventListener("paste", onWinPaste);
    return () => window.removeEventListener("paste", onWinPaste);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [editing]);

  // ---- boot: health + capabilities + agent registry + last session ----
  useEffect(() => {
    (async () => {
      try {
        const [h, c, a, w, mcp, convs] = await Promise.all([
          api.getHealth(),
          api.getCapabilities(),
          api.listAgents(),
          api.getWorkspaces().catch(() => ({ workspaces: [] })),
          api.getMcpServers().catch(() => ({ servers: [] })),
          api.listConversations().catch(() => ({ conversations: [] })),
        ]);
        setHealth(h);
        setCaps(c);
        setAgents(a.agents ?? []);
        setWorkspaces(w.workspaces ?? []);
        setMcpServers(mcp.servers ?? []);
        setConversations(convs.conversations ?? []);
        const idx = (c.load_levels ?? []).indexOf(c.load_default);
        if (idx >= 0) setLoadIdx(idx);

        // Open the most recently updated thread so a reload lands back where
        // Roman left off (Claude/Codex-web style), not on a blank page.
        const latest = (convs.conversations ?? [])[0];
        if (latest) await openConversation(latest.id);
      } catch (err) {
        setBootError(err.message);
      }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Close any open SSE stream when the app unmounts.
  useEffect(() => () => unsubscribe.current?.(), []);

  useEffect(() => {
    messagesEnd.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, run?.logs?.length]);

  // Switching to Codex pins the model to its single id; switching back to
  // Claude restores a valid Claude model. Also drop `fast` when the new
  // combination cannot serve it.
  const onEngineChange = (next) => {
    setEngine(next);
    setDialsOverridden(true);
    const nextModel = next === "codex" ? caps?.codex_model ?? "gpt-5.6-sol" : "sonnet";
    setModel(nextModel);
    if (!speedAvailable(next, nextModel)) setSpeed("standard");
  };

  const onModelChange = (next) => {
    setModel(next);
    setDialsOverridden(true);
    if (!speedAvailable(engine, next)) setSpeed("standard");
  };

  // Selecting an agent adopts its declared engine/model/effort in the UI and
  // hands control of them back to the definition until Roman overrides one.
  const onAgentChange = (id) => {
    setAgentId(id);
    setDialsOverridden(false);
    const def = agents.find((a) => a.id === id);
    if (!def) return;
    if (def.engine) setEngine(def.engine);
    setModel(def.model || (def.engine === "codex" ? caps?.codex_model ?? "gpt-5.6-sol" : "sonnet"));
    const idx = loadLevels.indexOf(def.effort);
    if (idx >= 0) setLoadIdx(idx);
  };

  // ---- conversations (threads) ----
  const refreshConversations = async () => {
    try {
      const { conversations } = await api.listConversations();
      setConversations(conversations ?? []);
    } catch {
      /* non-fatal */
    }
  };

  // Open a thread: load its transcript into the chat and make it active.
  const openConversation = async (id) => {
    setActiveConv(id);
    try {
      const { runs } = await api.getConversation(id);
      setMessages(runsToMessages(runs));
      setSessionCounts(sumCounts({}, (runs || []).map((r) => r.counts)));
    } catch {
      setMessages([]);
    }
  };

  // Start a fresh thread. Created lazily on the server so an empty chat that is
  // never used doesn't litter the list — the id is held locally until the first
  // message, then the thread row is created.
  const newConversation = async () => {
    setActiveConv(null);
    setMessages([]);
    setSessionCounts({});
    setPrompt("");
  };

  const deleteConv = async (id, e) => {
    e?.stopPropagation();
    try {
      await api.deleteConversation(id);
    } catch {
      /* non-fatal */
    }
    if (activeConv === id) {
      setActiveConv(null);
      setMessages([]);
    }
    refreshConversations();
  };

  // Upload one File and stage it as an attachment. Shared by the file picker
  // and clipboard paste. Images go to Codex's -i; Codex reads them.
  const uploadOne = async (file) => {
    try {
      const meta = await api.uploadFile(file);
      setAttachments((a) => [...a, meta]);
    } catch (err) {
      setMessages((m) => [...m, { role: "error", text: `загрузка не удалась: ${err.message}` }]);
    }
  };

  const onFilesPicked = async (e) => {
    for (const f of Array.from(e.target.files || [])) await uploadOne(f);
    e.target.value = ""; // let the same file be re-picked later
  };

  const removeAttachment = (path) =>
    setAttachments((a) => a.filter((x) => x.path !== path));

  // Drop failed runs from history and from the chat view. Clears error bubbles
  // (a failed attempt, a run killed by a restart) without touching successful
  // turns — a targeted "clean up failures", not "wipe everything".
  const clearFailed = async () => {
    try {
      await api.clearFailedRuns();
      setMessages((m) => m.filter((x) => x.role !== "error"));
    } catch {
      // Non-fatal — the button is a convenience, not a critical path.
    }
  };

  const saveAgent = async (form) => {
    await api.saveAgent(form);
    const a = await api.listAgents();
    setAgents(a.agents ?? []);
    setEditing(null);
  };

  const deleteAgent = async (id) => {
    await api.deleteAgent(id);
    const a = await api.listAgents();
    setAgents(a.agents ?? []);
    setEditing(null);
    // Don't leave the chat pointing at an agent that no longer exists.
    if (agentId === id) setAgentId("");
  };

  const send = useCallback(async () => {
    const text = prompt.trim();
    if (!text || busy) return;

    setMessages((m) => [...m, { role: "user", text }]);
    setPrompt("");
    setBusy(true);
    setRun(null);

    try {
      // Ensure the message lands in a thread: create one lazily on the first
      // send so empty chats never litter the list.
      let convId = activeConv;
      if (!convId) {
        const conv = await api.createConversation();
        convId = conv.id;
        setActiveConv(convId);
      }

      // Smart auto mode: with NO agent picked and Claude as the engine, route
      // through the orchestrator — it decides whether to answer directly or
      // delegate to specialist agents (each delegated agent opens its own
      // window). An explicit "__auto__" also orchestrates. A real agent, or a
      // deliberate switch to Codex, stays a direct run.
      const auto = agentId === "__auto__" || (!agentId && engine === "claude");
      // With a real agent selected and its dials untouched, omit engine/model/load
      // so the saved definition decides. Send them whenever there is no agent,
      // or when Roman explicitly overrode one.
      const useAgentDefaults = Boolean(agentId) && agentId !== "__auto__" && !dialsOverridden;
      const job = await api.sendChat({
        prompt: text,
        agent: auto ? undefined : agentId || undefined,
        orchestrate: auto || undefined,
        engine: useAgentDefaults ? undefined : engine,
        model: useAgentDefaults ? undefined : model,
        load: useAgentDefaults ? undefined : load,
        speed,
        visible_console: visibleConsole,
        cwd: cwd || undefined,
        images: attachments.length ? attachments.map((a) => a.path) : undefined,
        conversation_id: convId,
      });
      setAttachments([]); // consumed by this turn

      unsubscribe.current?.();
      unsubscribe.current = api.streamRun(
        job.id,
        (snap) => setRun(snap),
        (snap) => {
          const reply =
            snap.result?.full_text || snap.result?.result || snap.error || "(пустой ответ)";
          const secs =
            snap.finished_at && snap.started_at
              ? snap.finished_at - snap.started_at
              : null;
          const c = snap.counts || {};
          setMessages((m) => [
            ...m,
            {
              role: snap.status === "error" ? "error" : engine,
              text: snap.status === "error" ? snap.error || reply : reply,
              meta:
                snap.status === "error"
                  ? null
                  : {
                      secs,
                      inTok: c.input_tokens,
                      outTok: c.output_tokens,
                      cost: c.total_cost_usd ?? c.cost_usd,
                    },
            },
          ]);
          setSessionCounts((prev) => sumCounts(prev, [snap.counts]));
          setBusy(false);
          // Refresh the thread list so the just-used thread rises to the top and
          // shows its (possibly newly set) title.
          refreshConversations();
        }
      );
    } catch (err) {
      setMessages((m) => [...m, { role: "error", text: err.message }]);
      setBusy(false);
    }
  }, [prompt, busy, engine, model, load, speed, visibleConsole, agentId, dialsOverridden, cwd, attachments, activeConv]);

  const onKeyDown = (e) => {
    // Enter sends; Shift+Enter makes a newline.
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      send();
    }
  };

  const canFast = speedAvailable(engine, model);
  const statusDot = bootError ? "err" : busy ? "run" : health?.ok ? "ok" : "";

  return (
    <div className="app">
      {/* ---------------- conversations sidebar ---------------- */}
      <aside className="sidebar">
        <div className="sidebar-head">
          <span className="brand-mark">◆</span>
          <button className="new-chat" onClick={newConversation}>
            + Новый чат
          </button>
        </div>
        <div className="conv-list">
          {conversations.length === 0 && (
            <div className="conv-empty">Пока нет бесед.</div>
          )}
          {conversations.map((c) => (
            <div
              key={c.id}
              className={`conv-row ${activeConv === c.id ? "active" : ""}`}
              onClick={() => openConversation(c.id)}
              title={c.title}
            >
              <span className="conv-title">{c.title || "Без названия"}</span>
              <button
                className="conv-del"
                onClick={(e) => deleteConv(c.id, e)}
                title="Удалить беседу"
              >
                ×
              </button>
            </div>
          ))}
        </div>
      </aside>

      {/* ---------------- chat ---------------- */}
      <div className="chat">
        <div className="header">
          <span className={`dot ${statusDot}`} />
          <h1>Conductor</h1>
          <span className="spacer" />
          {messages.some((m) => m.role === "error") && (
            <button className="ghost-btn" onClick={clearFailed} title="Убрать ошибки из истории">
              очистить ошибки
            </button>
          )}
          <span className="badge">{engine}</span>
          <span className="badge">{LOAD_LABEL[load] ?? load}</span>
        </div>

        <div className="messages">
          {bootError && (
            <div className="msg error">
              <div className="msg-role">backend недоступен</div>
              {bootError}
              {"\n\n"}Подними backend: uvicorn app.main:app --port 8787
            </div>
          )}

          {!bootError && messages.length === 0 && (
            <div className="empty">
              Пульт готов. Поставь задачу — движки её выполнят.
              <br />
              Папка, агент, движок и нагрузка настраиваются на панели ниже.
            </div>
          )}

          {messages.map((m, i) => {
            const isAgent = m.role !== "user" && m.role !== "error";
            // The engine colour rail keys off role: "claude"/"codex" match
            // directly; a named agent falls back to its meta.engine if present.
            const engineTag = isAgent
              ? m.role === "codex" || m.meta?.engine === "codex"
                ? "codex"
                : "claude"
              : undefined;
            return (
              <div
                key={i}
                className={`msg ${m.role === "user" ? "user" : m.role === "error" ? "error" : "agent"}`}
                data-engine={engineTag}
              >
                <div className="msg-role">{m.role}</div>
                {/* Agent replies render Markdown (bold, code, lists); user and
                    error text stay literal so nothing is misinterpreted. */}
                {isAgent ? <Markdown text={m.text} /> : m.text}
                {m.meta && (
                  <div className="msg-meta">
                    {m.meta.secs != null && <span>{m.meta.secs.toFixed(1)}s</span>}
                    {m.meta.inTok != null && (
                      <span>{m.meta.inTok}→{m.meta.outTok ?? "?"} tok</span>
                    )}
                    {m.meta.cost != null && <span>${m.meta.cost.toFixed(4)}</span>}
                  </div>
                )}
              </div>
            );
          })}

          {busy && (
            <div className="msg agent">
              <div className="msg-role">{engine}</div>
              <span className="hint">
                {run?.status === "queued" ? "в очереди…" : "работает…"}
                {run?.logs?.length ? ` · ${run.logs.length} строк лога` : ""}
              </span>
            </div>
          )}
          <div ref={messagesEnd} />
        </div>

        <div className="composer">
          {attachments.length > 0 && (
            <div className="attachments">
              {attachments.map((a) => (
                <span className="chip" key={a.path} title={a.path}>
                  {a.is_image ? "🖼" : "📄"} {a.name}
                  <button className="chip-x" onClick={() => removeAttachment(a.path)}>
                    ×
                  </button>
                </span>
              ))}
            </div>
          )}
          <textarea
            ref={promptRef}
            value={prompt}
            onChange={(e) => setPrompt(e.target.value)}
            onKeyDown={onKeyDown}
            placeholder="Сообщение…  (Enter — отправить, Shift+Enter — перенос, Ctrl/Cmd+K — фокус, Ctrl+V — вставить картинку)"
            disabled={!!bootError}
          />

          {/* Workspace (folder tab) + agent + three dials + speed. */}
          <div className="controls">
            <div className="ctrl">
              <label title="Папка, в которой работает агент (как рабочая папка в VS Code)">
                Папка
              </label>
              <select value={cwd} onChange={(e) => setCwd(e.target.value)}>
                <option value="">Workbench (корень)</option>
                {workspaces.map((w) => (
                  <option key={w.path} value={w.path} title={w.path}>
                    {w.name}
                  </option>
                ))}
              </select>
            </div>

            <div className="ctrl">
              <label>Файл</label>
              <button
                className="attach-btn"
                onClick={() => fileInput.current?.click()}
                title="Прикрепить картинку/файл (Codex)"
                disabled={!!bootError}
              >
                📎 прикрепить
              </button>
              <input
                ref={fileInput}
                type="file"
                multiple
                style={{ display: "none" }}
                onChange={onFilesPicked}
              />
            </div>

            <div className="ctrl">
              <label>Агент</label>
              <select value={agentId} onChange={(e) => onAgentChange(e.target.value)}>
                <option value="">авто (оркестратор решит)</option>
                {agents.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.name}
                  </option>
                ))}
              </select>
            </div>

            <div className="ctrl">
              <label>Движок</label>
              <select value={engine} onChange={(e) => onEngineChange(e.target.value)}>
                {(caps?.engines ?? ["claude", "codex"]).map((e) => (
                  <option key={e} value={e}>
                    {e}
                  </option>
                ))}
              </select>
            </div>

            <div className="ctrl">
              <label>Модель</label>
              <select value={model} onChange={(e) => onModelChange(e.target.value)}>
                {engine === "claude" ? (
                  Object.keys(caps?.claude_models ?? { sonnet: 1, opus: 1 }).map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))
                ) : (
                  <option value={caps?.codex_model ?? "gpt-5.6-sol"}>
                    {caps?.codex_model ?? "gpt-5.6-sol"}
                  </option>
                )}
              </select>
            </div>

            <div className="ctrl">
              <label>Нагрузка</label>
              <input
                type="range"
                min="0"
                max={loadLevels.length - 1}
                step="1"
                value={loadIdx}
                onChange={(e) => {
                  setLoadIdx(Number(e.target.value));
                  setDialsOverridden(true);
                }}
              />
              <span className="load-name">{LOAD_LABEL[load] ?? load}</span>
            </div>

            <div className="ctrl">
              <label>Скорость</label>
              <div className="toggle">
                <button
                  className={speed === "standard" ? "on" : ""}
                  onClick={() => setSpeed("standard")}
                >
                  Стандарт
                </button>
                <button
                  className={speed === "fast" ? "on" : ""}
                  onClick={() => setSpeed("fast")}
                  disabled={!canFast}
                  title={canFast ? "Быстрый режим" : "Быстрый режим: Codex или Claude Opus"}
                >
                  Быстрый
                </button>
              </div>
            </div>

            <div className="ctrl">
              <label title="Открывать видимое окно терминала на каждый прогон">
                <input
                  type="checkbox"
                  checked={visibleConsole}
                  onChange={(e) => setVisibleConsole(e.target.checked)}
                />{" "}
                cmd
              </label>
            </div>

            <span className="spacer" />
            <button className="send" onClick={send} disabled={busy || !prompt.trim() || !!bootError}>
              {busy ? "…" : "Отправить"}
            </button>
          </div>
        </div>
      </div>

      {/* ---------------- live state panel ---------------- */}
      <div className="panel">
        <div className="section">
          <h2>Телеметрия</h2>
          {run ? (
            <>
              <div className="kv">
                <span>статус</span>
                <span
                  style={{
                    color:
                      run.status === "done"
                        ? "var(--ok)"
                        : run.status === "error"
                        ? "var(--err)"
                        : "var(--accent)",
                  }}
                >
                  {run.status}
                </span>
              </div>
              <div className="kv">
                <span>id</span>
                <span>{run.id}</span>
              </div>
              {run.started_at && (
                <div className="kv">
                  <span>время</span>
                  <span>
                    {(((run.finished_at ?? Date.now() / 1000) - run.started_at) || 0).toFixed(1)}s
                  </span>
                </div>
              )}
              {Object.entries(run.counts ?? {}).map(([k, v]) => (
                <div className="kv" key={k}>
                  <span>{k.replace(/_/g, " ")}</span>
                  <span>{typeof v === "number" && k.includes("cost") ? `$${v.toFixed(4)}` : String(v)}</span>
                </div>
              ))}
            </>
          ) : (
            <div className="hint">Ожидание задачи — движки в простое.</div>
          )}
        </div>

        {run?.steps?.length > 0 && (
          <div className="section">
            <h2>Шаги</h2>
            {run.steps.map((s, i) => (
              <div className="step" key={i}>
                <span
                  className={`dot ${s.status === "done" ? "ok" : s.status === "error" ? "err" : "run"}`}
                />
                <span>{s.name}</span>
              </div>
            ))}
          </div>
        )}

        {run?.logs?.length > 0 && (
          <div className="section">
            <h2>Логи</h2>
            <div className="logs">{run.logs.join("\n")}</div>
          </div>
        )}

        {Object.keys(sessionCounts).length > 0 && (
          <div className="section">
            <h2>Сессия</h2>
            {Object.entries(sessionCounts).map(([k, v]) => (
              <div className="kv" key={k}>
                <span>{k.replace(/_/g, " ")}</span>
                <span>{k.includes("cost") ? `$${v.toFixed(4)}` : String(v)}</span>
              </div>
            ))}
          </div>
        )}

        <div className="section">
          <h2>
            Реестр агентов ({agents.length})
            <button className="add-btn" onClick={() => setEditing({})} title="Создать агента">
              + создать
            </button>
          </h2>
          {agents.length === 0 ? (
            <div className="hint">Пока нет агентов. Создай первого.</div>
          ) : (
            agents.map((a) => (
              <div
                className={`agent-row ${a.editable ? "clickable" : ""} ${
                  agentId === a.id ? "selected" : ""
                }`}
                key={`${a.engine}:${a.id}`}
                onClick={() => a.editable && setEditing(a)}
                title={a.editable ? "Кликни чтобы отредактировать" : "Агент воркбенча (read-only)"}
              >
                <div className="agent-name">
                  {a.name} <span className="badge">{a.engine}</span>
                  {!a.editable && <span className="badge">ro</span>}
                </div>
                {a.description && <div className="agent-desc">{a.description}</div>}
              </div>
            ))
          )}
        </div>

        {mcpServers.length > 0 && (
          <div className="section">
            <h2>MCP инструменты ({mcpServers.length})</h2>
            {mcpServers.map((s) => (
              <div className="kv" key={`${s.engine}:${s.name}`} title={s.status}>
                <span>
                  <span
                    className={`dot ${s.connected ? "ok" : "err"}`}
                    style={{ marginRight: "0.4em" }}
                  />
                  {s.name}
                </span>
                <span className="badge">{s.engine}</span>
              </div>
            ))}
          </div>
        )}

        <div className="section">
          <h2>Система</h2>
          <div className="kv">
            <span>backend</span>
            <span style={{ color: health?.ok ? "var(--ok)" : "var(--err)" }}>
              {health?.ok ? "ok" : "down"}
            </span>
          </div>
          {health?.engines && (
            <div className="kv">
              <span>движки</span>
              <span>{health.engines.join(", ")}</span>
            </div>
          )}
        </div>
      </div>

      {editing && (
        <AgentForm
          agent={editing.id ? editing : null}
          caps={caps}
          onSave={saveAgent}
          onDelete={deleteAgent}
          onCancel={() => setEditing(null)}
        />
      )}
    </div>
  );
}
