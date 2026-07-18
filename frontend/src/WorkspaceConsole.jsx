import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import * as api from "./api.js";
import { isRunning } from "./runState.js";
import { describeEvent, formatActorCounts, summarizeActivity } from "./activitySummary.js";

const ICONS = {
  command: <><rect x="3" y="4" width="18" height="16" rx="2" /><path d="m7 9 3 3-3 3m6 0h4" /></>,
  error: <><circle cx="12" cy="12" r="9" /><path d="m9 9 6 6m0-6-6 6" /></>,
  file: <><path d="M6 2h9l4 4v16H6z" /><path d="M14 2v5h5" /></>,
  folder: <><path d="M3 6h7l2 2h9v11H3z" /></>,
  message: <><path d="M4 5h16v12H9l-5 4z" /></>,
  reasoning: <><circle cx="12" cy="12" r="9" /><path d="M9.5 9a2.7 2.7 0 1 1 4.1 2.3c-1 .6-1.6 1.1-1.6 2.2M12 17h.01" /></>,
  status: <><circle cx="12" cy="12" r="9" /><path d="M12 8v4l3 2" /></>,
  tool: <><path d="m14 6 4-4 4 4-4 4M4 14l6 6m0-6-6 6" /><path d="M8 16 16 8" /></>,
  tool_result: <><path d="M5 4h14v16H5zM8 9h8M8 13h6" /></>,
};

function Icon({ kind }) {
  return <svg viewBox="0 0 24 24" aria-hidden="true" className="icon">{ICONS[kind] || ICONS.status}</svg>;
}

