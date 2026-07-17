# Conductor architecture

## Request flow

```text
POST /api/chat
  -> validate workspace and uploaded paths
  -> persist queued Job
  -> bounded worker pool (max 3 jobs)
     -> direct: resolve agent + thread context -> engine
     -> auto: planner -> dependency DAG -> optional Ultracode verification -> synthesis
  -> persist snapshots/events in SQLite
  -> stream complete snapshots over SSE
  -> successful specialist output -> bounded knowledge proposal -> human review -> agent memory

GET/POST /api/verification
  -> discover an allowlisted project check id
  -> durable verify Job -> pytest or npm test/build/lint
  -> stream stdout and terminal status over the same SSE contract

GET /api/provider-usage
  -> Claude local OAuth session -> Anthropic usage endpoint
  -> Codex local app-server -> account/rateLimits/read + account/usage/read
  -> normalized remaining windows -> short in-memory cache
```

The UI keeps one active run per conversation, so work can continue in a background thread while Roman opens another. Reopening a thread rebuilds the transcript from SQLite rather than trusting transient React state.

## Capability boundary

There are two independent permission inputs:

| Input | Meaning |
|---|---|
| Agent maximum | What this role may ever do |
| Run grant | What Roman allows for this specific turn |

For Codex, `effective = min(agent maximum, run grant)` across `read-only < workspace-write < danger-full-access`. The web UI exposes only read-only and workspace-write per run. For Claude, read-only maps to `plan`; a writing grant uses the agent's saved permission mode, while allowed/disallowed tool lists still apply.

The planner, verifier, and synthesis calls are always non-writing. Specialist writes are guarded by a per-workspace async lock. This keeps independent read-only tasks parallel but prevents two agents from racing over the same files.

## Persistence

| Data | Store | Git |
|---|---|---|
| Agent definitions/policy | `agents/*.md` | versioned |
| Agent notes | `agents/memory/*.md` | ignored runtime state |
| Conversations, runs, events, telemetry, learning proposals | `backend/conductor.db` | ignored runtime state |
| Human run verdicts and agent scorecards | verdicts in SQLite; scorecards derived | ignored runtime state |
| Attachments | `backend/uploads/` | ignored, cleaned after 30 days |
| Portable backup | browser-downloaded JSON | outside repo |

Run history is retained for 90 days. Conversations remain even when their old runs are pruned, and archived conversations are soft-deleted. On startup, unfinished jobs are marked interrupted, legacy jobs without a conversation are migrated into `legacy-import`, and expired uploads are removed.

## Observability and artifacts

Each run snapshot contains status, timestamps, logs, steps, the validated orchestration plan, normalized
activity, usage counters, error, and result. Claude/Codex protocol events are converted at the runner boundary into a stable activity
contract (`status`, `message`, `reasoning`, `tool`, `tool_result`, `command`, `file`, `error`) before they
reach React. Every event has schema `conductor.activity.v1` and carries a stable id, engine, agent,
orchestration phase, sequence and timestamp. The raw CLI
protocol is not a frontend dependency.

Each model call contributes to aggregate input/output token and cost counters when the CLI reports them. Missing cost is left missing rather than estimated.

Account limits are separate from per-run counters. `provider_usage.py` queries both local provider sessions
in parallel and normalizes them into used/remaining percentage, active state, reset time and scope. The
snapshot is cached briefly in memory and is not persisted. Claude's access token is read only for the
outbound Anthropic request and is never serialized; Codex authentication stays inside its app-server.
Failures remain provider-scoped `unavailable` states, so one provider cannot block workspace boot.

For a writing run in a Git workspace, Conductor fingerprints dirty/untracked files immediately before and after the protected engine call. The resulting `changed_files` list shows the delta created during that run, including a file that was already dirty and changed again. It is an audit hint, not an automatic commit or proof that the code is correct.

### Workspace inspection API

`workspace.py` provides five read-only endpoints: directory listing, text-file preview, workspace text
search, Git status and per-file diff. Every request resolves the selected workspace through the same allowlist used for agent
execution, then resolves the requested path again below that root. Traversal and symlink escapes fail
before filesystem access. Generated/dependency directories are hidden; secrets, credentials, keys,
binary files and files above 2 MB are not previewed. Directory/status results are capped at 1000 entries
and diff output at 500k characters.

