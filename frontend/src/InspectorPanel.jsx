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

function formatPlan(provider) {
  if (!provider?.plan) return "Account plan";
  if (provider.id === "claude") return `Claude ${provider.plan}`;
  if (provider.plan === "prolite") return "ChatGPT account";
  return provider.plan.replaceAll("_", " ");
}

function formatReset(value) {
  if (!value) return "window inactive";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "reset time unavailable";
  return `resets ${date.toLocaleString(undefined, {
    weekday: "short",
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  })}`;
}

function ProviderUsage({ snapshot, error, refreshing, onRefresh }) {
  const providers = snapshot?.providers || [];
  return (
    <section className="usage-center" aria-labelledby="usage-center-title">
      <div className="usage-center-head">
        <div>
          <span className="eyebrow">Account capacity</span>
          <strong id="usage-center-title">Provider usage</strong>
          <small>Live remaining windows from your local provider sessions.</small>
        </div>
        <button className="usage-refresh" onClick={onRefresh} disabled={refreshing}>
          <svg viewBox="0 0 24 24" aria-hidden="true" className={`icon ${refreshing ? "spinning" : ""}`}><path d="M20 7v5h-5M4 17v-5h5" /><path d="M18.5 9A7 7 0 0 0 6 6.5L4 9m2 6a7 7 0 0 0 12 2.5L20 15" /></svg>
          {refreshing ? "Checking" : "Refresh"}
        </button>
      </div>

      {error && <div className="usage-global-error" role="alert">{error}</div>}
      {!providers.length && !error && (
        <div className="usage-loading"><span className="dot run" />Reading Claude and Codex limits…</div>
      )}

      <div className="provider-list">
        {providers.map((provider) => (
          <article className={`provider-card ${provider.id}`} key={provider.id}>
            <div className="provider-head">
              <span className={`provider-glyph ${provider.id}`}>{provider.id === "claude" ? "C" : "X"}</span>
              <div>
                <strong>{provider.label}</strong>
                <small>{formatPlan(provider)} · {provider.source}</small>
              </div>
              <span className={`provider-capacity ${provider.status}`}>
                {provider.remaining_percent == null ? "—" : `${Math.round(provider.remaining_percent)}% left`}
              </span>
            </div>

            {provider.status !== "available" ? (
              <div className="provider-error">
                <strong>Usage unavailable</strong>
                <span>{provider.error || `Open ${provider.label} and check /usage.`}</span>
              </div>
            ) : (
              <div className="usage-windows">
                {(provider.windows || []).map((window) => (
                  <div className={`usage-window ${window.active ? "" : "inactive"}`} key={window.id}>
                    <div className="usage-window-head">
                      <span>{window.label}</span>
                      <strong>{Math.round(window.remaining_percent)}% left</strong>
                    </div>
                    <div className="usage-track" aria-label={`${window.label}: ${window.remaining_percent}% remaining`}>
                      <span style={{ width: `${window.remaining_percent}%` }} />
                    </div>
                    <div className="usage-window-meta">
                      <span>{Math.round(window.used_percent)}% used</span>
                      <span>{formatReset(window.resets_at)}</span>
                    </div>
                  </div>
                ))}
                {!provider.windows?.length && <div className="provider-error"><span>No numeric windows reported.</span></div>}
              </div>
            )}

            {provider.id === "codex" && provider.account_usage?.lifetime_tokens != null && (
              <>
                {provider.account_usage.daily?.length > 0 && (
                  <div className="usage-history" aria-label="Recent Codex account token activity">
                    <div className="usage-history-head"><span>Recent token activity</span><b>{formatMetric("tokens", provider.account_usage.daily.reduce((sum, day) => sum + (day.tokens || 0), 0))}</b></div>
                    <div className="usage-bars">
                      {provider.account_usage.daily.map((day) => {
                        const maximum = Math.max(...provider.account_usage.daily.map((item) => item.tokens || 0), 1);
                        const height = Math.max(5, Math.round(((day.tokens || 0) / maximum) * 100));
                        return <i key={day.startDate} style={{ height: `${height}%` }} title={`${day.startDate}: ${formatMetric("tokens", day.tokens)} tokens`} />;
                      })}
                    </div>
                    <div className="usage-history-axis"><span>{provider.account_usage.daily[0].startDate}</span><span>{provider.account_usage.daily.at(-1).startDate}</span></div>
                  </div>
                )}
                <div className="provider-stats">
                  <span><b>{formatMetric("tokens", provider.account_usage.lifetime_tokens)}</b> lifetime tokens</span>
                  <span><b>{provider.account_usage.current_streak_days ?? "—"}</b> day streak</span>
                  <span><b>{provider.reset_credits ?? 0}</b> reset credits</span>
                </div>
              </>
            )}
            {provider.id === "claude" && provider.extra_usage && (
              <div className="provider-stats">
                <span><b>{provider.extra_usage.enabled ? "On" : "Off"}</b> extra usage</span>
                <span><b>{provider.windows?.length || 0}</b> tracked windows</span>
              </div>
            )}
          </article>
        ))}
      </div>

      {snapshot?.captured_at && (
        <div className="usage-freshness">Last checked {new Date(snapshot.captured_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })}</div>
      )}
    </section>
  );
}