function timestamp(ts) {
  if (!ts) return "";
  return new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

const PHASE_LABELS = {
  planning: "Планирование",
  verification: "Проверка",
  synthesis: "Сборка ответа",
  direct: "Прямой запуск",
  queue: "Очередь",
  control: "Управление",
  learning: "Обучение",
};

function phaseLabel(phase) {
  if (!phase) return "Рабочая сессия";
  return PHASE_LABELS[phase] || phase.replaceAll(/[-_]/g, " ");
}

function statusLabel(status) {
  if (status === "running") return "Активен";
  if (status === "error") return "Ошибка";
  return "Готово";
}

function engineLabel(engine) {
  if (!engine) return "engine";
  if (engine === "local") return "Local";
  return engine.charAt(0).toUpperCase() + engine.slice(1);
}

function DiffView({ text }) {
  const lines = (text || "").split("\n");
  return (
    <div className="code-view diff-view">
      {lines.map((line, index) => {
        const kind = line.startsWith("+") && !line.startsWith("+++")
          ? "add"
          : line.startsWith("-") && !line.startsWith("---")
            ? "remove"
            : line.startsWith("@@")
              ? "hunk"
              : line.startsWith("diff ") || line.startsWith("+++") || line.startsWith("---")
                ? "header"
                : "";
        return <div className={`code-line ${kind}`} key={`${index}:${line}`}><span>{index + 1}</span><code>{line || " "}</code></div>;
      })}
    </div>
  );
}

function FileView({ content, focusLine }) {
  return (
    <div className="code-view">
      {(content || "").split("\n").map((line, index) => (
        <div className={`code-line ${focusLine === index + 1 ? "focus" : ""}`} key={index}><span>{index + 1}</span><code>{line || " "}</code></div>
      ))}
    </div>
  );
}

export default function WorkspaceConsole({ run, cwd }) {
  const effectiveCwd = run?.params?.cwd || cwd || "";
  const [mode, setMode] = useState("activity");
  const [directory, setDirectory] = useState("");
  const [tree, setTree] = useState([]);
  const [changes, setChanges] = useState([]);
  const [isGit, setIsGit] = useState(true);
  const [selectedActivity, setSelectedActivity] = useState(null);
  const [viewer, setViewer] = useState({ type: "empty", title: "Выбери событие или файл" });
  const [error, setError] = useState(null);
  const [refreshing, setRefreshing] = useState(false);
  const [follow, setFollow] = useState(true);
  const [actorFilter, setActorFilter] = useState("");
  const [copied, setCopied] = useState(false);
  const [listQuery, setListQuery] = useState("");
  const [searchMatches, setSearchMatches] = useState([]);
  const [searching, setSearching] = useState(false);
  const [checks, setChecks] = useState([]);
  const [verificationRun, setVerificationRun] = useState(null);
  const verificationSubscription = useRef(null);
  const viewerEnd = useRef(null);

  const activity = useMemo(() => run?.activity || [], [run?.activity]);
  const runFiles = useMemo(
    () => new Set([
      ...(run?.result?.artifacts?.changed_files || []),
      ...(run?.steps || []).flatMap((step) => step.artifacts?.changed_files || []),
    ]),
    [run?.result?.artifacts, run?.steps]
  );
  const actorSummary = useMemo(
    () => summarizeActivity(activity, { running: isRunning(run) }),
    [activity, run?.status]
  );
  const agentActors = useMemo(
    () => actorSummary
      .filter((actor) => actor.name !== "system")
      .sort((left, right) => {
        const priority = { running: 0, error: 1, done: 2 };
        return priority[left.status] - priority[right.status] || left.startedTs - right.startedTs;
      }),
    [actorSummary]
  );
  const taskByPhase = useMemo(
    () => new Map((run?.plan?.steps || []).map((step) => [step.id, step.task])),
    [run?.plan?.steps]
  );
  const activeActorCount = agentActors.filter((actor) => actor.status === "running").length;
  const visibleActivity = useMemo(
    () => actorFilter
      ? activity.filter((event) => (event.agent || event.engine || "system") === actorFilter)
      : activity,
    [activity, actorFilter]
  );
  const liveViewerPath = ["diff", "file"].includes(viewer.type) ? viewer.title : "";
  const liveViewerType = liveViewerPath ? viewer.type : "";
  const normalizedQuery = listQuery.trim().toLocaleLowerCase();
  const workspaceRunning = isRunning(run) || isRunning(verificationRun);
  const visibleChanges = normalizedQuery
    ? changes.filter((change) => change.path.toLocaleLowerCase().includes(normalizedQuery))
    : changes;
  const visibleTree = normalizedQuery
    ? tree.filter((entry) => entry.name.toLocaleLowerCase().includes(normalizedQuery))
    : tree;

  const refreshWorkspace = useCallback(async () => {
    setRefreshing(true);
    try {
      const previewRequest = liveViewerType === "diff"
        ? api.getWorkspaceDiff(effectiveCwd, liveViewerPath)
        : liveViewerType === "file"
          ? api.getWorkspaceFile(effectiveCwd, liveViewerPath)
          : Promise.resolve(null);
      const treeRequest = mode === "files"
        ? api.getWorkspaceTree(effectiveCwd, directory)
        : Promise.resolve(null);
      const [status, listing, preview] = await Promise.all([
        api.getWorkspaceStatus(effectiveCwd),
        treeRequest,
        previewRequest,
      ]);
      setChanges(status.changes || []);
      setIsGit(status.is_git !== false);
      if (listing) setTree(listing.entries || []);
      if (preview && liveViewerType === "diff") {
        setViewer({ type: "diff", title: liveViewerPath, content: preview.diff, truncated: preview.truncated });
      } else if (preview && liveViewerType === "file") {
        setViewer((current) => ({
          type: "file",
          title: liveViewerPath,
          content: preview.content,
          language: preview.language,
          line: current.line,
        }));
      }
      setError(null);
    } catch (err) {
      setError(err.message);
    } finally {
      setRefreshing(false);
    }
  }, [effectiveCwd, directory, liveViewerPath, liveViewerType, mode]);

  useEffect(() => {
    setDirectory("");
    setViewer({ type: "empty", title: "Выбери событие или файл" });
    setSelectedActivity(null);
    setFollow(true);
    setSearchMatches([]);
  }, [effectiveCwd]);

  useEffect(() => {
    setActorFilter("");
    setSelectedActivity(null);
    setViewer({ type: "empty", title: "Выбери событие или файл" });
    setFollow(true);
  }, [run?.id]);

  useEffect(() => {
    refreshWorkspace();
  }, [refreshWorkspace]);

  useEffect(() => {
    let active = true;
    api.getVerificationChecks(effectiveCwd)
      .then((result) => {
        if (active) setChecks(result.checks || []);
      })
      .catch((err) => {
        if (active) setError(err.message);
      });
    return () => { active = false; };
  }, [effectiveCwd]);

  useEffect(() => {
    if (mode !== "files" || listQuery.trim().length < 2) {
      setSearchMatches([]);
      setSearching(false);
      return undefined;
    }
    let active = true;
    setSearching(true);
    const timer = window.setTimeout(() => {
      api.searchWorkspace(effectiveCwd, listQuery.trim())
        .then((result) => {
          if (active) {
            setSearchMatches(result.matches || []);
            setError(null);
          }
        })
        .catch((err) => {
          if (active) setError(err.message);
        })
        .finally(() => {
          if (active) setSearching(false);
        });
    }, 280);
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [effectiveCwd, listQuery, mode]);

  useEffect(() => () => verificationSubscription.current?.(), []);

  useEffect(() => {
    const views = { Digit1: "activity", Digit2: "changes", Digit3: "files", Digit4: "checks" };
    const onKeyDown = (event) => {
      if (!event.altKey || !views[event.code]) return;
      event.preventDefault();
      setMode(views[event.code]);
      setListQuery("");
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  useEffect(() => {
    if (!workspaceRunning) return undefined;
    const timer = window.setInterval(refreshWorkspace, 1600);
    return () => window.clearInterval(timer);
  }, [workspaceRunning, refreshWorkspace]);

  useEffect(() => {
    if (!follow || !visibleActivity.length) return;
    const latest = visibleActivity[visibleActivity.length - 1];
    setSelectedActivity(latest);
    setViewer({ type: "activity", title: latest.title, content: latest.detail, event: latest });
  }, [visibleActivity, follow]);

  useEffect(() => {
    if (viewer.type === "terminal") viewerEnd.current?.scrollIntoView({ block: "end" });
  }, [viewer.type, viewer.content]);

  const inspectActivity = (event) => {
    setFollow(false);
    setSelectedActivity(event);
    setViewer({ type: "activity", title: event.title, content: event.detail, event });
  };

  const inspectActor = (actor) => {
    if (actorFilter === actor.name) {
      setActorFilter("");
      return;
    }
    setActorFilter(actor.name);
    if (actor.lastEvent) inspectActivity(actor.lastEvent);
  };

  const inspectChange = async (change) => {
    setError(null);
    setViewer({ type: "loading", title: change.path });
    try {
      const result = await api.getWorkspaceDiff(effectiveCwd, change.path);
      setViewer({ type: "diff", title: change.path, content: result.diff, truncated: result.truncated });
    } catch (err) {
      setViewer({ type: "error", title: change.path, content: err.message });
    }
  };

  const inspectFile = async (entry) => {
    if (entry.kind === "directory") {
      setDirectory(entry.path);
      return;
    }
    setError(null);
    setViewer({ type: "loading", title: entry.path });
    try {
      const result = await api.getWorkspaceFile(effectiveCwd, entry.path);
      setViewer({ type: "file", title: entry.path, content: result.content, language: result.language, line: entry.line });
    } catch (err) {
      setViewer({ type: "error", title: entry.path, content: err.message });
    }
  };

  const parentDirectory = () => {
    const parts = directory.split("/").filter(Boolean);
    parts.pop();
    setDirectory(parts.join("/"));
  };

  const runCheck = async (check) => {
    if (isRunning(verificationRun)) {
      setViewer({
        type: "terminal",
        title: verificationRun.params?.check || "Verification",
        content: (verificationRun.logs || []).join("\n"),
        runId: verificationRun.id,
      });
      return;
    }
    setError(null);
    try {
      const job = await api.startVerification({ cwd: effectiveCwd || undefined, check: check.id });
      setVerificationRun(job);
      setViewer({ type: "terminal", title: check.label, content: "Queued…", runId: job.id });
      verificationSubscription.current?.();
      verificationSubscription.current = api.streamRun(
        job.id,
        (snapshot) => {
          setVerificationRun(snapshot);
          setViewer((current) => current.type === "terminal" && current.runId === snapshot.id
            ? { ...current, content: (snapshot.logs || []).join("\n") }
            : current);
        },
        (snapshot) => {
          setVerificationRun(snapshot);
          verificationSubscription.current = null;
        }
      );
    } catch (err) {
      setError(err.message);
    }
  };

  const cancelVerification = async () => {
    if (!verificationRun?.id) return;
    try {
      await api.cancelRun(verificationRun.id);
    } catch (err) {
      setError(err.message);
    }
  };

  const copyViewer = async () => {
    if (!viewer.content) return;
    try {
      await navigator.clipboard.writeText(viewer.content);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1200);
    } catch {
      setError("Browser не разрешил доступ к clipboard.");
    }
  };

  return (
    <section className="workspace-console" aria-label="Workspace Console">
      <div className="workspace-console-head">
        <div>
          <span className={`dot ${workspaceRunning ? "run" : run?.status === "done" || verificationRun?.status === "done" ? "ok" : ""}`} />
          <strong>Workspace Console</strong>
          <span className="workspace-path" title={effectiveCwd || "Workbench root"}>{effectiveCwd || "Workbench root"}</span>
        </div>
        <div className="workspace-head-actions">
          <span className="console-stat">{activity.length} events</span>
          <span className="console-stat">{changes.length} changes</span>
          <button className="icon-btn console-refresh" onClick={refreshWorkspace} disabled={refreshing} aria-label="Обновить workspace">
            <svg viewBox="0 0 24 24" aria-hidden="true" className="icon"><path d="M20 7v5h-5M4 17v-5h5" /><path d="M18 12a6 6 0 0 0-10-4L4 12m2 0a6 6 0 0 0 10 4l4-4" /></svg>
          </button>
        </div>
      </div>

      <section className="agent-board" aria-labelledby="agent-board-title">
        <div className="agent-board-head">
          <div>
            <span className="eyebrow">LIVE ORCHESTRATION</span>
            <strong id="agent-board-title">Агенты в работе</strong>
          </div>
          <div className="agent-board-summary" aria-live="polite">
            <span><b>{activeActorCount}</b> активно</span>
            <span><b>{agentActors.length - activeActorCount}</b> завершено</span>
            <button className={!actorFilter ? "active" : ""} onClick={() => setActorFilter("")}>Все события</button>
          </div>
        </div>

        <div className="agent-islands" aria-label="Агенты текущего run">
          {agentActors.map((actor) => {
            const task = taskByPhase.get(actor.phase);
            return (
              <button
                key={actor.name}
                className={`agent-island ${actor.status} ${actorFilter === actor.name ? "selected" : ""}`}
                onClick={() => inspectActor(actor)}
                aria-pressed={actorFilter === actor.name}
                aria-label={`${actor.name}: ${statusLabel(actor.status)}. ${actor.currentAction}`}
              >
                <span className={`agent-avatar ${actor.engine || "unknown"}`} aria-hidden="true">
                  {actor.name.slice(0, 2).toUpperCase()}
                </span>
                <span className="agent-island-main">
                  <span className="agent-island-topline">
                    <strong>{actor.name}</strong>
                    <span className={`agent-state ${actor.status}`}>
                      <i className={`dot ${actor.status === "error" ? "err" : actor.status === "running" ? "run" : "ok"}`} />
                      {statusLabel(actor.status)}
                    </span>
                  </span>
                  <span className="agent-meta">
                    <b className={`engine-badge ${actor.engine || "unknown"}`}>{engineLabel(actor.engine)}</b>
                    <span>{phaseLabel(actor.phase)}</span>
                  </span>
                  <span className="agent-action-label">{actor.status === "running" ? "Сейчас делает" : "Последнее действие"}</span>
                  <span className="agent-action">{actor.currentAction || "Ожидает следующее действие"}</span>
                  {task && <span className="agent-task" title={task}>{task}</span>}
                  <span className="agent-island-foot">
                    <span>{formatActorCounts(actor.counts) || `${actor.eventCount} событий`}</span>
                    <time>{timestamp(actor.lastTs)}</time>
                  </span>
                </span>
              </button>
            );
          })}
          {!agentActors.length && (
            <div className="agent-board-empty">
              <Icon kind="reasoning" />
              <span><strong>Агенты появятся здесь после старта run</strong><small>Conductor покажет роль, модель, этап и текущее действие каждого.</small></span>
            </div>
          )}
        </div>
      </section>

      <div className="workspace-console-body">
        <aside className="console-rail">
          <div className="console-tabs" role="tablist" aria-label="Workspace views">
            {[
              ["activity", "Activity", activity.length],
              ["changes", "Changes", changes.length],
              ["files", "Files", tree.length],
              ["checks", "Checks", checks.length],
            ].map(([id, label, count], index) => (
              <button key={id} role="tab" aria-selected={mode === id} className={mode === id ? "active" : ""} title={`Alt+${index + 1}`} onClick={() => { setMode(id); setListQuery(""); }}>
                {label}<span>{count}</span>
              </button>
            ))}
          </div>

          <div className="console-list">
            {mode === "activity" && (
              <>
                <div className="console-list-tools">
                  <span>{run ? `run #${run.id}` : "нет выбранного run"}</span>
                  <button className={follow ? "active" : ""} onClick={() => setFollow((value) => !value)}>follow live</button>
                </div>
                {!activity.length && <div className="console-empty">Structured activity появится при следующем запуске агента.</div>}
                {visibleActivity.map((event) => (
                  <button
                    className={`activity-row ${selectedActivity?.seq === event.seq ? "selected" : ""}`}
                    key={event.seq}
                    onClick={() => inspectActivity(event)}
                  >
                    <span className={`activity-icon ${event.kind}`}><Icon kind={event.kind} /></span>
                    <span className="activity-copy">
                      <strong>{describeEvent(event)}</strong>
                      <small>{event.agent || event.engine || "system"}{event.phase ? ` · ${phaseLabel(event.phase)}` : ""} · {event.title}</small>
                    </span>
                    <time>{timestamp(event.ts)}</time>
                  </button>
                ))}
              </>
            )}

            {mode === "changes" && (
              <>
                <div className="console-filter"><input value={listQuery} onChange={(event) => setListQuery(event.target.value)} placeholder="Filter changed files" aria-label="Фильтр изменённых файлов" /></div>
                {!isGit && <div className="console-empty">Этот workspace не является Git repository.</div>}
                {isGit && !changes.length && <div className="console-empty">Working tree clean.</div>}
                {visibleChanges.map((change) => (
                  <button className="file-row" key={`${change.status}:${change.path}`} onClick={() => inspectChange(change)}>
                    <span className={`change-code ${change.untracked ? "new" : change.staged ? "staged" : "modified"}`}>{change.status.trim() || "M"}</span>
                    <span title={change.path}>{change.path}</span>
                    {runFiles.has(change.path) && <small className="run-file-badge">this run</small>}
                  </button>
                ))}
              </>
            )}

            {mode === "files" && (
              <>
                <div className="console-list-tools">
                  <button onClick={parentDirectory} disabled={!directory}>← up</button>
                  <span title={directory}>{directory || "/"}</span>
                </div>
                <div className="console-filter"><input value={listQuery} onChange={(event) => setListQuery(event.target.value)} placeholder="Search workspace (2+ chars)" aria-label="Поиск по workspace" /></div>
                {normalizedQuery.length >= 2 ? (
                  <>
                    {searching && <div className="console-empty">Поиск по коду…</div>}
                    {!searching && !searchMatches.length && <div className="console-empty">Совпадений нет.</div>}
                    {searchMatches.map((match) => (
                      <button className="file-row search-row" key={`${match.path}:${match.line}`} onClick={() => inspectFile({ ...match, kind: "file" })}>
                        <span className="search-line">{match.line}</span>
                        <span title={`${match.path}:${match.line}`}><strong>{match.path}</strong><small>{match.preview}</small></span>
                      </button>
                    ))}
                  </>
                ) : (
                  <>
                    {!tree.length && <div className="console-empty">Папка пуста.</div>}
                    {visibleTree.map((entry) => (
                      <button className="file-row" key={entry.path} onClick={() => inspectFile(entry)}>
                        <span className="file-kind"><Icon kind={entry.kind === "directory" ? "folder" : "file"} /></span>
                        <span title={entry.path}>{entry.name}{entry.kind === "directory" ? "/" : ""}</span>
                        {entry.kind === "file" && <small>{entry.language}</small>}
                      </button>
                    ))}
                  </>
                )}
              </>
            )}

            {mode === "checks" && (
              <>
                <div className="console-list-tools">
                  <span>{verificationRun ? `${verificationRun.status} · run #${verificationRun.id}` : "project verification"}</span>
                  {isRunning(verificationRun) && <button className="danger" onClick={cancelVerification}>cancel</button>}
                </div>
                {!checks.length && <div className="console-empty">Для этого workspace не найдены test/build/lint scripts или pytest.</div>}
                {checks.map((check) => {
                  const active = isRunning(verificationRun) && verificationRun.params?.check === check.id;
                  const latest = verificationRun?.params?.check === check.id ? verificationRun.status : null;
                  const state = active ? "running" : latest === "done" ? "passed" : latest === "error" ? "failed" : "run";
                  return (
                    <button className={`check-row ${active ? "active" : ""} ${latest || ""}`} key={check.id} onClick={() => runCheck(check)}>
                      <span className={`activity-icon ${active ? "command" : "tool_result"}`}><Icon kind={active ? "command" : "tool_result"} /></span>
                      <span>
                        <strong>{check.label}</strong>
                        <small>{check.cwd} · {check.command}</small>
                      </span>
                      <b>{state}</b>
                    </button>
                  );
                })}
              </>
            )}
          </div>
        </aside>

        <div className="console-viewer">
          <div className="viewer-head">
            <span>{viewer.title}</span>
            {viewer.event && <span className="badge">{viewer.event.kind}</span>}
            {viewer.language && <span className="badge">{viewer.language}</span>}
            {viewer.content && (
              <button className="viewer-copy" onClick={copyViewer} aria-label="Скопировать содержимое">
                <svg viewBox="0 0 24 24" aria-hidden="true" className="icon"><rect x="8" y="8" width="12" height="12" rx="2" /><path d="M16 8V4H4v12h4" /></svg>
                {copied ? "copied" : "copy"}
              </button>
            )}
          </div>
          <div className="viewer-body">
            {viewer.type === "diff" && (viewer.content ? <DiffView text={viewer.content} /> : <div className="console-empty">Для файла нет текстового diff.</div>)}
            {viewer.type === "file" && <FileView content={viewer.content} focusLine={viewer.line} />}
            {viewer.type === "activity" && <pre className="activity-detail">{viewer.content || "Событие без дополнительного вывода."}</pre>}
            {viewer.type === "terminal" && <pre className="activity-detail terminal-output">{viewer.content || "Ожидание вывода…"}</pre>}
            {viewer.type === "loading" && <div className="console-empty">Загрузка…</div>}
            {viewer.type === "error" && <div className="console-error">{viewer.content}</div>}
            {viewer.type === "empty" && (
              <div className="viewer-placeholder">
                <Icon kind="command" />
                <strong>Работа агента будет здесь</strong>
                <span>Команды, tool calls, code, files и diff остаются внутри Conductor.</span>
              </div>
            )}
            <div ref={viewerEnd} />
          </div>
          {viewer.truncated && <div className="viewer-warning">Diff обрезан для производительности.</div>}
          {error && <div className="viewer-warning error" role="alert">{error}</div>}
        </div>
      </div>
    </section>
  );
}