Search uses fixed-string ripgrep with generated/dependency and sensitive globs excluded, then validates
every returned path through the same preview guard before returning it. The React Workspace Console polls
status and the currently open file/diff while a run is active. This is visibility only: it does not expose
a shell input, write endpoint, automatic apply, commit, merge or push.

### Local verification

`verification.py` inspects the selected root and immediate project directories. It exposes only local
pytest environments and existing package scripts named `test`, `build`, or `lint`. The POST endpoint
accepts the discovered id rather than argv; the id is rediscovered before every run, preventing a client
from smuggling arbitrary command text. Verification uses the normal job queue, persistence, cancellation,
per-workspace writer lock and process-tree timeout. Its stdout is visible in the Checks terminal.

### Product shell

The React shell keeps the execution data model unchanged but separates navigation concerns: threads on
the left, Chat/Workspace in the center, and a tabbed Run/Agents/Learn/Usage/System Inspector on the right. Both side
panes collapse without unmounting active job subscriptions; their preferences stay browser-local. The
command palette indexes local actions, loaded threads and the agent registry - it performs existing UI
actions and never adds a generic command-execution path.

`CommandPalette.jsx` owns keyboard search/navigation, `InspectorPanel.jsx` presents derived run state,
and `commandPaletteState.js` keeps search/index bounds testable without a browser renderer. Provider events,
SSE ownership and write permissions remain in their existing layers.

## Run control

`POST /api/runs/{id}/cancel` sets a thread-safe event shared by the queue, job, engine wrapper, and subprocess runner. A queued run becomes terminal immediately. A running run kills the CLI process tree and ends as `cancelled`; SSE treats it as a terminal state.

`pause` is deliberately cooperative rather than pretending that a provider CLI can be safely frozen mid-call.
The request moves the run through `pausing` to `paused` at the next checkpoint between planning, specialist
steps, verification, synthesis, or the end of a direct call. `resume` opens the same checkpoint. `retry`
accepts only terminal snapshots, clones their parameters and stores `retry_of` on the new run.

## Reviewable agent learning

`knowledge.py` derives at most one idempotent proposal per successful run/agent. A proposal contains a
bounded objective, outcome, run id, changed-file evidence and confidence; obvious secret-bearing text is
skipped. Candidates stay in SQLite with `pending`, `accepted`, or `rejected` status. Accepting appends a
dated note through the existing bounded memory module. There is no direct generated-output-to-prompt path.

Human evaluation is a second hard gate. `needs_work` atomically changes pending proposals for that run to
`invalidated`; a corrected `useful` verdict restores only those invalidated rows to pending. Explicit human
rejections remain rejected. Accepted memory is append-only and therefore never erased silently: a later
verdict transition appends a correction or revalidation note with the source run id.

## Evaluation loop

Terminal runs accept an editable `useful` or `needs_work` human verdict with an optional bounded note.
`evaluation.py` attributes direct runs to their selected agent and orchestration runs to contributing
specialists, then derives operational completion, human usefulness, duration, token, and learning counts.
These are descriptive scorecards, not a hidden reward function. Invalidated learning is counted separately
from explicit rejection. `routing_ready` only indicates at least
five human-reviewed runs; current planner prompts and routing remain unchanged.

## Recovery

- Backend restart: persisted threads/runs reload from SQLite; orphaned active jobs become interrupted rather than hanging forever.
- Failed run: the error remains in its thread and can be cleared without deleting successful turns.
- Accidental conversation cleanup: use archive/restore in the UI. Permanent API deletion is intentionally not exposed there.
- Local-state loss: use the System panel's JSON export regularly. The export contains conversations with runs plus agent definitions and memory, but no credentials or uploaded file contents.
- Concurrent edits: writing agents are serialized per selected workspace. Conductor does not auto-merge, commit, push, or create worktrees.

## Deliberate limits

- Single trusted local user; there is no authentication layer.
- CLI reasoning traces are not exposed by the current headless protocols.
- Claude account usage currently follows the local Claude Code OAuth `/usage` integration. A provider-side
  protocol change degrades that card to unavailable; Conductor does not scrape browser sessions or guess limits.
- Semantic/RAG retrieval is not enabled. The current automated layer is structured, bounded and review-gated;
  vector retrieval waits for a real corpus and evaluation set.
- Automatic worktree/merge/push is not enabled. Writes are serialized, and repository-changing Git operations remain explicit user decisions.
