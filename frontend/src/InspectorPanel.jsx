import { useEffect, useMemo, useState } from "react";
import { isRunning } from "./runState.js";

function StatusMark({ status }) {
  const tone = status === "done" ? "ok" : status === "error" || status === "cancelled" ? "err" : status ? "run" : "";
  return <span className={`dot ${tone}`} aria-hidden="true" />;
}

function formatMetric(key, value) {
  if (value == null) return "—";
  if (key.includes("cost") && typeof value === "number") return `$${value.toFixed(4)}`;
  return new Intl.NumberFormat("en-US", { notation: Number(value) > 99_999 ? "compact" : "standard" }).format(value);
}

export default function InspectorPanel({
  mobileOpen,
  run,
  sessionCounts,
  artifacts,
  agents,
  agentId,
  onSelectAgent,
  onCreateAgent,
  onEditAgent,
  onOpenAgentMemory,
  mcpServers,
  health,
  onExport,
  tab,
  onTabChange,
}) {
  const [, setTick] = useState(0);
  const steps = run?.steps || [];
  const completed = steps.filter((step) => step.status === "done").length;
  const progress = steps.length ? Math.round((completed / steps.length) * 100) : isRunning(run) ? 8 : run?.status === "done" ? 100 : 0;
  const duration = run?.started_at
    ? Math.max(0, (run.finished_at ?? Date.now() / 1000) - run.started_at)
    : null;
  const primaryMetrics = useMemo(() => [
    ["input", run?.counts?.input_tokens],
    ["output", run?.counts?.output_tokens],
    ["cost", run?.counts?.total_cost_usd ?? run?.counts?.cost_usd],
  ], [run?.counts]);

  useEffect(() => {
    if (!isRunning(run)) return undefined;
    const timer = window.setInterval(() => setTick((value) => value + 1), 1000);
    return () => window.clearInterval(timer);
  }, [run]);

  return (
    <aside className={`panel ${mobileOpen ? "mobile-open" : ""}`} aria-label="Inspector">
      <div className="inspector-head">
        <div>
          <span className="eyebrow">Inspector</span>
          <strong>{tab === "run" ? "Run intelligence" : tab === "agents" ? "Agent roster" : "System status"}</strong>
        </div>
        <span className={`system-orb ${health?.ok ? "online" : "offline"}`} title={health?.ok ? "Backend online" : "Backend offline"} />
      </div>

      <div className="inspector-tabs" role="tablist" aria-label="Inspector sections">
        {[["run", "Run"], ["agents", `Agents ${agents.length}`], ["system", "System"]].map(([id, label]) => (
          <button key={id} role="tab" aria-selected={tab === id} className={tab === id ? "active" : ""} onClick={() => onTabChange(id)}>{label}</button>
        ))}
      </div>

      <div className="inspector-body">
        {tab === "run" && (
          <>
            {!run ? (
              <div className="inspector-empty">
                <span className="empty-orbit"><i /><i /><i /></span>
                <strong>No active run</strong>
                <span>Start a task to see live steps, usage and artifacts.</span>
              </div>
            ) : (
              <>
                <section className="run-overview">
                  <div className="run-overview-top">
                    <div className="run-identity">
                      <StatusMark status={run.status} />
                      <div><strong>Run #{run.id}</strong><small>{run.type || run.params?.engine || "agent task"}</small></div>
                    </div>
                    <span className={`status-chip ${run.status}`}>{run.status}</span>
                  </div>
                  <div className="run-progress"><span style={{ width: `${progress}%` }} /></div>
                  <div className="run-overview-foot">
                    <span>{steps.length ? `${completed}/${steps.length} steps` : "initializing"}</span>
                    <span>{duration == null ? "—" : `${duration.toFixed(1)}s`}</span>
                  </div>
                </section>

                <section className="metric-grid" aria-label="Run metrics">
                  {primaryMetrics.map(([key, value]) => (
                    <div className="metric-card" key={key}><span>{key}</span><strong>{formatMetric(key, value)}</strong></div>
                  ))}
                </section>

                {steps.length > 0 && (
                  <section className="inspector-section">
                    <div className="section-title"><span>Execution plan</span><b>{progress}%</b></div>
                    <div className="step-timeline">
                      {steps.map((step, index) => (
                        <div className={`timeline-step ${step.status}`} key={`${step.name}:${index}`}>
                          <span className="timeline-node"><StatusMark status={step.status} /></span>
                          <div><strong>{step.name}</strong>{step.detail && <small>{step.detail}</small>}</div>
                        </div>
                      ))}
                    </div>
                  </section>
                )}

                {artifacts.length > 0 && (
                  <section className="inspector-section">
                    <div className="section-title"><span>Changed files</span><b>{artifacts.length}</b></div>
                    <div className="artifact-list">{artifacts.map((path) => <div key={path}>{path}</div>)}</div>
                  </section>
                )}

                {run.logs?.length > 0 && (
                  <details className="inspector-details">
                    <summary>Raw output <span>{run.logs.length} lines</span></summary>
                    <pre className="logs">{run.logs.join("\n")}</pre>
                  </details>
                )}
              </>
            )}

            {Object.keys(sessionCounts).length > 0 && (
              <section className="inspector-section session-section">
                <div className="section-title"><span>Session totals</span></div>
                {Object.entries(sessionCounts).map(([key, value]) => (
                  <div className="kv" key={key}><span>{key.replace(/_/g, " ")}</span><span>{formatMetric(key, value)}</span></div>
                ))}
              </section>
            )}
          </>
        )}

        {tab === "agents" && (
          <section className="agent-inspector">
            <div className="inspector-toolbar">
              <span>{agents.length} available roles</span>
              <button className="compact-action" onClick={onCreateAgent}>New agent</button>
            </div>
            {agents.map((agent) => (
              <div className={`agent-card ${agentId === agent.id ? "selected" : ""}`} key={`${agent.engine}:${agent.id}`}>
                <button className="agent-card-main" onClick={() => onSelectAgent(agent.id)}>
                  <span className={`agent-avatar ${agent.engine}`}>{agent.name.slice(0, 1).toUpperCase()}</span>
                  <span><strong>{agent.name}</strong><small>{agent.description || "No description"}</small></span>
                  <span className="badge">{agent.engine}</span>
                </button>
                <div className="agent-card-actions">
                  <button onClick={(event) => onOpenAgentMemory(agent, event)}>Memory</button>
                  {agent.editable && <button onClick={() => onEditAgent(agent)}>Edit</button>}
                </div>
              </div>
            ))}
          </section>
        )}

        {tab === "system" && (
          <>
            <section className="system-hero">
              <span className={`system-orb ${health?.ok ? "online" : "offline"}`} />
              <div><strong>{health?.ok ? "All systems operational" : "Backend unavailable"}</strong><small>Local Conductor runtime</small></div>
            </section>
            <section className="inspector-section">
              <div className="section-title"><span>Runtime</span></div>
              <div className="kv"><span>backend</span><span>{health?.ok ? "online" : "offline"}</span></div>
              <div className="kv"><span>engines</span><span>{health?.engines?.join(", ") || "—"}</span></div>
            </section>
            <section className="inspector-section">
              <div className="section-title"><span>MCP connections</span><b>{mcpServers.length}</b></div>
              {mcpServers.length ? mcpServers.map((server) => (
                <div className="connection-row" key={`${server.engine}:${server.name}`}>
                  <StatusMark status={server.connected ? "done" : "error"} />
                  <span>{server.name}</span>
                  <small>{server.engine}</small>
                </div>
              )) : <div className="inspector-note">No MCP connections reported.</div>}
            </section>
            <section className="inspector-section">
              <button className="system-action" onClick={onExport}>Export workspace backup</button>
            </section>
          </>
        )}
      </div>
    </aside>
  );
}
