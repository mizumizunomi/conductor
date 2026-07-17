"""FastAPI app — the Conductor backend.

Phase 0 surface: health, capability discovery (engines/models/load/speed),
the agent registry, a chat endpoint that enqueues one agent run, and an SSE
stream of a run's live state. This is the orchestrator skeleton the CRM's
job-queue pattern is forked into — job-search logic stripped.
"""
from __future__ import annotations

import asyncio
import json
import logging
import mimetypes
from contextlib import asynccontextmanager

import re
import time
import uuid

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from . import agents, config, evaluation, history, jobs, knowledge, mcp, memory, provider_usage, verification, workspace

_log = logging.getLogger("conductor")


@asynccontextmanager
async def lifespan(app: FastAPI):
    history.init_db()
    orphans = history.mark_orphans_interrupted()
    if orphans:
        _log.info("marked %d interrupted run(s) as error on startup", orphans)
    pruned = history.prune_old_jobs(config.HISTORY_RETENTION_DAYS)
    if pruned:
        _log.info("pruned %d run(s) older than %d days", pruned, config.HISTORY_RETENTION_DAYS)
    imported = history.import_legacy_runs()
    if imported:
        _log.info("imported %d legacy run(s) into a visible conversation", imported)
    if config.UPLOAD_DIR.exists():
        cutoff = time.time() - config.UPLOAD_RETENTION_DAYS * 86400
        for path in config.UPLOAD_DIR.iterdir():
            try:
                if path.is_file() and path.stat().st_mtime < cutoff:
                    path.unlink()
            except OSError:
                pass
    # Clear "interrupted: backend restarted" rows on startup — they are dev/reload
    # noise, not failures worth showing. mark_orphans_interrupted just tagged the
    # ones from THIS restart; this drops those plus any from earlier restarts.
    interrupted = history.delete_errored_jobs(only_interrupted=True)
    if interrupted:
        _log.info("cleared %d interrupted (restart-noise) run(s)", interrupted)
    jobs.init_id_counter()
    jobs.start_worker()
    yield


