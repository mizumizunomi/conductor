"""Bounded-concurrency async run queue.

A small pool of background workers drains the shared queue, so independent
chats no longer wait behind each other (Phase 6) while still capping how many
CLI processes run at once — the machine and, for Codex, the sandbox are shared
resources, and an unbounded fan-out of visible consoles (§5b) would be its own
kind of unreadable. `MAX_CONCURRENT_JOBS` is the one knob for that trade-off.
Runs are kept in memory; durable state lives in the SQLite history.

A "job" is one unit of orchestration work. In Phase 0 the only type is `chat`
(one agent run via engines.run). Phase 3 adds `orchestrate` (Codex plans → calls
Claude agents). The dispatch table in `_run_job` is where new types plug in.
"""
from __future__ import annotations

import asyncio
import itertools
import time
import traceback
from typing import Any, Callable, Optional

from . import agents, config, engines, history, memory, orchestrator

_ids = itertools.count(1)
JOBS: dict[str, "Job"] = {}
_queue: "asyncio.Queue[str]" = asyncio.Queue()
_worker_tasks: list[asyncio.Task] = []

# How many jobs may run at the same time. Independent chats used to queue
# behind each other one at a time even though they share nothing — this is the
# cap that replaces "always 1" with "up to N", chosen to stay well under what
# would make a burst of visible consoles (§5b) unreadable on one screen while
# still letting two unrelated chats make progress together.
MAX_CONCURRENT_JOBS = 3

# Observers notified when a job reaches a terminal state (done/error). A listener
# must not block; schedule its own coroutine and return fast.
_finished_listeners: list[Callable[["Job"], None]] = []


def add_finished_listener(fn: Callable[["Job"], None]) -> None:
    if fn not in _finished_listeners:
        _finished_listeners.append(fn)


def remove_finished_listener(fn: Callable[["Job"], None]) -> None:
    if fn in _finished_listeners:
        _finished_listeners.remove(fn)


def _emit_finished(job: "Job") -> None:
    for fn in list(_finished_listeners):
        try:
            fn(job)
        except Exception:  # noqa: BLE001 - a bad listener must never break the queue
            pass


def init_id_counter() -> None:
    """Continue run ids from the highest one already in the DB (avoids reuse)."""
    global _ids
    _ids = itertools.count(history.max_job_id() + 1)


class Job:
    def __init__(self, job_type: str, params: dict[str, Any]):
        self.id = str(next(_ids))
        self.type = job_type
        self.params = params
        self.status = "queued"  # queued | running | done | error
        self.logs: list[str] = []
        self.steps: list[dict] = []  # [{name, status, detail}]
        self.counts: dict = {}  # live tallies for the UI (tokens, cost…)
        self.result: Optional[dict] = None
        self.error: Optional[str] = None
        self.created_at = time.time()
        self.started_at: Optional[float] = None
        self.finished_at: Optional[float] = None

    def log(self, line: str) -> None:
        self.logs.append(line)
        history.add_event(self.id, "log", line)

    def start_step(self, name: str, detail: str = "") -> int:
        """Start a step and return its index, so a caller can address it later.

        Returning the index (rather than always meaning "the last step") is
        what lets Ultracode run several steps concurrently: each parallel task
        starts its own step and must finish/fail THAT one, not whichever step
        happens to be last when it completes.
        """
        self.steps.append({"name": name, "status": "running", "detail": detail})
        self.log(f"▶ {name}{(' — ' + detail) if detail else ''}")
        self.persist()
        return len(self.steps) - 1

    def finish_step(self, detail: str = "", *, index: int = -1) -> None:
        if self.steps:
            step = self.steps[index]
            step["status"] = "done"
            if detail:
                step["detail"] = detail
                self.log(f"✓ {step['name']} — {detail}")
        self.persist()

    def fail_step(self, detail: str = "", *, index: int = -1) -> None:
        if self.steps:
            step = self.steps[index]
            step["status"] = "error"
            step["detail"] = detail
        self.log(f"✗ {detail}")
        self.persist()

    def set_count(self, key: str, value) -> None:
        self.counts[key] = value
        self.persist()

    def persist(self) -> None:
        history.upsert_job(self)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "type": self.type,
            "params": self.params,
            "status": self.status,
            "logs": self.logs,
            "steps": self.steps,
            "counts": self.counts,
            "result": self.result,
            "error": self.error,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }


