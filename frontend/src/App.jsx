import { useCallback, useEffect, useRef, useState } from "react";
import * as api from "./api.js";
import AgentForm from "./AgentForm.jsx";
import CommandPalette from "./CommandPalette.jsx";
import InspectorPanel from "./InspectorPanel.jsx";
import Markdown from "./Markdown.jsx";
import WorkspaceConsole from "./WorkspaceConsole.jsx";
import { isRunning, resolveRunRouting, runsToMessages, sumCounts } from "./runState.js";
import { capacityState } from "./usageState.js";
import { effortOptions, effortTitle, normalizeEffort } from "./effortState.js";

const QUICK_STARTS = [
  { label: "Build a feature", prompt: "Изучи выбранный проект, предложи краткий план и реализуй следующую фичу: " },
  { label: "Fix a bug", prompt: "Найди причину следующей проблемы, исправь её и проверь тестами: " },
  { label: "Audit workspace", prompt: "Проведи технический аудит выбранного workspace. Найди самые важные риски и предложи приоритетный план исправлений." },
  { label: "Improve UX", prompt: "Проанализируй текущий интерфейс проекта и реализуй наиболее ценные UX-улучшения с проверкой build/tests." },
];

function storedBoolean(key, fallback) {
  try {
    const value = window.localStorage.getItem(key);
    return value == null ? fallback : value === "true";
  } catch {
    return fallback;
  }
}