app = FastAPI(title="Conductor", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    _log.exception("unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=500,
        content={"detail": f"{type(exc).__name__}: {exc}"},
    )


# ---- request models ----------------------------------------------------------
class ChatRequest(BaseModel):
    prompt: str = Field(min_length=1)
    # These default to None, not to a concrete value, so the job layer can tell
    # "the caller chose claude" from "the caller said nothing". A saved agent's
    # own engine/model/effort must win over a default the UI never chose, but
    # lose to one the user actually picked - indistinguishable if the default is
    # baked in here.
    engine: str | None = None       # claude | codex
    model: str | None = None        # sonnet | opus | full id | gpt-5.6-sol
    load: str | None = None         # engine-specific effort profile
    speed: str | None = None        # standard | fast
    thinking: bool | None = None    # Claude only; independent from effort
    visible_console: bool = False
    # Codex only. Left at read-only unless the caller explicitly wants writes.
    sandbox: str | None = None      # read-only | workspace-write | danger-full-access
    cwd: str | None = None          # working root for the run
    images: list[str] | None = None  # uploaded image paths (Codex -i, Phase 11)
    conversation_id: str | None = None  # thread this run belongs to (Phase 14)
    # Run as a saved agent: its system prompt and defaults fill in whatever the
    # request leaves unset.
    agent: str | None = None
    # Let the orchestrator plan and route instead of answering directly. Mutually
    # exclusive with `agent` - either Roman picks the agent, or the plan does.
    orchestrate: bool = False


class AgentRequest(BaseModel):
    id: str = Field(min_length=1, max_length=63)
    name: str = Field(min_length=1)
    description: str = ""
    prompt: str = Field(min_length=1)
    engine: str = "claude"
    model: str = ""
    effort: str = ""
    thinking: bool | None = None
    permission_mode: str = ""
    sandbox: str = ""  # codex only: read-only | workspace-write | danger-full-access
    tools: list[str] = Field(default_factory=list)
    disallowed_tools: list[str] = Field(default_factory=list)


# ---- capabilities (so the UI knows what controls to render) ------------------
@app.get("/api/capabilities")
def capabilities():
    """Everything the UI needs to build its selectors, from one call."""
    return {
        "engines": list(jobs.engines.ENGINES),
        "claude_models": config.CLAUDE_MODELS,
        "codex_model": config.CODEX_DEFAULT_MODEL,
        # `load_levels` is retained for older frontends. New clients use the
        # provider contract below and never render one shared scale.
        "load_levels": config.CLAUDE_LOAD_LEVELS,
        "load_default": config.LOAD_DEFAULT,
        "speed_levels": config.SPEED_LEVELS,
        "speed_default": config.SPEED_DEFAULT,
        "claude_effort_map": config.CLAUDE_EFFORT_MAP,
        "codex_effort_map": config.CODEX_EFFORT_MAP,
        "effort_profiles": {
            "claude": {
                "levels": config.CLAUDE_LOAD_LEVELS,
                "default": config.LOAD_DEFAULTS["claude"],
                "labels": {
                    "low": "Low",
                    "medium": "Medium",
                    "high": "High",
                    "extra_high": "Extra High",
                    "max": "Max",
                    "ultracode": "Ultracode",
                },
                "native_map": config.CLAUDE_EFFORT_MAP,
            },
            "codex": {
                "levels": config.CODEX_LOAD_LEVELS,
                "default": config.LOAD_DEFAULTS["codex"],
                "labels": {
                    "low": "Light",
                    "medium": "Medium",
                    "high": "High",
                    "xhigh": "Extra High",
                    "ultra": "Ultra",
                },
                "native_map": config.CODEX_EFFORT_MAP,
            },
        },
        "engine_modes": {
            "claude": {"control": "thinking", "default": config.CLAUDE_THINKING_DEFAULT},
            "codex": {"control": "fast", "default": False},
        },
    }


@app.get("/api/provider-usage")
def get_provider_usage(refresh: bool = False):
    """Live remaining Claude and Codex account windows, sourced locally."""
    return provider_usage.snapshot(force=refresh)


# ---- workspaces (the folder tab an agent runs in, Phase 10) ------------------
@app.get("/api/workspaces")
def list_workspaces():
    """Folders Roman can scope a run to — the workspace picker's options."""
    return {"workspaces": config.list_workspaces()}


@app.get("/api/workspace/tree")
def workspace_tree(cwd: str | None = None, path: str | None = None):
    try:
        return workspace.list_directory(cwd, path)
    except workspace.WorkspaceError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/workspace/file")
def workspace_file(cwd: str | None = None, path: str = ""):
    try:
        return workspace.read_file(cwd, path)
    except workspace.WorkspaceError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/workspace/status")
def workspace_status(cwd: str | None = None):
    try:
        return workspace.git_status(cwd)
    except workspace.WorkspaceError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/workspace/diff")
def workspace_diff(cwd: str | None = None, path: str | None = None):
    try:
        return workspace.git_diff(cwd, path)
    except workspace.WorkspaceError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/workspace/search")
def workspace_search(cwd: str | None = None, q: str = "", limit: int = 100):
    try:
        return workspace.search_text(cwd, q, limit)
    except workspace.WorkspaceError as exc:
        raise HTTPException(400, str(exc)) from exc


class VerificationRequest(BaseModel):
    check: str = Field(min_length=1, max_length=200)
    cwd: str | None = None
    visible_console: bool = False


@app.get("/api/verification")
def verification_checks(cwd: str | None = None):
    try:
        return verification.discover_checks(cwd)
    except verification.VerificationError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/verification")
def run_verification(body: VerificationRequest):
    try:
        resolved = config.resolve_workspace(body.cwd) if body.cwd else str(config.WORKBENCH.resolve())
        verification.resolve_check(resolved, body.check)
    except (ValueError, verification.VerificationError) as exc:
        raise HTTPException(400, str(exc)) from exc
    job = jobs.enqueue(
        "verify",
        {
            "check": body.check,
            "cwd": resolved,
            "visible_console": body.visible_console,
        },
    )
    return job.to_dict()


# ---- MCP servers the engines can reach (Phase 12) ---------------------------
@app.get("/api/mcp")
def list_mcp():
    """MCP servers a run already inherits from the user's CLI config.

    Conductor doesn't manage these — it runs the real CLIs, which pick up
    Roman's configured servers automatically. This just surfaces them so the UI
    can show what tools an agent can reach.
    """
    return {"servers": mcp.all_servers()}


# ---- attachments (drag an image/file into the chat, Phase 11) ----------------
_SAFE_NAME = re.compile(r"[^a-zA-Z0-9._-]")


@app.post("/api/upload")
async def upload_file(file: UploadFile = File(...)):
    """Store an uploaded file and return a local path to attach to a run.

    The path is what gets passed to Codex's -i. Names are sanitized and made
    unique with a short prefix so two uploads of "screenshot.png" never collide
    or let a crafted name escape the upload dir.
    """
    config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    raw = await file.read()
    if len(raw) > config.MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"file too large (max {config.MAX_UPLOAD_BYTES // (1024*1024)} MB)")
    safe = _SAFE_NAME.sub("_", file.filename or "file")
    dest = config.UPLOAD_DIR / f"{uuid.uuid4().hex[:8]}_{safe}"
    dest.write_bytes(raw)
    is_image = (file.content_type or "").startswith("image/")
    return {"path": str(dest), "name": file.filename, "is_image": is_image, "size": len(raw)}