def enqueue(job_type: str, params: dict[str, Any] | None = None) -> Job:
    job = Job(job_type, params or {})
    JOBS[job.id] = job
    job.persist()
    _queue.put_nowait(job.id)
    return job


def start_worker() -> None:
    """Start the worker pool, topping it up to MAX_CONCURRENT_JOBS.

    Safe to call more than once (main.py's startup hook does): only spawns the
    tasks that are missing rather than assuming a single fixed task.
    """
    global _worker_tasks
    _worker_tasks = [t for t in _worker_tasks if not t.done()]
    while len(_worker_tasks) < MAX_CONCURRENT_JOBS:
        _worker_tasks.append(asyncio.create_task(_worker_loop()))


async def _worker_loop() -> None:
    while True:
        job_id = await _queue.get()
        job = JOBS.get(job_id)
        if job is None:
            _queue.task_done()
            continue
        job.status = "running"
        job.started_at = time.time()
        job.persist()
        try:
            job.result = await _run_job(job)
            job.status = "done"
        except Exception as exc:  # noqa: BLE001 - surface any failure to the UI
            job.error = f"{type(exc).__name__}: {exc}"
            job.status = "error"
            job.log(f"[error] {type(exc).__name__}: {exc}")
            job.log(traceback.format_exc())
        finally:
            job.finished_at = time.time()
            job.persist()
            _emit_finished(job)
            _queue.task_done()


def _system_prompt_for(definition: dict | None) -> str:
    """An agent's definition, what it remembers, and a pointer to the vault.

    Shared by the chat and orchestrate paths so an agent behaves identically
    whether Roman calls it directly or a plan routes to it. The vault pointer
    (Phase 13) is added whenever there's a system prompt, turning the Obsidian
    knowledge base into memory the agent knows to consult — not just a folder it
    happens to have read access to.
    """
    if not definition:
        return ""
    parts = [definition.get("prompt", "").strip()]
    recall = memory.as_context(definition["id"])
    if recall:
        parts.append(recall)
    vault = memory.vault_context()
    if vault:
        parts.append(vault)
    return "\n\n".join(p for p in parts if p)


def _thread_context(conversation_id: str | None, current_job_id: str) -> str:
    """Prior turns in this thread, formatted so the agent sees the conversation.

    This is what makes Conductor feel like Claude/Codex web rather than a series
    of isolated runs: each new turn is prefixed with the earlier user/agent
    exchanges from the same thread. The current run is excluded (it isn't
    finished yet). Kept to the last N turns so a long thread doesn't blow the
    prompt budget.
    """
    if not conversation_id:
        return ""
    runs = history.conversation_runs(conversation_id)
    turns = []
    for r in runs:
        if r["id"] == current_job_id:
            continue
        user = (r.get("params") or {}).get("prompt", "").strip()
        reply = ""
        res = r.get("result") or {}
        if isinstance(res, dict):
            reply = (res.get("full_text") or res.get("result") or "").strip()
        if user or reply:
            turns.append((user, reply))
    if not turns:
        return ""
    # Last 12 exchanges — enough for continuity, bounded for cost.
    turns = turns[-12:]
    lines = ["CONVERSATION SO FAR (earlier turns in this thread; for context):"]
    for user, reply in turns:
        if user:
            lines.append(f"\nUser: {user}")
        if reply:
            lines.append(f"Assistant: {reply}")
    lines.append("\n---\nNow answer the latest message, continuing this thread:")
    return "\n".join(lines)


async def _run_job(job: Job) -> dict:
    """Dispatch by job type. New orchestration types plug in here."""
    if job.type == "chat":
        return await _run_chat(job)
    if job.type == "orchestrate":
        return await _run_orchestrate(job)
    raise ValueError(f"unknown job type: {job.type}")