export default function App() {
  const [health, setHealth] = useState(null);
  const [caps, setCaps] = useState(null);
  const [agents, setAgents] = useState([]);
  const [bootError, setBootError] = useState(null);
  const [providerUsage, setProviderUsage] = useState(null);
  const [providerUsageError, setProviderUsageError] = useState(null);
  const [providerUsageRefreshing, setProviderUsageRefreshing] = useState(false);

  const [messages, setMessages] = useState([]);
  const [mainView, setMainView] = useState("chat");
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [sidebarOpen, setSidebarOpen] = useState(() => storedBoolean("conductor.sidebar", true));
  const [inspectorOpen, setInspectorOpen] = useState(() => storedBoolean("conductor.inspector", true));
  const [inspectorTab, setInspectorTab] = useState("run");
  const [inspectedRun, setInspectedRun] = useState(null);
  const [prompt, setPrompt] = useState("");
  const [engine, setEngine] = useState("claude");
  const [model, setModel] = useState("sonnet");
  // Each engine remembers its own scale. Switching providers must never
  // reinterpret one numeric slider index as a different provider level.
  const [loadByEngine, setLoadByEngine] = useState({ claude: "high", codex: "high" });
  const [speed, setSpeed] = useState("standard");
  const [thinking, setThinking] = useState(true);
  const [visibleConsole, setVisibleConsole] = useState(true);
  const [sandbox, setSandbox] = useState("read-only");
  const [advanced, setAdvanced] = useState(false);
  const [runsByConv, setRunsByConv] = useState({});
  const [submitting, setSubmitting] = useState(false);
  const [runControlBusy, setRunControlBusy] = useState(false);
  // Running total across the session (not just the current run) — cost/tokens
  // accumulate additively across runs, so a sum here reads as "session so far".
  const [sessionCounts, setSessionCounts] = useState({});

  const [agentId, setAgentId] = useState(""); // "" = no agent, raw prompt
  const [editing, setEditing] = useState(null); // agent being edited, or {} for new
  const [memoryAgent, setMemoryAgent] = useState(null);
  const [memoryNote, setMemoryNote] = useState("");
  const [memoryBusy, setMemoryBusy] = useState(false);
  const [memoryError, setMemoryError] = useState(null);
  const [knowledgeCandidates, setKnowledgeCandidates] = useState([]);
  const [knowledgeBusy, setKnowledgeBusy] = useState(null);
  const [knowledgeError, setKnowledgeError] = useState(null);
  const [agentScorecards, setAgentScorecards] = useState([]);
  const [runEvaluation, setRunEvaluation] = useState(null);
  const [evaluationBusy, setEvaluationBusy] = useState(false);
  const [evaluationError, setEvaluationError] = useState(null);
  const [workspaces, setWorkspaces] = useState([]);
  const [cwd, setCwd] = useState(""); // "" = default (Workbench root)
  const [attachments, setAttachments] = useState([]); // [{path, name, is_image}]
  const fileInput = useRef(null);
  const [mcpServers, setMcpServers] = useState([]);
  const [conversations, setConversations] = useState([]);
  const [archivedConversations, setArchivedConversations] = useState([]);
  const [conversationQuery, setConversationQuery] = useState("");
  const [showArchived, setShowArchived] = useState(false);
  const [mobilePane, setMobilePane] = useState(null);
  const [activeConv, setActiveConv] = useState(null); // conversation id, or null
  // Whether Roman actually touched the engine/model dials. With an agent
  // selected we send them ONLY if he did — otherwise the backend must be free
  // to use the agent's own engine (a codex agent silently running on claude was
  // a real bug). Picking an agent clears this; touching a dial sets it.
  const [dialsOverridden, setDialsOverridden] = useState(false);

  const messagesEnd = useRef(null);
  const subscriptions = useRef(new Map());
  const activeConvRef = useRef(null);
  const promptRef = useRef(null);

  const activeEffortOptions = effortOptions(caps, engine);
  const load = normalizeEffort(caps, engine, loadByEngine[engine]);
  const loadLabel = activeEffortOptions.find((option) => option.value === load)?.label ?? load;
  const run = activeConv ? runsByConv[activeConv] : null;
  const consoleRun = inspectedRun || run;
  const busy = submitting || isRunning(run);
  const anyBusy = Object.values(runsByConv).some(isRunning);

  useEffect(() => {
    activeConvRef.current = activeConv;
  }, [activeConv]);

  useEffect(() => {
    try { window.localStorage.setItem("conductor.sidebar", String(sidebarOpen)); } catch { /* local preference is optional */ }
  }, [sidebarOpen]);

  useEffect(() => {
    try { window.localStorage.setItem("conductor.inspector", String(inspectorOpen)); } catch { /* local preference is optional */ }
  }, [inspectorOpen]);

  useEffect(() => {
    let active = true;
    setEvaluationError(null);
    if (!consoleRun?.id || isRunning(consoleRun)) {
      setRunEvaluation(null);
      return () => { active = false; };
    }
    api.getRunEvaluation(consoleRun.id)
      .then((result) => { if (active) setRunEvaluation(result.evaluation || null); })
      .catch((err) => { if (active) setEvaluationError(err.message); });
    return () => { active = false; };
  }, [consoleRun?.id, consoleRun?.status]);

  useEffect(() => {
    const field = promptRef.current;
    if (!field) return;
    field.style.height = "auto";
    field.style.height = `${Math.min(field.scrollHeight, 190)}px`;
  }, [prompt]);

  // ---- hotkeys: composer, Workspace Console, and dismissible layers ----
  useEffect(() => {
    const onKey = (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "n") {
        e.preventDefault();
        newConversation();
      } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        promptRef.current?.focus();
      } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "p") {
        e.preventDefault();
        setPaletteOpen(true);
      } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "b") {
        e.preventDefault();
        setSidebarOpen((value) => !value);
      } else if ((e.ctrlKey || e.metaKey) && e.code === "Backslash") {
        e.preventDefault();
        setInspectorOpen((value) => !value);
      } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "j") {
        e.preventDefault();
        setMainView((view) => view === "chat" ? "workspace" : "chat");
      } else if (e.key === "Escape") {
        setEditing(null);
        setMemoryAgent(null);
        setMobilePane(null);
        setPaletteOpen(false);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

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
        const [h, c, a, w, mcp, convs, archived, learning, scorecards] = await Promise.all([
          api.getHealth(),
          api.getCapabilities(),
          api.listAgents(),
          api.getWorkspaces().catch(() => ({ workspaces: [] })),
          api.getMcpServers().catch(() => ({ servers: [] })),
          api.listConversations().catch(() => ({ conversations: [] })),
          api.listConversations(true).catch(() => ({ conversations: [] })),
          api.listKnowledge().catch(() => ({ candidates: [] })),
          api.getAgentScorecards().catch(() => ({ scorecards: [] })),
        ]);
        setHealth(h);
        setCaps(c);
        setAgents(a.agents ?? []);
        setWorkspaces(w.workspaces ?? []);
        setMcpServers(mcp.servers ?? []);
        setConversations(convs.conversations ?? []);
        setArchivedConversations(archived.conversations ?? []);
        setKnowledgeCandidates(learning.candidates ?? []);
        setAgentScorecards(scorecards.scorecards ?? []);
        setLoadByEngine({
          claude: c.effort_profiles?.claude?.default ?? c.load_default ?? "high",
          codex: c.effort_profiles?.codex?.default ?? c.load_default ?? "high",
        });
        setThinking(c.engine_modes?.claude?.default ?? true);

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

  const refreshProviderUsage = useCallback(async (force = false) => {
    setProviderUsageRefreshing(true);
    try {
      const value = await api.getProviderUsage(force);
      setProviderUsage(value);
      setProviderUsageError(null);
    } catch (err) {
      setProviderUsageError(err.message);
    } finally {
      setProviderUsageRefreshing(false);
    }
  }, []);

  // Provider windows are account state rather than run telemetry. Refresh them
  // independently so an unavailable provider never blocks the workspace boot.
  useEffect(() => {
    refreshProviderUsage();
    const timer = window.setInterval(() => refreshProviderUsage(), 60_000);
    return () => window.clearInterval(timer);
  }, [refreshProviderUsage]);

  // Close any open SSE stream when the app unmounts.
  useEffect(
    () => () => {
      for (const unsubscribe of subscriptions.current.values()) unsubscribe();
      subscriptions.current.clear();
    },
    []
  );

  useEffect(() => {
    messagesEnd.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, run?.logs?.length]);

  // Switching to Codex pins the model to its single id; switching back to
  // Claude restores a valid Claude model. Fast is Codex-only, so switching
  // back to Claude also returns that independent axis to Standard.
  const onEngineChange = (next) => {
    if (agentId === "__codex_direct__" && next !== "codex") setAgentId("");
    setEngine(next);
    setDialsOverridden(true);
    const nextModel = next === "codex" ? caps?.codex_model ?? "gpt-5.6-sol" : "sonnet";
    setModel(nextModel);
    if (next !== "codex") setSpeed("standard");
  };

  const onModelChange = (next) => {
    setModel(next);
    setDialsOverridden(true);
  };

  // Selecting an agent adopts its declared engine/model/effort in the UI and
  // hands control of them back to the definition until Roman overrides one.
  const onAgentChange = (id) => {
    setAgentId(id);
    setDialsOverridden(false);
    if (!id || id === "__auto__") {
      setEngine("claude");
      setModel("sonnet");
      return;
    }
    if (id === "__codex_direct__") {
      setEngine("codex");
      setModel(caps?.codex_model ?? "gpt-5.6-sol");
      setSandbox("workspace-write");
      return;
    }
    const def = agents.find((a) => a.id === id);
    if (!def) return;
    if (def.engine) setEngine(def.engine);
    setModel(def.model || (def.engine === "codex" ? caps?.codex_model ?? "gpt-5.6-sol" : "sonnet"));
    const defEngine = def.engine || "claude";
    const normalized = normalizeEffort(caps, defEngine, def.effort);
    setLoadByEngine((current) => ({ ...current, [defEngine]: normalized }));
    if (defEngine === "claude") setThinking(def.thinking ?? true);
  };

  // ---- conversations (threads) ----
  const refreshConversations = async () => {
    try {
      const [active, archived] = await Promise.all([
        api.listConversations(),
        api.listConversations(true),
      ]);
      setConversations(active.conversations ?? []);
      setArchivedConversations(archived.conversations ?? []);
    } catch {
      /* non-fatal */
    }
  };

  const refreshKnowledge = async () => {
    try {
      const result = await api.listKnowledge();
      setKnowledgeCandidates(result.candidates ?? []);
      setKnowledgeError(null);
    } catch (err) {
      setKnowledgeError(err.message);
    }
  };

  const refreshScorecards = async () => {
    try {
      const result = await api.getAgentScorecards();
      setAgentScorecards(result.scorecards ?? []);
    } catch {
      /* scorecards are advisory; a refresh failure must not block execution */
    }
  };

  const evaluateCurrentRun = async (verdict, note) => {
    if (!consoleRun?.id || isRunning(consoleRun) || evaluationBusy) return;
    setEvaluationBusy(true);
    setEvaluationError(null);
    try {
      const saved = await api.saveRunEvaluation(consoleRun.id, verdict, note);
      setRunEvaluation(saved);
      await Promise.all([refreshScorecards(), refreshKnowledge()]);
    } catch (err) {
      setEvaluationError(err.message);
    } finally {
      setEvaluationBusy(false);
    }
  };

  const reviewKnowledge = async (candidate, decision) => {
    if (!candidate || knowledgeBusy) return;
    setKnowledgeBusy(candidate.id);
    setKnowledgeError(null);
    try {
      if (decision === "accept") await api.acceptKnowledge(candidate.id);
      else await api.rejectKnowledge(candidate.id);
      setKnowledgeCandidates((current) => current.filter((item) => item.id !== candidate.id));
    } catch (err) {
      setKnowledgeError(err.message);
    } finally {
      setKnowledgeBusy(null);
    }
  };

  useEffect(() => {
    if (inspectorTab === "knowledge") refreshKnowledge();
    // Refreshing on tab entry keeps automated proposals current without polling.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [inspectorTab]);

  // Open a thread: load its transcript into the chat and make it active.
  const openConversation = async (id) => {
    setMobilePane(null);
    setActiveConv(id);
    activeConvRef.current = id;
    setInspectedRun(null);
    try {
      const { runs } = await api.getConversation(id);
      setMessages(runsToMessages(runs));
      setSessionCounts(sumCounts({}, (runs || []).map((r) => r.counts)));
      const latest = (runs || []).at(-1);
      if (latest) {
        const detail = await api.getRun(latest.id).catch(() => latest);
        if (activeConvRef.current === id) setInspectedRun(detail);
      }
    } catch {
      setMessages([]);
    }
  };

  // Start a fresh thread. Created lazily on the server so an empty chat that is
  // never used doesn't litter the list — the id is held locally until the first
  // message, then the thread row is created.
  const newConversation = async () => {
    setMobilePane(null);
    setActiveConv(null);
    activeConvRef.current = null;
    setMessages([]);
    setInspectedRun(null);
    setSessionCounts({});
    setPrompt("");
  };

  const archiveConv = async (id, e) => {
    e?.stopPropagation();
    if (!window.confirm("Убрать беседу в архив? История останется доступна.")) return;
    const activeRun = runsByConv[id];
    if (isRunning(activeRun)) {
      await api.cancelRun(activeRun.id).catch(() => {});
    }
    try {
      await api.archiveConversation(id);
    } catch {
      /* non-fatal */
    }
    if (activeConv === id) {
      setActiveConv(null);
      activeConvRef.current = null;
      setMessages([]);
      setInspectedRun(null);
    }
    setRunsByConv((current) => {
      const next = { ...current };
      delete next[id];
      return next;
    });
    refreshConversations();
  };

  const restoreConv = async (id, e) => {
    e?.stopPropagation();
    await api.restoreConversation(id);
    await refreshConversations();
  };

  const togglePin = async (conversation, e) => {
    e?.stopPropagation();
    await api.pinConversation(conversation.id, !conversation.pinned);
    await refreshConversations();
  };

  const renameConv = async (conversation, e) => {
    e?.stopPropagation();
    const title = window.prompt("Название беседы", conversation.title || "");
    if (!title?.trim()) return;
    await api.renameConversation(conversation.id, title.trim());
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

  const openAgentMemory = async (agent, e) => {
    e?.stopPropagation();
    setMemoryError(null);
    setMemoryNote("");
    setMemoryAgent({ ...agent, memory: "", loading: true });
    try {
      const result = await api.getAgentMemory(agent.id);
      setMemoryAgent({ ...agent, memory: result.memory || "", loading: false });
    } catch (err) {
      setMemoryAgent({ ...agent, memory: "", loading: false });
      setMemoryError(err.message);
    }
  };

  const appendAgentMemory = async () => {
    const note = memoryNote.trim();
    if (!memoryAgent || !note) return;
    setMemoryBusy(true);
    setMemoryError(null);
    try {
      const result = await api.addAgentMemory(memoryAgent.id, note);
      setMemoryAgent((current) => ({ ...current, memory: result.memory || "" }));
      setMemoryNote("");
    } catch (err) {
      setMemoryError(err.message);
    } finally {
      setMemoryBusy(false);
    }
  };

  const clearCurrentAgentMemory = async () => {
    if (!memoryAgent || !window.confirm("Очистить память этого агента?")) return;
    setMemoryBusy(true);
    setMemoryError(null);
    try {
      await api.clearAgentMemory(memoryAgent.id);
      setMemoryAgent((current) => ({ ...current, memory: "" }));
    } catch (err) {
      setMemoryError(err.message);
    } finally {
      setMemoryBusy(false);
    }
  };

  const exportBackup = async () => {
    try {
      await api.downloadBackup();
    } catch (err) {
      setMessages((current) => [...current, { role: "error", text: `backup: ${err.message}` }]);
    }
  };

  const watchRun = (job, convId, replyEngine) => {
    const subscriptionKey = convId || `run:${job.id}`;
    if (convId) setRunsByConv((current) => ({ ...current, [convId]: job }));
    setInspectedRun(job);

    subscriptions.current.get(subscriptionKey)?.();
    const unsubscribe = api.streamRun(
      job.id,
      (snapshot) => {
        if (convId) setRunsByConv((current) => ({ ...current, [convId]: snapshot }));
        if (!convId || activeConvRef.current === convId) setInspectedRun(snapshot);
      },
      (snapshot) => {
        const reply = snapshot.result?.full_text || snapshot.result?.result || snapshot.error || "(empty response)";
        const seconds = snapshot.finished_at && snapshot.started_at
          ? snapshot.finished_at - snapshot.started_at
          : null;
        const counts = snapshot.counts || {};
        if (convId && activeConvRef.current === convId) {
          setMessages((current) => [
            ...current,
            {
              role: snapshot.status === "done" ? replyEngine : "error",
              text: snapshot.status === "done" ? reply : snapshot.error || reply,
              meta: {
                secs: seconds,
                runId: snapshot.id,
                status: snapshot.status,
                engine: replyEngine,
                inTok: counts.input_tokens,
                outTok: counts.output_tokens,
                cost: counts.total_cost_usd ?? counts.cost_usd,
              },
            },
          ]);
          setSessionCounts((current) => sumCounts(current, [snapshot.counts]));
        }
        subscriptions.current.delete(subscriptionKey);
        refreshConversations();
        window.setTimeout(refreshKnowledge, 250);
        window.setTimeout(refreshScorecards, 250);
        window.setTimeout(() => refreshProviderUsage(true), 400);
      }
    );
    subscriptions.current.set(subscriptionKey, unsubscribe);
  };

  const send = useCallback(async () => {
    const text = prompt.trim();
    if (!text || busy) return;

    setMessages((m) => [...m, { role: "user", text }]);
    setPrompt("");
    setSubmitting(true);

    try {
      // Ensure the message lands in a thread: create one lazily on the first
      // send so empty chats never litter the list.
      let convId = activeConv;
      if (!convId) {
        const conv = await api.createConversation();
        convId = conv.id;
        setActiveConv(convId);
        activeConvRef.current = convId;
      }

      // Smart auto mode: with NO agent picked and Claude as the engine, route
      // through the orchestrator — it decides whether to answer directly or
      // delegate to specialist agents (each delegated agent opens its own
      // window). An explicit "__auto__" also orchestrates. A real agent, or a
      // deliberate switch to Codex, stays a direct run.
      const routing = resolveRunRouting(agentId, engine, dialsOverridden);
      // With a real agent selected and its dials untouched, omit engine/model/load
      // so the saved definition decides. Send them whenever there is no agent,
      // or when Roman explicitly overrode one.
      const job = await api.sendChat({
        prompt: text,
        agent: routing.agent,
        orchestrate: routing.orchestrate || undefined,
        engine: routing.engine,
        model: routing.useAgentDefaults ? undefined : model,
        load: routing.useAgentDefaults ? undefined : load,
        speed: engine === "codex" ? speed : "standard",
        thinking: routing.useAgentDefaults || engine !== "claude" ? undefined : thinking,
        visible_console: visibleConsole,
        cwd: cwd || undefined,
        images: attachments.length ? attachments.map((a) => a.path) : undefined,
        sandbox,
        conversation_id: convId,
      });
      setAttachments([]); // consumed by this turn
      setMainView("workspace");
      setSubmitting(false);
      watchRun(job, convId, engine);
    } catch (err) {
      setMessages((m) => [...m, { role: "error", text: err.message }]);
      setSubmitting(false);
    }
  }, [prompt, busy, engine, model, load, speed, thinking, visibleConsole, agentId, dialsOverridden, cwd, attachments, activeConv, sandbox]);

  const applyControlledSnapshot = (snapshot) => {
    const conversationId = snapshot?.params?.conversation_id;
    if (conversationId) {
      setRunsByConv((current) => ({ ...current, [conversationId]: snapshot }));
    }
    setInspectedRun(snapshot);
  };

  const runControl = async (action, target = consoleRun) => {
    if (!target?.id || runControlBusy) return;
    setRunControlBusy(true);
    try {
      const snapshot = await action(target.id);
      if (snapshot?.params) applyControlledSnapshot(snapshot);
    } catch (err) {
      setMessages((current) => [...current, { role: "error", text: `run #${target.id}: ${err.message}` }]);
    } finally {
      setRunControlBusy(false);
    }
  };

  const pauseActiveRun = () => runControl(api.pauseRun);
  const resumeActiveRun = () => runControl(api.resumeRun);
  const cancelActiveRun = () => runControl(api.cancelRun);

  const retryActiveRun = async () => {
    if (!consoleRun?.id || runControlBusy) return;
    setRunControlBusy(true);
    try {
      const job = await api.retryRun(consoleRun.id);
      const conversationId = job.params?.conversation_id || activeConv;
      if (conversationId && conversationId !== activeConv) {
        setActiveConv(conversationId);
        activeConvRef.current = conversationId;
      }
      watchRun(job, conversationId, job.params?.engine || consoleRun.params?.engine || engine);
      setMainView("workspace");
      setInspectorTab("run");
    } catch (err) {
      setMessages((current) => [...current, { role: "error", text: `retry #${consoleRun.id}: ${err.message}` }]);
    } finally {
      setRunControlBusy(false);
    }
  };

  const inspectMessageRun = async (runId) => {
    if (!runId) return;
    setMainView("workspace");
    if (run?.id === runId) {
      setInspectedRun(run);
      return;
    }
    try {
      setInspectedRun(await api.getRun(runId));
    } catch (err) {
      setMessages((current) => [...current, { role: "error", text: `run #${runId}: ${err.message}` }]);
    }
  };

  const onKeyDown = (e) => {
    // Enter sends; Shift+Enter makes a newline.
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      send();
    }
  };

  const statusDot = bootError ? "err" : anyBusy ? "run" : health?.ok ? "ok" : "";
  const normalizedQuery = conversationQuery.trim().toLocaleLowerCase("ru");
  const visibleConversations = normalizedQuery
    ? conversations.filter((c) => (c.title || "").toLocaleLowerCase("ru").includes(normalizedQuery))
    : conversations;
  const visibleArchived = normalizedQuery
    ? archivedConversations.filter((c) => (c.title || "").toLocaleLowerCase("ru").includes(normalizedQuery))
    : archivedConversations;
  const runArtifactFiles = Array.from(new Set([
    ...(run?.result?.artifacts?.changed_files || []),
    ...(run?.steps || []).flatMap((step) => step.artifacts?.changed_files || []),
  ]));
  const activeConversationTitle = conversations.find((conversation) => conversation.id === activeConv)?.title || "New thread";
  const selectedWorkspaceName = workspaces.find((workspace) => workspace.path === cwd)?.name || "Workbench";
  const currentRunStep = [...(run?.steps || [])].reverse().find((step) => step.status === "running")
    || [...(run?.steps || [])].reverse()[0];
  const completedRunSteps = (run?.steps || []).filter((step) => step.status === "done").length;
  const runProgress = run?.steps?.length
    ? Math.round((completedRunSteps / run.steps.length) * 100)
    : isRunning(run) ? 8 : run?.status === "done" ? 100 : 0;
  const activeCapacity = capacityState(providerUsage, engine);

  const applyQuickStart = (value) => {
    setPrompt(value);
    window.setTimeout(() => promptRef.current?.focus(), 0);
  };

  const toggleInspector = () => {
    if (window.matchMedia("(max-width: 1200px)").matches) {
      setInspectorOpen(true);
      setMobilePane("telemetry");
    } else {
      setInspectorOpen((value) => !value);
    }
  };

  const openUsage = () => {
    setInspectorTab("usage");
    setInspectorOpen(true);
    if (window.matchMedia("(max-width: 1200px)").matches) setMobilePane("telemetry");
  };

  const commandItems = [
    { id: "new-chat", label: "New thread", hint: "Start a clean conversation", group: "Action", icon: "chat", keywords: "новый чат", onSelect: newConversation },
    { id: "view-chat", label: "Open Chat", hint: "Conversation and composer", group: "View", icon: "chat", onSelect: () => setMainView("chat") },
    { id: "view-workspace", label: "Open Workspace", hint: "Activity, files, diffs and checks", group: "View", icon: "workspace", onSelect: () => setMainView("workspace") },
    { id: "focus-composer", label: "Focus composer", hint: "Shortcut Ctrl K", group: "Action", icon: "action", onSelect: () => promptRef.current?.focus() },
    { id: "toggle-threads", label: `${sidebarOpen ? "Hide" : "Show"} thread sidebar`, hint: "Shortcut Ctrl B", group: "Layout", icon: "panel", onSelect: () => setSidebarOpen((value) => !value) },
    { id: "toggle-inspector", label: `${inspectorOpen ? "Hide" : "Show"} inspector`, hint: "Shortcut Ctrl \\", group: "Layout", icon: "panel", onSelect: toggleInspector },
    { id: "create-agent", label: "Create agent", hint: "Add a saved specialist role", group: "Action", icon: "agent", onSelect: () => { setInspectorOpen(true); setInspectorTab("agents"); setEditing({}); } },
    { id: "knowledge-inbox", label: "Open knowledge inbox", hint: `${knowledgeCandidates.length} learning proposals`, group: "Agent", icon: "agent", keywords: "memory learning knowledge память обучение", onSelect: () => { setInspectorOpen(true); setInspectorTab("knowledge"); } },
    { id: "provider-usage", label: "Open provider usage", hint: "Claude and Codex remaining limits", group: "System", icon: "action", keywords: "usage limits claude codex лимиты", onSelect: openUsage },
    { id: "export", label: "Export backup", hint: "Download local workspace snapshot", group: "System", icon: "export", onSelect: exportBackup },
    ...visibleConversations.slice(0, 6).map((conversation) => ({
      id: `thread-${conversation.id}`,
      label: conversation.title || "Untitled thread",
      hint: "Open conversation",
      group: "Thread",
      icon: "thread",
      keywords: "conversation беседа",
      onSelect: () => openConversation(conversation.id),
    })),
    ...agents.slice(0, 6).map((agent) => ({
      id: `agent-${agent.engine}-${agent.id}`,
      label: agent.name,
      hint: `${agent.engine} · ${agent.description || "saved agent"}`,
      group: "Agent",
      icon: "agent",
      keywords: agent.id,
      onSelect: () => { onAgentChange(agent.id); promptRef.current?.focus(); },
    })),
  ];

  return (
    <div className={`app ${sidebarOpen ? "" : "sidebar-closed"} ${inspectorOpen ? "" : "inspector-closed"}`}>
      {/* ---------------- conversations sidebar ---------------- */}
      <aside className={`sidebar ${sidebarOpen ? "" : "is-closed"} ${mobilePane === "chats" ? "mobile-open" : ""}`}>
        <div className="sidebar-head">
          <div className="sidebar-brand">
            <svg viewBox="0 0 32 32" aria-hidden="true" className="brand-logo"><path d="M16 4 27 16 16 28 5 16z" /><path d="m11 16 5-6 5 6-5 6z" /></svg>
            <span><strong>Conductor</strong><small>local orchestration</small></span>
          </div>
          <button className="sidebar-collapse" onClick={() => setSidebarOpen(false)} aria-label="Скрыть список бесед" title="Hide sidebar · Ctrl/Cmd+B">
            <svg viewBox="0 0 24 24" aria-hidden="true" className="icon"><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M9 4v16" /></svg>
          </button>
        </div>
        <button className="new-chat" onClick={newConversation}>
          <svg viewBox="0 0 24 24" aria-hidden="true" className="icon"><path d="M12 5v14M5 12h14" /></svg>
          <span>New thread</span>
          <kbd>Ctrl N</kbd>
        </button>
        <div className="conv-tools">
          <input
            type="search"
            value={conversationQuery}
            onChange={(e) => setConversationQuery(e.target.value)}
            placeholder="Поиск бесед"
            aria-label="Поиск бесед"
          />
        </div>
        <div className="sidebar-label"><span>Threads</span><b>{visibleConversations.length}</b></div>
        <div className="conv-list">
          {visibleConversations.length === 0 && (
            <div className="conv-empty">Пока нет бесед.</div>
          )}
          {visibleConversations.map((c) => (
            <div
              key={c.id}
              className={`conv-row ${activeConv === c.id ? "active" : ""}`}
              onClick={() => openConversation(c.id)}
              title={c.title}
            >
              {["queued", "running"].includes(runsByConv[c.id]?.status) && (
                <span className="dot run" title="Задача выполняется" />
              )}
              <span className="conv-title">{c.title || "Без названия"}</span>
              <button
                className={`conv-action ${c.pinned ? "is-pinned" : ""}`}
                onClick={(e) => togglePin(c, e)}
                title={c.pinned ? "Открепить" : "Закрепить"}
                aria-label={`${c.pinned ? "Открепить" : "Закрепить"} ${c.title || "беседу"}`}
              >
                <svg viewBox="0 0 24 24" aria-hidden="true" className="icon">
                  <path d="m14 4 6 6-3 1-4 4-1 4-2-2-5 5-2-2 5-5-2-2 4-1 4-4z" />
                </svg>
              </button>
              <button
                className="conv-action"
                onClick={(e) => renameConv(c, e)}
                title="Переименовать беседу"
                aria-label={`Переименовать ${c.title || "беседу"}`}
              >
                <svg viewBox="0 0 24 24" aria-hidden="true" className="icon">
                  <path d="m4 20 4.5-1 10-10a2.1 2.1 0 0 0-3-3l-10 10z" /><path d="m14 7 3 3" />
                </svg>
              </button>
              <button
                className="conv-del"
                onClick={(e) => archiveConv(c.id, e)}
                title="Архивировать беседу"
                aria-label={`Архивировать ${c.title || "беседу"}`}
              >
                <svg viewBox="0 0 24 24" aria-hidden="true" className="icon">
                  <path d="M4 7h16v13H4zM3 3h18v4H3zM9 11h6" />
                </svg>
              </button>
            </div>
          ))}
          {archivedConversations.length > 0 && (
            <button className="archive-toggle" onClick={() => setShowArchived((v) => !v)}>
              Архив ({archivedConversations.length}) {showArchived ? "−" : "+"}
            </button>
          )}
          {showArchived && visibleArchived.map((c) => (
            <div className="conv-row archived" key={c.id}>
              <span className="conv-title">{c.title || "Без названия"}</span>
              <button
                className="conv-action"
                onClick={(e) => restoreConv(c.id, e)}
                title="Вернуть из архива"
                aria-label={`Вернуть ${c.title || "беседу"} из архива`}
              >
                <svg viewBox="0 0 24 24" aria-hidden="true" className="icon">
                  <path d="M4 7h16v13H4zM3 3h18v4H3zM12 17v-6m0 0-3 3m3-3 3 3" />
                </svg>
              </button>
            </div>
          ))}
        </div>
      </aside>

      {/* ---------------- chat ---------------- */}
      <div className="chat">
        <div className="header">
          <button
            className="chrome-icon"
            onClick={() => window.matchMedia("(max-width: 780px)").matches ? setMobilePane("chats") : setSidebarOpen((value) => !value)}
            aria-label={sidebarOpen ? "Скрыть список бесед" : "Открыть список бесед"}
            title="Toggle threads · Ctrl/Cmd+B"
          >
            <svg viewBox="0 0 24 24" aria-hidden="true" className="icon"><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M9 4v16" /></svg>
          </button>
          <div className="header-context">
            <span className={`dot ${statusDot}`} />
            <div><h1>{activeConversationTitle}</h1><small>{selectedWorkspaceName} · {agentId === "__codex_direct__" ? "Codex direct" : agentId ? agents.find((agent) => agent.id === agentId)?.name || agentId : "Claude orchestrator"}</small></div>
          </div>
          <div className="view-switch" role="tablist" aria-label="Главный экран">
            <button role="tab" aria-selected={mainView === "chat"} className={mainView === "chat" ? "active" : ""} onClick={() => setMainView("chat")}>Chat</button>
            <button role="tab" aria-selected={mainView === "workspace"} className={mainView === "workspace" ? "active" : ""} onClick={() => setMainView("workspace")} title="Workspace Console · Ctrl/Cmd+J">
              Workspace
              {isRunning(consoleRun) && <span className="live-pip" aria-label="agent running" />}
            </button>
          </div>
          <button className="command-trigger" onClick={() => setPaletteOpen(true)} title="Command palette · Ctrl/Cmd+P">
            <svg viewBox="0 0 24 24" aria-hidden="true" className="icon"><circle cx="11" cy="11" r="7" /><path d="m20 20-4-4" /></svg>
            <span>Search or run a command</span>
            <kbd>Ctrl P</kbd>
          </button>
          <span className="spacer" />
          <div className="header-usage" aria-label="Remaining provider limits">
            {(providerUsage?.providers || []).map((provider) => (
              <button
                className={`usage-pill ${provider.id} ${provider.status}`}
                key={provider.id}
                onClick={openUsage}
                title={`${provider.label}: ${provider.remaining_percent == null ? "usage unavailable" : `${provider.remaining_percent}% remaining`}`}
              >
                <span>{provider.label}</span>
                <strong>{provider.remaining_percent == null ? "—" : `${Math.round(provider.remaining_percent)}%`}</strong>
              </button>
            ))}
          </div>
          {run && <span className={`header-run-state ${run.status}`}><span className={`dot ${isRunning(run) ? "run" : run.status === "done" ? "ok" : "err"}`} />run #{run.id} · {run.status}</span>}
          {messages.some((m) => m.role === "error") && (
            <button className="chrome-icon error" onClick={clearFailed} title="Убрать ошибки из истории" aria-label="Очистить ошибки">
              <svg viewBox="0 0 24 24" aria-hidden="true" className="icon"><path d="M5 5l14 14m0-14L5 19" /></svg>
            </button>
          )}
          {isRunning(run) && (
            <button className="chrome-icon stop" onClick={() => runControl(api.cancelRun, run)} title="Остановить активный прогон" aria-label="Остановить активный прогон">
              <svg viewBox="0 0 24 24" aria-hidden="true" className="icon"><rect x="6" y="6" width="12" height="12" rx="1" /></svg>
            </button>
          )}
          <button className={`chrome-icon inspector-toggle ${inspectorOpen ? "active" : ""}`} onClick={toggleInspector} aria-label="Переключить Inspector" title="Toggle inspector · Ctrl/Cmd+\\">
            <svg viewBox="0 0 24 24" aria-hidden="true" className="icon"><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M15 4v16" /></svg>
          </button>
        </div>

        <div className={`messages ${mainView === "workspace" ? "view-hidden" : ""}`}>
          {bootError && (
            <div className="msg error" role="alert">
              <div className="msg-role">backend недоступен</div>
              {bootError}
              {"\n\n"}Подними backend: uvicorn app.main:app --port 8787
            </div>
          )}

          {!bootError && messages.length === 0 && (
            <div className="empty-state">
              <div className="empty-signal" aria-hidden="true"><span /><span /><span /></div>
              <span className="eyebrow">Orchestration workspace</span>
              <h2>What should we build?</h2>
              <p>Claude plans and routes the work. Codex executes code. Every command, file and verification stays visible here.</p>
              <div className="quick-starts">
                {QUICK_STARTS.map((item) => (
                  <button key={item.label} onClick={() => applyQuickStart(item.prompt)}>
                    <svg viewBox="0 0 24 24" aria-hidden="true" className="icon"><path d="m5 19 14-14M10 5h9v9" /></svg>
                    <span>{item.label}</span>
                  </button>
                ))}
              </div>
              <div className="shortcut-line"><kbd>Ctrl K</kbd> focus composer <i /> <kbd>Ctrl P</kbd> command palette</div>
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
                className={`msg ${m.role === "user" ? "user" : m.role === "error" ? "error" : "agent"} ${m.meta?.runId ? "inspectable" : ""}`}
                data-engine={engineTag}
                role={m.role === "error" ? "alert" : m.meta?.runId ? "button" : undefined}
                tabIndex={m.meta?.runId ? 0 : undefined}
                aria-label={m.meta?.runId ? `Открыть работу run ${m.meta.runId}` : undefined}
                onClick={() => m.meta?.runId && inspectMessageRun(m.meta.runId)}
                onKeyDown={(event) => {
                  if (m.meta?.runId && (event.key === "Enter" || event.key === " ")) {
                    event.preventDefault();
                    inspectMessageRun(m.meta.runId);
                  }
                }}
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
                    {m.meta.runId && <span>run #{m.meta.runId} · открыть работу</span>}
                  </div>
                )}
              </div>
            );
          })}

          {busy && (
            <div className="live-run-card" role="status" aria-live="polite">
              <div className="live-run-head">
                <span className="live-run-icon"><span className="dot run" /></span>
                <div><strong>{run?.status === "queued" ? "Preparing execution" : run?.status === "pausing" ? "Pausing after current call" : run?.status === "paused" ? "Execution paused" : currentRunStep?.name || "Agent is working"}</strong><small>run #{run?.id || "…"} · {engine} · {loadLabel}</small></div>
                <button onClick={() => setMainView("workspace")}>Open workspace</button>
              </div>
              <div className="live-progress"><span style={{ width: `${runProgress}%` }} /></div>
              <div className="live-run-foot">
                <span>{run?.status === "paused" ? "Resume or stop from the Inspector" : currentRunStep?.detail || (run?.status === "queued" ? "Waiting for an execution slot" : "Streaming live activity")}</span>
                <span>{run?.activity?.length || 0} events · {run?.logs?.length || 0} log lines</span>
              </div>
            </div>
          )}
          <div ref={messagesEnd} />
        </div>

        {mainView === "workspace" && <WorkspaceConsole run={consoleRun} cwd={cwd} />}

        <div className={`composer ${busy ? "is-busy" : ""}`}>
          <div className="composer-label">
            <span>Task</span>
            <div className="composer-context">
              <small>{agentId === "__codex_direct__" ? "Codex execution" : "Claude orchestration"} · {sandbox}</small>
              <button className={`composer-capacity ${activeCapacity.tone}`} onClick={openUsage}>
                <i className={engine} />
                {activeCapacity.remaining == null ? `${engine} usage —` : `${engine} ${Math.round(activeCapacity.remaining)}% left`}
              </button>
            </div>
          </div>
          {attachments.length > 0 && (
            <div className="attachments">
              {attachments.map((a) => (
                <span className="chip" key={a.path} title={a.path}>
                  <svg viewBox="0 0 24 24" aria-hidden="true" className="icon">
                    {a.is_image ? (
                      <><rect x="3" y="4" width="18" height="16" rx="2" /><path d="m4 16 5-5 4 4 2-2 5 5" /><circle cx="16" cy="9" r="1.5" /></>
                    ) : (
                      <><path d="M6 2h9l4 4v16H6z" /><path d="M14 2v5h5" /></>
                    )}
                  </svg>
                  {a.name}
                  <button className="chip-x" onClick={() => removeAttachment(a.path)} aria-label={`Убрать ${a.name}`}>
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
            placeholder="Describe the outcome you want…"
            disabled={!!bootError}
          />

          {activeCapacity.shouldWarn && (
            <div className={`capacity-preflight ${activeCapacity.tone}`} role="status">
              <span>
                <strong>{engine === "claude" ? "Claude orchestration capacity is low" : "Codex execution capacity is low"}</strong>
                <small>{Math.round(activeCapacity.remaining)}% remains in the tightest active window. Conductor will not switch engines silently.</small>
              </span>
              <button onClick={() => onAgentChange(engine === "claude" ? "__codex_direct__" : "")}>Use {engine === "claude" ? "Codex direct" : "Claude auto"}</button>
            </div>
          )}

          {/* Workspace + role + provider-specific effort/mode controls. */}
          <div className="controls">
            <div className="ctrl workspace-ctrl">
              <label title="Папка, в которой работает агент (как рабочая папка в VS Code)">
                Workspace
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

            <div className="ctrl access-ctrl">
              <label title="Права этого конкретного прогона">Access</label>
              <select value={sandbox} onChange={(e) => setSandbox(e.target.value)}>
                <option value="read-only">только чтение</option>
                <option value="workspace-write">разрешить изменения</option>
              </select>
            </div>

            <div className="ctrl context-ctrl">
              <label>Context</label>
              <button
                className="attach-btn"
                onClick={() => fileInput.current?.click()}
                title="Прикрепить картинку/файл (Codex)"
                disabled={!!bootError}
              >
                <svg viewBox="0 0 24 24" aria-hidden="true" className="icon">
                  <path d="M8.5 12.5 14 7a3 3 0 0 1 4.2 4.2l-7.1 7.1a5 5 0 0 1-7.1-7.1l7.4-7.4" />
                </svg>
                attach
              </button>
              <input
                ref={fileInput}
                type="file"
                multiple
                style={{ display: "none" }}
                onChange={onFilesPicked}
              />
            </div>

            <div className="ctrl role-ctrl">
              <label>Role</label>
              <select value={agentId} onChange={(e) => onAgentChange(e.target.value)}>
                <option value="">Claude - оркестратор (auto)</option>
                <option value="__codex_direct__">Codex - исполнитель (direct)</option>
                {agents.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.name}
                  </option>
                ))}
              </select>
            </div>

            {advanced && (
              <>
                <div className="ctrl">
                  <label>Engine</label>
                  <select value={engine} onChange={(e) => onEngineChange(e.target.value)}>
                    {(caps?.engines ?? ["claude", "codex"]).map((e) => (
                      <option key={e} value={e}>{e}</option>
                    ))}
                  </select>
                </div>

                <div className="ctrl">
                  <label>Model</label>
                  <select value={model} onChange={(e) => onModelChange(e.target.value)}>
                    {engine === "claude" ? (
                      Object.keys(caps?.claude_models ?? { sonnet: 1, opus: 1 }).map((m) => (
                        <option key={m} value={m}>{m}</option>
                      ))
                    ) : (
                      <option value={caps?.codex_model ?? "gpt-5.6-sol"}>
                        {caps?.codex_model ?? "gpt-5.6-sol"}
                      </option>
                    )}
                  </select>
                </div>
              </>
            )}

            <div className={`ctrl effort-ctrl ${engine}`}>
              <label>Effort</label>
              <select
                className="effort-select"
                value={load}
                title={effortTitle(caps, engine, load)}
                onChange={(e) => {
                  const next = e.target.value;
                  setLoadByEngine((current) => ({ ...current, [engine]: next }));
                  setDialsOverridden(true);
                }}
              >
                {activeEffortOptions.map((option) => (
                  <option key={option.value} value={option.value}>{option.label}</option>
                ))}
              </select>
            </div>

            <div className={`ctrl runtime-mode-ctrl ${engine}`}>
              <label>Mode</label>
              {engine === "claude" ? (
                <button
                  type="button"
                  className={`mode-switch ${thinking ? "on" : ""}`}
                  aria-pressed={thinking}
                  title="Extended thinking - independent from Effort"
                  onClick={() => {
                    setThinking((value) => !value);
                    setDialsOverridden(true);
                  }}
                >
                  <i aria-hidden="true" /> Thinking <small>{thinking ? "On" : "Off"}</small>
                </button>
              ) : (
                <button
                  type="button"
                  className={`mode-switch ${speed === "fast" ? "on" : ""}`}
                  aria-pressed={speed === "fast"}
                  title="Codex Fast service tier"
                  onClick={() => {
                    setSpeed((value) => value === "fast" ? "standard" : "fast");
                    setDialsOverridden(true);
                  }}
                >
                  <i aria-hidden="true" /> Fast <small>{speed === "fast" ? "On" : "Off"}</small>
                </button>
              )}
            </div>

            {advanced && (
              <>
                <div className="ctrl">
                  <label title="Открывать видимое окно терминала на каждый прогон">
                    <input type="checkbox" checked={visibleConsole} onChange={(e) => setVisibleConsole(e.target.checked)} /> console
                  </label>
                </div>
              </>
            )}

            <span className="spacer" />
            <button className="settings-toggle" onClick={() => setAdvanced((value) => !value)}>
              <svg viewBox="0 0 24 24" aria-hidden="true" className="icon"><path d="M4 7h10m4 0h2M4 17h2m4 0h10M14 4v6M6 14v6" /></svg>
              {advanced ? "Less" : "More"}
            </button>
            <button className="send" onClick={send} disabled={busy || !prompt.trim() || !!bootError}>
              {busy ? "Running" : "Run"}
              <svg viewBox="0 0 24 24" aria-hidden="true" className="icon"><path d="m5 12 14-7-4 14-3-6z" /></svg>
            </button>
          </div>
        </div>
      </div>

      <InspectorPanel
        mobileOpen={mobilePane === "telemetry"}
        run={consoleRun}
        sessionCounts={sessionCounts}
        artifacts={runArtifactFiles}
        agents={agents}
        agentId={agentId}
        onSelectAgent={onAgentChange}
        onCreateAgent={() => setEditing({})}
        onEditAgent={setEditing}
        onOpenAgentMemory={openAgentMemory}
        agentScorecards={agentScorecards}
        knowledgeCandidates={knowledgeCandidates}
        knowledgeBusy={knowledgeBusy}
        knowledgeError={knowledgeError}
        onAcceptKnowledge={(candidate) => reviewKnowledge(candidate, "accept")}
        onRejectKnowledge={(candidate) => reviewKnowledge(candidate, "reject")}
        runEvaluation={runEvaluation}
        evaluationBusy={evaluationBusy}
        evaluationError={evaluationError}
        onEvaluateRun={evaluateCurrentRun}
        mcpServers={mcpServers}
        health={health}
        providerUsage={providerUsage}
        providerUsageError={providerUsageError}
        providerUsageRefreshing={providerUsageRefreshing}
        onRefreshProviderUsage={() => refreshProviderUsage(true)}
        onExport={exportBackup}
        onPauseRun={pauseActiveRun}
        onResumeRun={resumeActiveRun}
        onCancelRun={cancelActiveRun}
        onRetryRun={retryActiveRun}
        controlBusy={runControlBusy}
        tab={inspectorTab}
        onTabChange={setInspectorTab}
      />

      {mobilePane && (
        <button className="mobile-scrim" onClick={() => setMobilePane(null)} aria-label="Закрыть панель" />
      )}

      <CommandPalette open={paletteOpen} items={commandItems} onClose={() => setPaletteOpen(false)} />

      {editing && (
        <AgentForm
          agent={editing.id ? editing : null}
          caps={caps}
          onSave={saveAgent}
          onDelete={deleteAgent}
          onCancel={() => setEditing(null)}
        />
      )}

      {memoryAgent && (
        <div className="modal-backdrop" onClick={() => setMemoryAgent(null)}>
          <div className="modal memory-modal" onClick={(e) => e.stopPropagation()}>
            <div className="modal-head">
              <h2>Память: {memoryAgent.name}</h2>
              <button className="icon-btn" onClick={() => setMemoryAgent(null)} title="Закрыть">
                ×
              </button>
            </div>
            <div className="modal-body">
              <div className="memory-content">
                {memoryAgent.loading ? "загрузка…" : memoryAgent.memory || "Память пока пуста."}
              </div>
              <label className="field">
                <span>Новый факт или правило</span>
                <textarea
                  value={memoryNote}
                  onChange={(e) => setMemoryNote(e.target.value)}
                  rows={4}
                  placeholder="Короткая проверенная заметка для будущих запусков"
                />
              </label>
              {memoryError && <div className="form-error">{memoryError}</div>}
            </div>
            <div className="modal-foot">
              <button className="danger" onClick={clearCurrentAgentMemory} disabled={memoryBusy || !memoryAgent.memory}>
                Очистить
              </button>
              <span className="spacer" />
              <button onClick={() => setMemoryAgent(null)} disabled={memoryBusy}>Закрыть</button>
              <button className="send" onClick={appendAgentMemory} disabled={memoryBusy || !memoryNote.trim()}>
                {memoryBusy ? "…" : "Добавить"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