# ---- agent registry ----------------------------------------------------------
@app.get("/api/agents")
def list_agents():
    return {"agents": agents.list_agents()}


@app.get("/api/agents/scorecards")
def agent_scorecards():
    return {"scorecards": evaluation.agent_scorecards()}


@app.post("/api/agents")
def save_agent(body: AgentRequest):
    """Create or update one of Conductor's own agents."""
    try:
        return agents.save_agent(
            agent_id=body.id,
            name=body.name,
            description=body.description,
            prompt=body.prompt,
            engine=body.engine,
            model=body.model,
            effort=body.effort,
            thinking=body.thinking,
            permission_mode=body.permission_mode,
            sandbox=body.sandbox,
            tools=body.tools,
            disallowed_tools=body.disallowed_tools,
        )
    except agents.AgentError as exc:
        raise HTTPException(400, str(exc)) from exc


# ---- agent memory (Phase 3b) -------------------------------------------------
class MemoryRequest(BaseModel):
    note: str = Field(min_length=1)


@app.get("/api/agents/{agent_id}/memory")
def get_memory(agent_id: str):
    if agents.get_agent(agent_id) is None:
        raise HTTPException(404, "agent not found")
    return {"agent": agent_id, "memory": memory.read(agent_id)}


@app.post("/api/agents/{agent_id}/memory")
def add_memory(agent_id: str, body: MemoryRequest):
    if agents.get_agent(agent_id) is None:
        raise HTTPException(404, "agent not found")
    try:
        return {"agent": agent_id, "memory": memory.append(agent_id, body.note)}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.delete("/api/agents/{agent_id}/memory")
def clear_memory(agent_id: str):
    if agents.get_agent(agent_id) is None:
        raise HTTPException(404, "agent not found")
    try:
        return {"agent": agent_id, "cleared": memory.clear(agent_id)}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


# ---- reviewable agent learning ----------------------------------------------
@app.get("/api/knowledge")
def list_knowledge(status: str = "pending", agent_id: str | None = None, limit: int = 100):
    if status not in {"pending", "accepted", "rejected", "invalidated"}:
        raise HTTPException(400, "invalid knowledge status")
    return {
        "candidates": history.list_knowledge_candidates(
            status=status, agent_id=agent_id, limit=limit
        )
    }