async def _run_one_step(
    job: Job,
    task: str,
    step: dict,
    by_id: dict,
    p: dict,
    load: str,
    prior: list[dict],
    label: str,
) -> dict:
    """Run a single plan step through its agent's engine. One unit of the DAG.

    ``prior`` is this step's dependency results ONLY (already resolved by the
    caller) — a step must never see the output of a step it does not depend on,
    since under parallel execution that other step may not exist yet.
    """
    definition = by_id[step["agent"]]
    step_engine = definition.get("engine") or "claude"
    idx = job.start_step(label, detail=f"{step_engine} · {step['task'][:60]}")

    prompt = orchestrator.build_step_prompt(task, step, prior)
    system_prompt = _system_prompt_for(definition)

    extra: dict = {}
    if step_engine == "codex":
        # Sandbox precedence: the AGENT's own policy wins (a codex executor is
        # defined with workspace-write so the orchestrator can hand it real code
        # changes), then the request's, then the read-only default. This is what
        # lets Claude actually direct Codex to write files (Phase 16).
        extra["sandbox"] = (
            definition.get("sandbox") or p.get("sandbox") or config.CODEX_SANDBOX_DEFAULT
        )
        # A writing agent needs the workspace cwd to write INTO — pass the run's
        # working folder through so writes land where Roman expects.
        if p.get("cwd"):
            extra["cwd"] = p["cwd"]
        if system_prompt:
            prompt = f"{system_prompt}\n\n---\n\n{prompt}"
    elif system_prompt:
        extra["append_system_prompt"] = system_prompt

    # A delegated agent runs in its OWN visible window so Roman can watch it work
    # (his core ask: "агент открывается и работает, я вижу прогресс"). The step
    # also mirrors into the UI panel via on_log, so closing the window loses
    # nothing. Only skip the window if visible mode was explicitly turned off.
    step_visible = p.get("visible_console", True)
    result = await engines.run(
        step_engine,
        prompt,
        on_log=job.log,
        model=definition.get("model") or None,
        load=definition.get("effort") or load,
        visible_console=step_visible,
        **extra,
    )
    output = result.get("full_text") or result.get("result") or ""
    failed = bool(result.get("is_error"))

    if failed:
        # A failed step is data for the synthesis, not a reason to abort the
        # whole run - other steps may still produce something useful.
        job.fail_step(f"{definition['name']}: {str(output)[:80]}", index=idx)
    else:
        job.finish_step("ok", index=idx)

    return {"id": step["id"], "agent": step["agent"], "output": output, "is_error": failed}


async def _run_plan_dag(
    job: Job,
    task: str,
    steps: list[dict],
    by_id: dict,
    p: dict,
    load: str,
    *,
    parallel: bool,
) -> dict[str, dict]:
    """Run every step, respecting depends_on, and return results keyed by step id.

    Steps are scheduled in "waves": all steps whose dependencies are already
    done run together, then the next wave, and so on — a standard topological
    (Kahn-style) walk over the DAG the planner produced (validated acyclic in
    orchestrator._validate_plan). When ``parallel`` is False (every load level
    except Ultracode) each wave still runs one step at a time, in plan order,
    to keep the original UX unchanged: no double compute cost unless Roman
    actually asked for Ultracode.
    """
    done: dict[str, dict] = {}
    remaining = list(steps)
    total = len(steps)
    # Fixed by the original plan order, not by wave scheduling — a step's
    # display number should not shift depending on what ran concurrently with
    # it, only on where the planner put it in the list.
    position = {s["id"]: i + 1 for i, s in enumerate(steps)}

    def _label(step: dict) -> str:
        return f"{position[step['id']]}/{total} · {by_id[step['agent']]['name']}"

    while remaining:
        wave = [s for s in remaining if all(d in done for d in s["depends_on"])]
        if not wave:
            # Cannot happen given _validate_plan's earlier-only dependency
            # check, but never hang a job on a planner edge case — surface it.
            raise RuntimeError("orchestration plan has an unresolvable dependency")
        remaining = [s for s in remaining if s not in wave]

        if parallel and len(wave) > 1:
            job.log(f"⇉ параллельно: {len(wave)} шаг(ов)")
            outcomes = await asyncio.gather(
                *(
                    _run_one_step(
                        job, task, s, by_id, p, load,
                        [done[d] for d in s["depends_on"]],
                        _label(s),
                    )
                    for s in wave
                )
            )
        else:
            outcomes = []
            for s in wave:
                outcomes.append(
                    await _run_one_step(
                        job, task, s, by_id, p, load,
                        [done[d] for d in s["depends_on"]],
                        _label(s),
                    )
                )

        for outcome in outcomes:
            done[outcome["id"]] = outcome

    return done


