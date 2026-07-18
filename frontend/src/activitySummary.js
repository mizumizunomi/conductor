// Turns the raw normalized activity stream (conductor.activity.v1) into a
// per-actor summary: what is this agent doing right now, and what has it
// already done. The raw stream stays available in the Activity list for
// anyone who wants the log; this is the "at a glance" layer on top of it.

const COUNT_BUCKET = {
  tool: "tools",
  tool_result: "toolResults",
  command: "commands",
  file: "files",
  reasoning: "reasoning",
  message: "messages",
  error: "errors",
};

const TOOL_VERBS = {
  read: "Читает",
  write: "Пишет",
  edit: "Правит",
  grep: "Ищет",
  glob: "Ищет файлы",
  bash: "Выполняет",
  powershell: "Выполняет",
  webfetch: "Открывает",
  websearch: "Ищет в вебе",
  toolsearch: "Подбирает инструмент",
  todowrite: "Обновляет план",
  task: "Запускает субагента",
};

const TERMINAL_TITLE = /(completed|finished|failed)/i;

function shortTarget(value) {
  const str = String(value ?? "").trim();
  if (!str) return "";
  const parts = str.split(/[\\/]/).filter(Boolean);
  const tail = parts[parts.length - 1] || str;
  return tail.length > 60 ? `${tail.slice(0, 57)}…` : tail;
}

function parseDetailObject(detail) {
  if (!detail || typeof detail !== "string") return null;
  try {
    const parsed = JSON.parse(detail);
    return parsed && typeof parsed === "object" ? parsed : null;
  } catch {
    return null;
  }
}

export function describeEvent(event) {
  if (!event) return "";
  const kind = event.kind;
  const title = String(event.title || "").trim();
  if (kind === "tool") {
    const input = parseDetailObject(event.detail);
    const verb = TOOL_VERBS[title.toLowerCase()] || (title ? `Использует ${title}` : "Использует инструмент");
    const target =
      input?.file_path ?? input?.path ?? input?.pattern ?? input?.command ?? input?.query ?? input?.url;
    const short = shortTarget(target);
    return short ? `${verb}: ${short}` : verb;
  }
  if (kind === "command") return `Выполняет: ${shortTarget(title) || "команду"}`;
  if (kind === "file") return "Меняет файлы в workspace";
  if (kind === "reasoning") return "Обдумывает следующий шаг";
  if (kind === "message") return "Формирует ответ";
  if (kind === "tool_result") return "Разбирает результат инструмента";
  if (kind === "error") return title ? `Ошибка: ${title}` : "Ошибка";
  if (kind === "status") {
    if (/completed|finished/i.test(title)) return "Завершил работу";
    if (/started/i.test(title)) return title === "Run started" ? "Run запущен" : "Начинает работу";
    if (/cancel/i.test(title)) return "Останавливает работу";
    if (/pause/i.test(title)) return "Приостанавливает работу";
    if (/resume/i.test(title)) return "Возобновляет работу";
  }
  return title || "Работает";
}

function isTerminalEvent(event) {
  if (!event) return false;
  if (event.kind === "error") return true;
  return event.kind === "status" && TERMINAL_TITLE.test(event.title || "");
}

function emptyCounts() {
  return { tools: 0, toolResults: 0, commands: 0, files: 0, reasoning: 0, messages: 0, errors: 0 };
}

/**
 * @param {Array<object>} activity - job.activity (conductor.activity.v1 events), oldest first.
 * @param {{running?: boolean}} options - whether the owning run is still active.
 * @returns {Array<{name: string, status: "running"|"done"|"error", currentAction: string,
 *   counts: object, startedTs: number, lastTs: number, eventCount: number}>}
 *   Ordered by first appearance, matching the order actors joined the run.
 */
export function summarizeActivity(activity, { running = false } = {}) {
  const events = Array.isArray(activity) ? activity : [];
  if (!events.length) return [];

  const order = [];
  const byActor = new Map();

  for (const event of events) {
    const name = event.agent || event.engine || "system";
    if (!byActor.has(name)) {
      byActor.set(name, {
        name,
        counts: emptyCounts(),
        startedTs: event.ts,
        eventCount: 0,
        events: [],
      });
      order.push(name);
    }
    const actor = byActor.get(name);
    const bucket = COUNT_BUCKET[event.kind];
    if (bucket) actor.counts[bucket] += 1;
    actor.lastEvent = event;
    actor.lastTs = event.ts;
    actor.engine = event.engine || actor.engine || null;
    actor.phase = event.phase || actor.phase || null;
    actor.eventCount += 1;
    actor.events.push(event);
  }

  return order.map((name) => {
    const actor = byActor.get(name);
    const terminal = isTerminalEvent(actor.lastEvent);
    const status = actor.lastEvent?.kind === "error" ? "error" : terminal ? "done" : running ? "running" : "done";
    const lastMeaningfulEvent = [...actor.events]
      .reverse()
      .find((event) => !isTerminalEvent(event) && event.kind !== "status") || actor.lastEvent;
    return {
      name,
      status,
      engine: actor.engine,
      phase: actor.phase,
      currentAction: describeEvent(lastMeaningfulEvent),
      counts: actor.counts,
      startedTs: actor.startedTs,
      lastTs: actor.lastTs,
      eventCount: actor.eventCount,
      lastEvent: actor.lastEvent,
      recentEvents: actor.events.slice(-3),
    };
  });
}

export function formatActorCounts(counts) {
  if (!counts) return "";
  const parts = [];
  if (counts.tools) parts.push(`${counts.tools} tool`);
  if (counts.commands) parts.push(`${counts.commands} cmd`);
  if (counts.files) parts.push(`${counts.files} file`);
  if (counts.reasoning) parts.push(`${counts.reasoning} think`);
  if (counts.errors) parts.push(`${counts.errors} err`);
  return parts.join(" · ");
}