@app.post("/api/knowledge/{candidate_id}/accept")
def accept_knowledge(candidate_id: int):
    try:
        return knowledge.accept(candidate_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/knowledge/{candidate_id}/reject")
def reject_knowledge(candidate_id: int):
    try:
        return knowledge.reject(candidate_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.delete("/api/agents/{agent_id}")
def delete_agent(agent_id: str):
    existing = agents.get_agent(agent_id)
    if existing is None:
        raise HTTPException(404, "agent not found")
    if not existing.get("editable"):
        # Workbench agents are read-only here on purpose - they are Roman's real
        # working agents, not Conductor's to delete.
        raise HTTPException(403, "this agent lives outside Conductor and is read-only")
    try:
        agents.delete_agent(agent_id)
        # Drop the memory too: ids are reusable, and a new agent created under a
        # recycled id would otherwise inherit a stranger's recollections.
        memory.clear(agent_id)
    except (agents.AgentError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"deleted": agent_id}


# ---- chat / run --------------------------------------------------------------
@app.post("/api/chat")
def create_chat(body: ChatRequest):
    # None means "not chosen" - the agent definition or the default fills it in.
    if body.engine is not None and body.engine not in jobs.engines.ENGINES:
        raise HTTPException(400, f"unknown engine: {body.engine}")
    definition = agents.get_agent(body.agent) if body.agent else None
    effective_engine = body.engine or (definition or {}).get("engine") or "claude"
    if body.load is not None and body.load not in config.effort_levels(effective_engine):
        raise HTTPException(400, f"unknown {effective_engine} effort level: {body.load}")
    if body.speed is not None and body.speed not in config.SPEED_LEVELS:
        raise HTTPException(400, f"unknown speed: {body.speed}")
    if body.speed == "fast" and effective_engine != "codex":
        raise HTTPException(400, "fast mode is available only for codex")
    if body.thinking is not None and effective_engine != "claude":
        raise HTTPException(400, "thinking mode is available only for claude")
    # Validate here rather than let an arbitrary string reach the CLI argv.
    if body.sandbox is not None and body.sandbox not in config.CODEX_SANDBOX_MODES:
        raise HTTPException(400, f"unknown sandbox mode: {body.sandbox}")
    # A workspace (cwd) must resolve to a real dir under an allowed root — this
    # is the guardrail that stops "run in this folder" from meaning "anywhere on
    # disk". Normalize to the resolved absolute path so the runner gets a clean
    # cwd, not whatever relative/symlinked string the UI happened to send.
    payload = body.model_dump()
    if body.cwd:
        try:
            payload["cwd"] = config.resolve_workspace(body.cwd)
        except ValueError as exc:
            raise HTTPException(400, f"invalid workspace: {exc}")
    # Attached images must be files this backend actually saved (under UPLOAD_DIR)
    # — never an arbitrary path the client names, which would hand a CLI any file
    # on disk. Resolve and confirm each is inside the upload dir.
    if body.images:
        upload_root = config.UPLOAD_DIR.resolve()
        clean_images = []
        clean_attachments = []
        from pathlib import Path as _Path
        for img in body.images:
            p = _Path(img).resolve()
            if upload_root not in p.parents or not p.is_file():
                raise HTTPException(400, f"invalid attachment: {img}")
            clean_images.append(str(p))
            mime = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
            clean_attachments.append(
                {"path": str(p), "name": p.name, "is_image": mime.startswith("image/")}
            )
        payload["images"] = clean_images
        payload["attachments"] = clean_attachments
    # Fail fast on an unknown agent instead of silently running the raw prompt
    # with no system prompt at all.
    if body.agent and definition is None:
        raise HTTPException(404, f"unknown agent: {body.agent}")
    # Either Roman picks the agent or the plan does; honouring one and ignoring
    # the other silently would be worse than refusing.
    if body.orchestrate and body.agent:
        raise HTTPException(400, "choose either an agent or orchestration, not both")
    # Bump the thread so it rises to the top of the list, and let the first user
    # message name it (title stays put once set).
    if body.conversation_id:
        title = (body.prompt or "").strip().replace("\n", " ")[:60] or "Новый чат"
        history.touch_conversation(body.conversation_id, time.time(), title=title)
    job = jobs.enqueue("orchestrate" if body.orchestrate else "chat", payload)
    return job.to_dict()


# ---- conversations (threads, Phase 14) ---------------------------------------
class ConversationRequest(BaseModel):
    title: str = "Новый чат"


class RenameRequest(BaseModel):
    title: str = Field(min_length=1, max_length=120)


class PinRequest(BaseModel):
    pinned: bool = True


@app.get("/api/conversations")
def list_conversations(archived: bool = False):
    return {"conversations": history.list_conversations(archived=archived)}


@app.get("/api/export")
def export_backup():
    """Download a portable local snapshot without runtime files or credentials."""
    active = history.list_conversations(limit=10_000)
    archived = history.list_conversations(limit=10_000, archived=True)
    agent_rows = []
    for agent in agents.list_agents():
        row = {
            key: value
            for key, value in agent.items()
            if key not in {"file", "source"}
        }
        try:
            row["memory"] = memory.read(agent["id"])
        except ValueError:
            row["memory"] = ""
        agent_rows.append(row)
    payload = {
        "schema_version": 5,
        "generated_at": time.time(),
        "conversations": [
            {
                **conversation,
                "runs": [
                    history.get_job(run["id"]) or run
                    for run in history.conversation_runs(conversation["id"], limit=10_000)
                ],
            }
            for conversation in [*active, *archived]
        ],
        "agents": agent_rows,
        "knowledge": {
            status: history.list_knowledge_candidates(status=status, limit=10_000)
            for status in ("pending", "accepted", "rejected", "invalidated")
        },
        "run_evaluations": history.list_run_evaluations(limit=10_000),
    }
    stamp = time.strftime("%Y%m%d-%H%M%S")
    return Response(
        json.dumps(payload, ensure_ascii=False, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="conductor-backup-{stamp}.json"'},
    )


@app.post("/api/conversations")
def create_conversation(body: ConversationRequest):
    conv_id = uuid.uuid4().hex[:12]
    return history.create_conversation(conv_id, body.title.strip() or "Новый чат", time.time())


@app.get("/api/conversations/{conv_id}")
def get_conversation(conv_id: str):
    """The thread's runs, oldest-first — the transcript to rebuild in the UI."""
    return {"conversation": conv_id, "runs": history.conversation_runs(conv_id)}


@app.patch("/api/conversations/{conv_id}")
def rename_conversation(conv_id: str, body: RenameRequest):
    history.rename_conversation(conv_id, body.title.strip())
    return {"conversation": conv_id, "title": body.title.strip()}


@app.post("/api/conversations/{conv_id}/archive")
def archive_conversation(conv_id: str):
    if not history.archive_conversation(conv_id):
        raise HTTPException(404, "active conversation not found")
    return {"conversation": conv_id, "archived": True}


@app.post("/api/conversations/{conv_id}/restore")
def restore_conversation(conv_id: str):
    if not history.restore_conversation(conv_id):
        raise HTTPException(404, "archived conversation not found")
    return {"conversation": conv_id, "archived": False}


@app.post("/api/conversations/{conv_id}/pin")
def pin_conversation(conv_id: str, body: PinRequest):
    if not history.pin_conversation(conv_id, body.pinned):
        raise HTTPException(404, "active conversation not found")
    return {"conversation": conv_id, "pinned": body.pinned}


@app.delete("/api/conversations/{conv_id}")
def delete_conversation(conv_id: str):
    removed = history.delete_conversation(conv_id)
    # Drop any in-memory runs of this thread too.
    for jid, j in list(jobs.JOBS.items()):
        if (j.params or {}).get("conversation_id") == conv_id:
            jobs.JOBS.pop(jid, None)
    return {"deleted": conv_id, "runs_removed": removed}


@app.get("/api/runs")
def list_runs():
    return {"runs": [j.to_dict() for j in jobs.JOBS.values()]}


@app.get("/api/runs/history")
def runs_history(limit: int = 200):
    return {"runs": history.query_jobs(limit=limit)}


@app.delete("/api/runs/failed")
def clear_failed_runs(only_interrupted: bool = True):
    """Clear errored runs from history. Defaults to just restart-noise rows.

    Also drops them from the in-memory JOBS map so a still-open UI stops showing
    them without a reload.
    """
    removed = history.delete_errored_jobs(only_interrupted=only_interrupted)
    for jid, j in list(jobs.JOBS.items()):
        if j.status == "error" and (not only_interrupted or (j.error or "").startswith("interrupted")):
            jobs.JOBS.pop(jid, None)
    return {"cleared": removed}


@app.get("/api/runs/{run_id}")
def get_run(run_id: str):
    job = jobs.JOBS.get(run_id)
    if job is not None:
        return job.to_dict()
    snap = history.get_job(run_id)
    if snap is None:
        raise HTTPException(404, "run not found")
    return snap


@app.post("/api/runs/{run_id}/cancel")
def cancel_run(run_id: str):
    cancelled = jobs.cancel_run(run_id)
    if cancelled is None:
        raise HTTPException(404, "active run not found")
    if not cancelled:
        raise HTTPException(409, "run already finished")
    return {"id": run_id, "status": "cancelling"}


@app.post("/api/runs/{run_id}/pause")
def pause_run(run_id: str):
    paused = jobs.pause_run(run_id)
    if paused is None:
        raise HTTPException(404, "active run not found")
    if not paused:
        raise HTTPException(409, "run is not currently running")
    return jobs.JOBS[run_id].to_dict()


@app.post("/api/runs/{run_id}/resume")
def resume_run(run_id: str):
    resumed = jobs.resume_run(run_id)
    if resumed is None:
        raise HTTPException(404, "active run not found")
    if not resumed:
        raise HTTPException(409, "run is not paused")
    return jobs.JOBS[run_id].to_dict()


@app.post("/api/runs/{run_id}/retry")
def retry_run(run_id: str):
    source = jobs.JOBS.get(run_id)
    snapshot = source.to_dict() if source is not None else history.get_job(run_id)
    if snapshot is None:
        raise HTTPException(404, "run not found")
    try:
        job = jobs.retry_run(snapshot)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    conversation_id = (job.params or {}).get("conversation_id")
    if conversation_id:
        history.touch_conversation(conversation_id, time.time())
    return job.to_dict()


class RunEvaluationRequest(BaseModel):
    verdict: str
    note: str = Field(default="", max_length=2_000)


@app.get("/api/runs/{run_id}/evaluation")
def get_run_evaluation(run_id: str):
    if jobs.JOBS.get(run_id) is None and history.get_job(run_id) is None:
        raise HTTPException(404, "run not found")
    return {"evaluation": history.get_run_evaluation(run_id)}


@app.post("/api/runs/{run_id}/evaluation")
def save_run_evaluation(run_id: str, body: RunEvaluationRequest):
    try:
        previous = history.get_run_evaluation(run_id)
        saved = history.save_run_evaluation(run_id, body.verdict, body.note)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    corrections = 0
    correction_error = None
    previous_verdict = previous.get("verdict") if previous else None
    should_record_correction = (
        body.verdict == "needs_work" and previous_verdict != "needs_work"
    ) or (
        body.verdict == "useful" and previous_verdict == "needs_work"
    )
    if should_record_correction:
        try:
            corrections = knowledge.record_feedback_transition(run_id, body.verdict)
        except (OSError, ValueError) as exc:
            correction_error = str(exc)[:200]
            _log.warning("could not append learning correction for run %s: %s", run_id, exc)
    candidates = history.knowledge_candidates_for_run(run_id)
    saved["learning_feedback"] = {
        "pending": sum(item["status"] == "pending" for item in candidates),
        "invalidated": sum(item["status"] == "invalidated" for item in candidates),
        "accepted_corrections": corrections,
        "correction_error": correction_error,
    }
    return saved


@app.get("/api/runs/{run_id}/stream")
async def stream_run(run_id: str):
    """Server-Sent Events stream of a run's state in real time."""
    job = jobs.JOBS.get(run_id)
    if job is None:
        raise HTTPException(404, "run not found")

    async def gen():
        last = None
        while True:
            snap = job.to_dict()
            sig = (
                snap["status"],
                len(snap["logs"]),
                len(snap["steps"]),
                snap["activity"][-1]["seq"] if snap["activity"] else 0,
                json.dumps(snap["counts"]),
            )
            if sig != last:
                last = sig
                yield f"data: {json.dumps(snap)}\n\n"
            if snap["status"] in ("done", "error", "cancelled"):
                break
            await asyncio.sleep(0.3)

    return StreamingResponse(gen(), media_type="text/event-stream")


# ---- SSE ping (Phase 0 acceptance: prove the SSE channel works) --------------
@app.get("/api/ping/stream")
async def ping_stream():
    """Emit 3 heartbeat events then close — used to verify SSE end-to-end."""

    async def gen():
        for i in range(3):
            yield f"data: {json.dumps({'ping': i})}\n\n"
            await asyncio.sleep(0.3)
        yield f"data: {json.dumps({'done': True})}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")


@app.get("/api/health")
def health():
    return {
        "ok": True,
        "claude_bin": config.CLAUDE_BIN,
        "codex_bin": config.CODEX_BIN,
        "workbench": str(config.WORKBENCH),
        "engines": list(jobs.engines.ENGINES),
    }
