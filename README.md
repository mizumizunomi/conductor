# Conductor

Conductor is Roman's local control plane for Claude and Codex. One chat can run a saved specialist directly or ask the orchestrator to plan, delegate, verify, and synthesize a result. It is a personal Workbench tool, not a hosted multi-user product.

## What works now

- Persistent conversation threads with prior-turn context, search, pin, archive, and restore.
- Direct Claude/Codex runs plus automatic multi-agent orchestration.
- Per-agent engine, model, effort, maximum sandbox, Claude tool allow/deny policy, and persistent notes.
- Per-run read-only or workspace-write grant. The effective permission is the least privileged intersection of the run grant and agent maximum.
- Bounded parallel jobs, serialized writers per workspace, visible terminal mode, cancellation, SSE progress, tokens/cost, and changed-file artifacts.
- Local uploads with path validation and 30-day cleanup.
- Portable JSON backup of conversations, runs, agent definitions, and agent memory.
- SQLite history with 90-day run retention. Legacy unthreaded runs are migrated into a visible imported thread.

## Mental model

```text
Browser
  -> FastAPI API + SSE
      -> job queue
          -> direct agent
          -> or planner -> specialist DAG -> optional verifier -> synthesis
              -> Claude CLI / Codex CLI

Durable source: agent Markdown + SQLite history + agent memory files
Live truth: run snapshots and Git working tree
```

Claude is the default planner and analytical engine. Codex is the default code executor. This is a convention, not a hard-coded monopoly: every saved agent declares its own engine and maximum capabilities.

## Start locally

From PowerShell:

```powershell
Set-Location 'C:\AI Automation Workbench\projects\conductor\backend'
.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8787
```

```powershell
Set-Location 'C:\AI Automation Workbench\projects\conductor\frontend'
npm.cmd run dev
```

Open `http://localhost:5173`. Backend health is `http://127.0.0.1:8787/api/health`. Conductor shares ports 8787/5173 with the archived Workbench CRM, so do not run both.

## Verification

```powershell
Set-Location backend
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q

Set-Location ..\frontend
npm.cmd run test
npm.cmd run build
```

Formal pytest discovery is limited to `backend/tests`; old `_..._test.py` live probes are not collected because some of them touch runtime data or real models.

## Safety contract

- A new run starts read-only.
- Selecting workspace-write is explicit per run.
- An agent cannot elevate above its saved maximum.
- Claude receives a permission mode and tool allow/deny list; Codex receives its sandbox flag.
- Runs writing into the same workspace are serialized. Read-only work can stay parallel.
- Cancel stops queued jobs immediately and terminates the active CLI process tree.
- The archive action preserves history. Permanent deletion remains an API-level maintenance operation.
- Secrets, databases, uploads, memory, virtual environments, and build output are ignored by Git.

See [ARCHITECTURE.md](ARCHITECTURE.md) for data flow and recovery details, and [PLAN.md](PLAN.md) for project history.