async def _verify_results(
    job: Job,
    engine: str,
    model: Optional[str],
    load: str,
    steps: list[dict],
    results: list[dict],
) -> list[dict]:
    """Ultracode only: a second, independent pass that checks each successful
    step's output before it reaches synthesis (PLAN.md §11 Phase 4).

    A failed step is left alone — it is already flagged, and asking a verifier
    to grade a failure adds cost without adding information. A verifier "no"
    does not discard the output (the agent may still be right and the verifier
    wrong); it is annotated so synthesis and Roman both see the doubt.
    """
    by_step_id = {s["id"]: s for s in steps}
    idx = job.start_step("верификация", detail=f"{len(results)} результат(ов)")
    checks = await asyncio.gather(
        *(
            engines.run(
                engine,
                orchestrator.build_verify_prompt(by_step_id[r["id"]], r["output"]),
                on_log=None,
                model=model,
                load=load,
                timeout_sec=180,
            )
            for r in results
            if not r["is_error"] and r["output"]
        )
    )
    checks_iter = iter(checks)
    flagged = 0
    annotated: list[dict] = []
    for r in results:
        if r["is_error"] or not r["output"]:
            annotated.append(r)
            continue
        verdict = orchestrator.parse_verify_reply(
            next(checks_iter).get("result") or ""
        )
        if not verdict["ok"]:
            flagged += 1
            job.log(f"⚠ верификация: {r['agent']} — {verdict['issue'][:150]}")
            annotated.append({**r, "verify_issue": verdict["issue"]})
        else:
            annotated.append(r)
    job.finish_step(f"{flagged} замечание(й)" if flagged else "чисто", index=idx)
    return annotated


async def _run_orchestrate(job: Job) -> dict:
    """Plan → run each step as its agent → synthesize one answer.

    Params: prompt, engine/model/load (for the orchestrator itself), visible_console.

    Each step reuses the same `engines.run` path a hand-driven chat turn takes,
    so an agent behaves identically whether Roman calls it or the plan does.
    """
    p = dict(job.params)
    task = p.get("prompt", "")
    engine = p.get("engine") or "claude"
    model = p.get("model")
    load = p.get("load") or config.LOAD_DEFAULT

    roster = agents.list_agents()

    # ---- 1. plan ----
    job.start_step("планирование", detail=f"{engine} · {len(roster)} агентов")
    plan = await orchestrator.plan(
        task, roster, engine=engine, model=model, load=load, on_log=job.log
    )

    # Direct path: the orchestrator answered itself (simple task, or no fitting
    # agent). Its answer is the result — no agent windows open. This is the
    # "answer yourself vs delegate" split Roman asked for.
    if plan.get("direct"):
        answer = plan.get("answer") or plan.get("reasoning") or ""
        job.finish_step("ответ напрямую")
        return {
            "type": "result",
            "result": answer,
            "full_text": answer,
            "is_error": False,
            "engine": engine,
            "plan": plan,
        }

    steps = plan["steps"]
    if not steps:
        job.finish_step("агент не подобран")
        reason = plan.get("reasoning") or "оркестратор не нашёл подходящего агента"
        return {
            "type": "result",
            "result": reason,
            "full_text": reason,
            "is_error": False,
            "engine": engine,
            "plan": plan,
        }
    job.finish_step(f"{len(steps)} шаг(ов)")
    job.set_count("steps_planned", len(steps))

    # ---- 2. execute ----
    # Ultracode fans independent steps out concurrently (Phase 4); every other
    # load level keeps the original one-at-a-time order. Same DAG, same code
    # path either way — `ultracode` just controls how many steps run inside one
    # "wave" (see _run_step_wave below).
    ultracode = load == "ultracode"
    by_id = {a["id"]: a for a in roster}
    results_by_id = await _run_plan_dag(
        job, task, steps, by_id, p, load, parallel=ultracode
    )
    results = [results_by_id[s["id"]] for s in steps]

    if ultracode:
        results = await _verify_results(job, engine, model, load, steps, results)

    # ---- 3. synthesize ----
    # One successful step needs no synthesis pass; its output IS the answer.
    ok = [r for r in results if not r["is_error"] and r["output"]]
    if len(results) == 1 and ok:
        final = ok[0]["output"]
    elif not ok:
        final = "Все шаги завершились ошибкой:\n\n" + "\n\n".join(
            f"- {r['agent']}: {str(r['output'])[:200]}" for r in results
        )
    else:
        job.start_step("сборка ответа", detail=engine)
        synth = await engines.run(
            engine,
            orchestrator.build_synthesis_prompt(task, results),
            on_log=None,
            model=model,
            load=load,
        )
        final = synth.get("result") or synth.get("full_text") or ""
        job.finish_step("ok")

    return {
        "type": "result",
        "result": final,
        "full_text": final,
        "is_error": not ok,
        "engine": engine,
        "plan": plan,
        "steps": results,
    }


