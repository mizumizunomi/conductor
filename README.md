# Conductor

Conductor is Roman's local control plane for Claude and Codex. One chat can run a saved specialist directly or ask the orchestrator to plan, delegate, verify, and synthesize a result. It is a personal Workbench tool, not a hosted multi-user product.

![Conductor orchestration workspace](docs/screenshots/main-view.png)

## What works now

- Persistent conversation threads with prior-turn context, search, pin, archive, and restore.
- Direct Claude/Codex runs plus automatic multi-agent orchestration.
- Explicit composer roles: `Claude - orchestrator` is the default; `Codex - executor` is a
  direct workspace-write continuity path when Claude is unavailable.
- Engine-specific Effort controls: Claude exposes Low/Medium/High/Extra High/Max/Ultracode plus
  independent Thinking; Codex exposes Light/Medium/High/Extra High/Ultra plus independent Fast.
- Per-agent engine, model, effort, Claude Thinking default, maximum sandbox, tool policy, and persistent notes.
- Per-run read-only or workspace-write grant. The effective permission is the least privileged intersection of the run grant and agent maximum.
- Bounded parallel jobs, serialized writers per workspace, visible terminal mode, cooperative pause/resume,
  cancellation, retry with provenance, SSE progress, tokens/cost, and changed-file artifacts.
- Local uploads with path validation and 30-day cleanup.
- An in-app Workspace Console with normalized agent activity, parallel-agent lanes, live Git status,
  per-file diff, safe file browsing, workspace-wide code search, code preview, filtering, and
  historical run inspection.
- Project-defined pytest/npm test/build/lint checks can be started from the Workspace Console with
  live output and cancellation. The browser can only select commands discovered by the backend.
- Desktop product shell with collapsible thread/inspector panes, persisted layout preferences,
  a searchable command palette, quick-start task presets and a tabbed Run/Agents/Learn/Usage/System inspector.
- Live Claude and Codex account-capacity meters. Claude windows come from the same local OAuth usage
  source as Claude Code `/usage`; Codex windows come from its local app-server. Missing provider data is
  shown as unavailable rather than estimated.
- The Run inspector exposes the validated orchestration DAG and live node state. Pause is cooperative:
  an external model/tool call finishes before execution waits at the next safe checkpoint.
- A reviewable Knowledge Inbox automatically proposes bounded experience from successful agent work.
  Nothing reaches runtime memory until it is accepted; rejected proposals never enter prompts.
- Finished runs can be labelled `Useful result` or `Needs work` with a review note. Agent scorecards keep
  technical completion separate from human usefulness and expose sample size before any adaptive routing.
- Human outcome feedback gates learning candidates: `Needs work` quarantines pending experience as
  invalidated; changing the verdict to `Useful` restores it for review. If already accepted memory is
  relabelled later, Conductor appends an auditable correction instead of rewriting history silently.
- Portable JSON backup of conversations, runs, agent definitions, agent memory, and learning proposals.
- SQLite history with 90-day run retention. Legacy unthreaded runs are migrated into a visible imported thread.

## Mental model

```text
Browser
  -> FastAPI API + SSE
      -> job queue
          -> direct agent
          -> or planner -> observable specialist DAG -> optional verifier -> synthesis
          -> or local project verification -> pytest/npm
              -> Claude CLI / Codex CLI

Durable source: agent Markdown + SQLite history/learning inbox + accepted agent memory files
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

Frontend tests run through a small custom Node ESM loader (`frontend/test/register.mjs` +
`jsx-loader.mjs`) that strips JSX via `esbuild` before Node's built-in test runner imports a
`.jsx` file — not Jest or React Testing Library, matching the project's minimal-dependency stance.
Component-level tests mount real components in `jsdom`.

Formal pytest discovery is limited to `backend/tests`; old `_..._test.py` live probes are not collected because some of them touch runtime data or real models.

## Safety contract

- A new run starts read-only.
- Selecting workspace-write is explicit per run.
- An agent cannot elevate above its saved maximum.
- Claude receives a permission mode and tool allow/deny list; Codex receives its sandbox flag.
- Runs writing into the same workspace are serialized. Read-only work can stay parallel.
- Pause waits at the next safe orchestration checkpoint; resume continues the same run.
- Cancel stops queued jobs immediately and terminates the active CLI process tree.
- Retry clones only terminal runs and records `retry_of`; it never mutates the original evidence.
- Automated learning is local, bounded and review-gated. Common secret-bearing runs are not proposed.
- Human run evaluations are editable and local. Scorecards are advisory; the orchestrator does not use
  them for routing until a later policy is explicitly enabled and adequately evaluated.
- The archive action preserves history. Permanent deletion remains an API-level maintenance operation.
- Secrets, databases, uploads, memory, virtual environments, and build output are ignored by Git.
- Provider credentials remain local: usage adapters read existing CLI sessions in memory, call only the
  matching provider, and never include tokens in API responses, logs, SQLite, or backups.
- The code viewer is read-only and workspace-scoped. It blocks traversal, binary/oversized files,
  `.env`, credentials, private keys, and common generated dependency directories.
- Verification accepts a discovered check id, never raw shell text. Only pytest and existing
  package scripts named test/build/lint are eligible.

## Workspace Console

Every new run opens the `Workspace` view. `Activity` follows normalized events from Claude and Codex:
session state, agent messages, tool calls/results, commands and their output, file-change events,
reasoning summaries exposed by the CLI, retries, cancellation, and terminal status. Actor lanes show
which planner/specialist/verifier is producing each event, summarized as a human-readable current
action ("Reading config.py" rather than a bare "Read" tool title) plus a rollup of what that agent
has done so far (tool/command/file/error counts) — the raw event list stays available for anyone who
wants the full log; click a lane to filter it.

`Changes` polls Git while an agent works and refreshes an open diff in place. Files attributed to the
selected run are marked `this run`. `Files` is a read-only directory browser, debounced workspace
text search and line-numbered code viewer; a search result opens the source at the matched line.
`Checks` discovers project pytest/npm commands, starts them through the same durable queue/SSE path,
streams their terminal output and supports cancellation. Click any historical assistant message to
reopen that run's activity. Use `Ctrl/Cmd+J` to toggle Chat/Workspace and `Ctrl/Cmd+K` to focus the
composer.

Use `Ctrl/Cmd+P` for the command palette (actions, threads and agents), `Ctrl/Cmd+B` to toggle the
thread sidebar, `Ctrl/Cmd+\\` to toggle Inspector, and `Alt+1..4` to switch Workspace tabs. The
composer grows with the prompt and both side-panel preferences persist in local storage. At narrow widths,
Role and Workspace selectors own a full row and native option menus use an explicit dark color scheme.
Effort is a provider-specific selector rather than a shared slider; the adjacent mode switch becomes
Thinking for Claude and Fast for Codex, so unsupported combinations are not shown.
The Learn tab reviews automatic agent-memory proposals; `Accept to memory` is the only promotion path.
The Usage tab shows each active/inactive provider window, remaining percentage, reset time, source and
last refresh; compact header meters open the same detail view. The composer also shows capacity for the
currently selected engine. At 25% or less it presents an explicit fallback action, but never changes
Claude/Codex roles by itself. Codex account activity is shown as a recent token mini-chart.

See [ARCHITECTURE.md](ARCHITECTURE.md) for data flow and recovery details.
