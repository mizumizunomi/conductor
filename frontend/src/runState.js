export function sumCounts(base, countsList) {
  const total = { ...base };
  for (const counts of countsList) {
    for (const [key, value] of Object.entries(counts ?? {})) {
      if (typeof value === "number") total[key] = (total[key] ?? 0) + value;
    }
  }
  return total;
}

export function isRunning(run) {
  return ["queued", "running", "pausing", "paused"].includes(run?.status);
}

export function resolveRunRouting(agentId, engine, dialsOverridden) {
  const codexDirect = agentId === "__codex_direct__";
  const orchestrate = agentId === "__auto__" || (!agentId && engine === "claude");
  const useAgentDefaults = Boolean(agentId)
    && !["__auto__", "__codex_direct__"].includes(agentId)
    && !dialsOverridden;
  return {
    codexDirect,
    orchestrate,
    useAgentDefaults,
    agent: orchestrate || codexDirect ? undefined : agentId || undefined,
    engine: useAgentDefaults ? undefined : codexDirect ? "codex" : engine,
  };
}

export function runsToMessages(runs) {
  return runs
    .filter((run) => ["done", "error", "cancelled"].includes(run.status))
    .flatMap((run) => {
      const promptText = run.params?.prompt;
      if (!promptText) return [];
      const engineLabel = run.params?.engine || "agent";
      const replyText =
        run.result?.full_text || run.result?.result || run.error || "(empty response)";
      const secs =
        run.finished_at && run.started_at ? run.finished_at - run.started_at : null;
      const counts = run.counts || {};
      return [
        { role: "user", text: promptText },
        {
          role: run.status === "done" ? engineLabel : "error",
          text: run.status === "done" ? replyText : run.error || replyText,
          meta: {
            runId: run.id,
            status: run.status,
            secs,
            engine: engineLabel,
            inTok: counts.input_tokens,
            outTok: counts.output_tokens,
            cost: counts.total_cost_usd ?? counts.cost_usd,
          },
        },
      ];
    });
}