async def _run_chat(job: Job) -> dict:
    """One agent run via engines.run. Streams the agent's output into the run's logs.

    Params: engine, prompt, model, load, speed, visible_console, agent, sandbox, cwd.

    A saved `agent` supplies the system prompt and its own engine/model/effort.
    Precedence is: explicit request value > agent default > global default. The
    API sends None for "not chosen" precisely so those three stay separable — a
    baked-in default would make a codex agent silently run on claude.
    """
    p = dict(job.params)
    definition = agents.get_agent(p["agent"]) if p.get("agent") else None
    system_prompt = ""

    # Precedence: an explicit request value > the agent's own default > the
    # global default. The request layer sends None for "not chosen", so a value
    # here is always a real choice - never a default masquerading as one.
    if definition:
        system_prompt = _system_prompt_for(definition)
        if p.get("engine") is None:
            p["engine"] = definition.get("engine") or None
        if p.get("model") is None:
            p["model"] = definition.get("model") or None
        if p.get("load") is None:
            p["load"] = definition.get("effort") or None
        job.log(f"agent: {definition['name']} ({definition['id']})")

    engine = p.get("engine") or "claude"
    p["engine"] = engine
    if not p.get("load"):
        p["load"] = config.LOAD_DEFAULT
    if not p.get("speed"):
        p["speed"] = config.SPEED_DEFAULT
    prompt = p.get("prompt", "")
    # Thread context (Phase 14): prepend the earlier turns of this conversation
    # so the agent continues the dialogue instead of answering cold. Applies to
    # both engines — it's just prompt text.
    thread = _thread_context(p.get("conversation_id"), job.id)
    if thread:
        prompt = f"{thread}\n\n{prompt}"
        job.log("thread: подмешан контекст беседы")
    # `model` is present-but-None when the UI omits it, so `.get(k, default)`
    # would still yield None — resolve to the engine's default for the label.
    model_label = p.get("model") or (
        config.CODEX_DEFAULT_MODEL if engine == "codex" else config.CLAUDE_DEFAULT_MODEL
    )
    job.start_step(f"{engine} · {model_label} · {p['load']}", detail="running")
    extra = {}
    # The workspace tab (cwd) applies to BOTH engines now (Phase 10) — the agent
    # runs inside the folder Roman picked, like VS Code scoping to the open dir.
    if p.get("cwd"):
        extra["cwd"] = p["cwd"]
    # Attached images (Phase 11) flow to both engines; engines.run routes them to
    # Codex's -i and warns+strips them for Claude (its -p has no local-image flag).
    if p.get("images"):
        extra["images"] = p["images"]
    if engine == "codex":
        # Codex only: file-write policy. read-only by default so a plain chat
        # turn cannot touch the disk; a caller opts in to writes explicitly.
        extra["sandbox"] = p.get("sandbox") or config.CODEX_SANDBOX_DEFAULT
        # `codex exec` has no system-prompt flag, so the definition is prepended
        # to the prompt itself. Claude takes it out-of-band instead (below).
        if system_prompt:
            prompt = f"{system_prompt}\n\n---\n\n{prompt}"
    elif system_prompt:
        extra["append_system_prompt"] = system_prompt

    result = await engines.run(
        engine,
        prompt,
        on_log=job.log,
        model=p.get("model"),
        load=p.get("load", config.LOAD_DEFAULT),
        speed=p.get("speed", config.SPEED_DEFAULT),
        visible_console=p.get("visible_console", False),
        **extra,
    )
    # Surface token usage in the UI counts panel when the engine reports it.
    usage = result.get("usage") or {}
    for k in ("input_tokens", "output_tokens", "total_cost_usd", "cost_usd"):
        if k in result:
            job.set_count(k, result[k])
        elif k in usage:
            job.set_count(k, usage[k])
    # A clean exit with NO text is not a success — the chat would show an empty
    # bubble as if the agent answered. After engines.run already retried a
    # transient empty run, a still-empty result is a real dead end; label it so
    # the UI shows an error, not a blank "done".
    produced = (result.get("full_text") or result.get("result") or "").strip()
    if not result.get("is_error") and not produced:
        result["is_error"] = True
        result["result"] = "агент не вернул ответа (пустой результат)"
    if result.get("is_error"):
        job.fail_step(result.get("result", "agent reported an error"))
    else:
        job.finish_step("ok")
    return result