function planStepStatus(run, plannedStep) {
  const execution = (run?.steps || []).find((step) => step.plan_step_id === plannedStep.id);
  if (execution) return execution.status;
  return ["done", "error", "cancelled"].includes(run?.status) ? "skipped" : "queued";
}

function OrchestrationGraph({ run }) {
  const plannedSteps = run?.plan?.steps || [];
  if (!plannedSteps.length) return null;
  return (
    <section className="inspector-section orchestration-graph" aria-labelledby="orchestration-graph-title">
      <div className="section-title">
        <span id="orchestration-graph-title">Orchestration graph</span>
        <b>{plannedSteps.length} nodes</b>
      </div>
      {run.plan.reasoning && <p className="plan-rationale">{run.plan.reasoning}</p>}
      <ol className="graph-nodes">
        {plannedSteps.map((step, index) => {
          const status = planStepStatus(run, step);
          return (
            <li className={`graph-node ${status}`} key={step.id}>
              <span className="graph-rail" aria-hidden="true"><i>{index + 1}</i></span>
              <div className="graph-card">
                <div className="graph-card-head">
                  <strong>{step.agent}</strong>
                  <span>{status}</span>
                </div>
                <p>{step.task}</p>
                <div className="graph-dependencies">
                  {step.depends_on?.length
                    ? <><span>after</span>{step.depends_on.map((dependency) => <code key={dependency}>{dependency}</code>)}</>
                    : <span>starts independently</span>}
                </div>
              </div>
            </li>
          );
        })}
      </ol>
    </section>
  );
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
  agentScorecards,
  knowledgeCandidates,
  knowledgeBusy,
  knowledgeError,
  onAcceptKnowledge,
  onRejectKnowledge,
  runEvaluation,
  evaluationBusy,
  evaluationError,
  onEvaluateRun,
  mcpServers,
  health,
  providerUsage,
  providerUsageError,
  providerUsageRefreshing,
  onRefreshProviderUsage,
  onExport,
  onPauseRun,
  onResumeRun,
  onCancelRun,
  onRetryRun,
  controlBusy,
  tab,
  onTabChange,
}) {
  const [, setTick] = useState(0);
  const [evaluationNote, setEvaluationNote] = useState("");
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
  const inspectorTitle = {
    run: "Run intelligence",
    agents: "Agent roster",
    knowledge: "Knowledge inbox",
    usage: "Provider usage",
    system: "System status",
  }[tab] || "Inspector";
  const scorecardByAgent = useMemo(
    () => new Map((agentScorecards || []).map((card) => [card.agent_id, card])),
    [agentScorecards]
  );

  useEffect(() => {
    if (!isRunning(run)) return undefined;
    const timer = window.setInterval(() => setTick((value) => value + 1), 1000);
    return () => window.clearInterval(timer);
  }, [run]);

  useEffect(() => {
    setEvaluationNote(runEvaluation?.note || "");
  }, [run?.id, runEvaluation?.updated_at]);

  return (
    <aside className={`panel ${mobileOpen ? "mobile-open" : ""}`} aria-label="Inspector">
      <div className="inspector-head">
        <div>
          <span className="eyebrow">Inspector</span>
          <strong>{inspectorTitle}</strong>
        </div>
        <span className={`system-orb ${health?.ok ? "online" : "offline"}`} title={health?.ok ? "Backend online" : "Backend offline"} />
      </div>

      <div className="inspector-tabs" role="tablist" aria-label="Inspector sections">
        {[["run", "Run"], ["agents", `Agents ${agents.length}`], ["knowledge", `Learn ${knowledgeCandidates.length}`], ["usage", "Usage"], ["system", "System"]].map(([id, label]) => (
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
                  <div className="run-controls" aria-label="Run controls">
                    {run.status === "running" && (
                      <button onClick={onPauseRun} disabled={controlBusy}>Pause after call</button>
                    )}
                    {["pausing", "paused"].includes(run.status) && (
                      <button className="primary" onClick={onResumeRun} disabled={controlBusy}>Resume</button>
                    )}
                    {isRunning(run) && (
                      <button className="danger" onClick={onCancelRun} disabled={controlBusy}>Stop</button>
                    )}
                    {!isRunning(run) && (
                      <button className="primary" onClick={onRetryRun} disabled={controlBusy}>Retry run</button>
                    )}
                  </div>
                </section>

                <section className="metric-grid" aria-label="Run metrics">
                  {primaryMetrics.map(([key, value]) => (
                    <div className="metric-card" key={key}><span>{key}</span><strong>{formatMetric(key, value)}</strong></div>
                  ))}
                </section>

                <OrchestrationGraph run={run} />

                {!isRunning(run) && (
                  <section className="inspector-section outcome-review" aria-labelledby="outcome-review-title">
                    <div className="section-title">
                      <span id="outcome-review-title">Outcome review</span>
                      <b>{runEvaluation ? "saved" : "unrated"}</b>
                    </div>
                    <p>Did this result move the task forward? This label measures usefulness, not just process completion.</p>
                    <label htmlFor={`evaluation-note-${run.id}`}>Review note</label>
                    <textarea
                      id={`evaluation-note-${run.id}`}
                      value={evaluationNote}
                      onChange={(event) => setEvaluationNote(event.target.value)}
                      placeholder="What worked or what should improve?"
                      maxLength={2000}
                    />
                    {evaluationError && <div className="outcome-error" role="alert">{evaluationError}</div>}
                    <div className="outcome-actions">
                      <button
                        className={runEvaluation?.verdict === "needs_work" ? "selected negative" : ""}
                        aria-pressed={runEvaluation?.verdict === "needs_work"}
                        disabled={evaluationBusy}
                        onClick={() => onEvaluateRun("needs_work", evaluationNote)}
                      >Needs work</button>
                      <button
                        className={runEvaluation?.verdict === "useful" ? "selected positive" : ""}
                        aria-pressed={runEvaluation?.verdict === "useful"}
                        disabled={evaluationBusy}
                        onClick={() => onEvaluateRun("useful", evaluationNote)}
                      >Useful result</button>
                    </div>
                  </section>
                )}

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
            {agents.map((agent) => {
              const scorecard = scorecardByAgent.get(agent.id);
              return (
                <div className={`agent-card ${agentId === agent.id ? "selected" : ""}`} key={`${agent.engine}:${agent.id}`}>
                  <button className="agent-card-main" onClick={() => onSelectAgent(agent.id)}>
                    <span className={`agent-avatar ${agent.engine}`}>{agent.name.slice(0, 1).toUpperCase()}</span>
                    <span><strong>{agent.name}</strong><small>{agent.description || "No description"}</small></span>
                    <span className="badge">{agent.engine}</span>
                  </button>
                  {scorecard?.runs > 0 && (
                    <div className="agent-scorecard" aria-label={`${agent.name} operational scorecard`}>
                      <span><b>{scorecard.runs}</b> runs</span>
                      <span><b>{Math.round((scorecard.operational_success_rate || 0) * 100)}%</b> completed</span>
                      <span><b>{scorecard.human_useful_rate == null ? "—" : `${Math.round(scorecard.human_useful_rate * 100)}%`}</b> useful</span>
                      <span title="Adaptive routing needs at least five human-reviewed runs">{scorecard.routing_ready ? "routing signal ready" : `${scorecard.evaluated_runs}/5 reviewed`}</span>
                    </div>
                  )}
                  <div className="agent-card-actions">
                    <button onClick={(event) => onOpenAgentMemory(agent, event)}>Memory</button>
                    {agent.editable && <button onClick={() => onEditAgent(agent)}>Edit</button>}
                  </div>
                </div>
              );
            })}
          </section>
        )}

        {tab === "knowledge" && (
          <section className="knowledge-inbox">
            <div className="knowledge-intro">
              <span className="eyebrow">Review gate</span>
              <strong>Teach agents from completed work</strong>
              <p>Conductor proposes bounded observations. Only accepted items enter an agent's runtime memory.</p>
            </div>
            {knowledgeError && <div className="knowledge-error" role="alert">{knowledgeError}</div>}
            {!knowledgeCandidates.length && (
              <div className="inspector-empty compact">
                <span className="empty-orbit"><i /><i /><i /></span>
                <strong>Inbox clear</strong>
                <span>Useful evidence from successful agent runs will appear here.</span>
              </div>
            )}
            {knowledgeCandidates.map((candidate) => {
              const busy = knowledgeBusy === candidate.id;
              const humanValidated = candidate.human_verdict === "useful";
              return (
                <article className="knowledge-card" key={candidate.id}>
                  <div className="knowledge-card-head">
                    <span className="agent-avatar codex">{candidate.agent_id.slice(0, 1).toUpperCase()}</span>
                    <div><strong>{candidate.agent_id}</strong><small>run #{candidate.run_id} · {Math.round(candidate.confidence * 100)}% confidence</small></div>
                    <span className={`status-chip ${humanValidated ? "done" : "queued"}`}>{humanValidated ? "human validated" : "pending"}</span>
                  </div>
                  <h3>{candidate.title}</h3>
                  <p>{candidate.content}</p>
                  {candidate.human_note && (
                    <div className="knowledge-human-note"><span>Human review</span>{candidate.human_note}</div>
                  )}
                  <div className="knowledge-evidence">
                    {(candidate.evidence || []).map((item) => <span key={item}>{item}</span>)}
                  </div>
                  <div className="knowledge-actions">
                    <button onClick={() => onRejectKnowledge(candidate)} disabled={busy}>Reject</button>
                    <button className="primary" onClick={() => onAcceptKnowledge(candidate)} disabled={busy}>{busy ? "Saving…" : "Accept to memory"}</button>
                  </div>
                </article>
              );
            })}
          </section>
        )}

        {tab === "usage" && (
          <ProviderUsage
            snapshot={providerUsage}
            error={providerUsageError}
            refreshing={providerUsageRefreshing}
            onRefresh={onRefreshProviderUsage}
          />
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
