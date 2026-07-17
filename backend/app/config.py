"""Central paths and constants for the Conductor backend.

Conductor is a personal multi-agent workbench: a local site where Roman sets a
task in chat and headless agents (Codex + Claude) execute it. This module pins
the two CLI binaries, the agent-definition directories, and the load/effort and
speed mappings that the two engines expose differently.

All facts here were verified live against the installed CLIs (see PLAN.md §2/§6).
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

# Conductor project root = two levels up from this file:
#   <ROOT>/backend/app/config.py
PROJECT_ROOT = Path(__file__).resolve().parents[2]

# The Workbench root holds the shared agent definitions and the Obsidian vault.
#   <WORKBENCH>/projects/conductor/backend/app/config.py
WORKBENCH = Path(__file__).resolve().parents[4]

# ---- CLI binaries ------------------------------------------------------------
# Claude Code CLI: on PATH as claude.cmd on Windows; fall back to bare name.
CLAUDE_BIN = shutil.which("claude") or "claude"

# Codex CLI: NOT on PATH (installed under the user's .codex dir). Two installs
# exist and only one is usable:
#
#   plugins/.plugin-appserver/  0.144.2       complete  -> file writes WORK
#   .sandbox-bin/               0.144.0-alpha  no host  -> file writes FAIL
#
# Codex spawns `codex-code-mode-host.exe` from its OWN directory to apply file
# edits. That helper is missing from .sandbox-bin, so an agent there can read and
# reason but every write dies with "the workspace execution host is unavailable"
# (verified live). Prefer the complete install; never mix binaries across the two
# (a 0.144.2 host under an alpha codex is an untested pairing).
_CODEX_CANDIDATES = [
    Path.home() / ".codex" / "plugins" / ".plugin-appserver" / "codex.exe",
    Path.home() / ".codex" / ".sandbox-bin" / "codex.exe",
]


def _find_codex() -> str:
    for path in _CODEX_CANDIDATES:
        # Require the host helper beside the binary — its absence is exactly the
        # failure above, and it is cheaper to detect here than mid-run.
        if path.exists() and (path.parent / "codex-code-mode-host.exe").exists():
            return str(path)
    for path in _CODEX_CANDIDATES:
        if path.exists():
            return str(path)
    return shutil.which("codex") or "codex"


CODEX_BIN = _find_codex()

# ---- Agent definitions -------------------------------------------------------
# Conductor READS these (does not vendor them). Claude subagents live as .md with
# frontmatter; Codex agents under its own dir. An agent = definition + memory +
# runs (see PLAN.md §3); memory/runs are added in Phase 3.
CLAUDE_AGENTS_DIR = WORKBENCH / ".claude" / "agents"
CODEX_AGENTS_DIR = WORKBENCH / ".codex" / "agents"

# Agents created inside Conductor's UI land HERE, not in the Workbench dirs
# above. Those hold Roman's real working agents; a create/edit form must never
# overwrite them. Conductor reads all three and writes only to this one.
OWN_AGENTS_DIR = PROJECT_ROOT / "agents"

# What each agent remembers across runs — one Markdown file per agent id. This
# is runtime state, not a definition: gitignored, unlike the agents themselves.
MEMORY_DIR = OWN_AGENTS_DIR / "memory"

# The Obsidian vault — Roman's curated long-term knowledge base (Phase 13).
# Agents run with the Workbench root readable, so they CAN already open these
# files; the point of wiring it here is to TELL them it exists and how to read
# it cheaply (Index -> MOC -> one note), the same routing the root CLAUDE.md
# uses. VAULT_INDEX is the entry point that convention starts from.
VAULT_DIR = WORKBENCH / "Obsidian" / "Workbench"
VAULT_INDEX = VAULT_DIR / "00 Index.md"

# ---- Workspaces (the "tab" an agent runs in, Phase 10) -----------------------
# The UI lets Roman pick which folder an agent works in — its cwd. A run may
# only be scoped to a directory UNDER one of these roots. This is the guardrail
# that keeps "pick a workspace" from becoming "run an agent anywhere on disk":
# an arbitrary path (C:\Windows, a traversal out of the repo) is refused before
# it reaches a CLI. The Workbench root and the projects dir cover every real
# working tree Roman has; add more roots here if that ever changes.
WORKSPACE_ROOTS = [WORKBENCH, WORKBENCH / "projects"]


def resolve_workspace(path: str | None) -> str | None:
    """Validate a requested workspace dir, or raise ValueError.

    Returns the resolved absolute path when it is an existing directory under a
    WORKSPACE_ROOT; None when no path was given (caller falls back to default).
    Symlinks are resolved first so a link cannot smuggle a run outside a root.
    """
    if not path:
        return None
    from pathlib import Path as _Path

    candidate = _Path(path).resolve()
    if not candidate.is_dir():
        raise ValueError(f"not a directory: {path}")
    for root in WORKSPACE_ROOTS:
        root_resolved = root.resolve()
        if candidate == root_resolved or root_resolved in candidate.parents:
            return str(candidate)
    raise ValueError(f"workspace not under an allowed root: {path}")


def list_workspaces() -> list[dict]:
    """Immediate subfolders of each workspace root, plus the roots themselves.

    This is what populates the UI's workspace picker — the "tabs" Roman can
    switch between. Kept shallow (one level) on purpose: a full recursive tree
    would be noise for choosing where an agent runs.
    """
    seen: set[str] = set()
    out: list[dict] = []
    for root in WORKSPACE_ROOTS:
        root = root.resolve()
        entries = [root]
        try:
            # Skip dot-dirs (.git, .claude, .codex, .agent-runs…): they are tooling
            # state, not working trees Roman would pick as a workspace.
            entries += sorted(
                p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")
            )
        except OSError:
            pass
        for p in entries:
            key = str(p)
            if key in seen:
                continue
            seen.add(key)
            out.append({"path": key, "name": p.name or key})
    return out


# Where uploaded attachments (images/files, Phase 11) are stored before being
# handed to an engine. Under the project so a queued run can still find them
# after the request that uploaded them returns; gitignored as runtime state.
UPLOAD_DIR = Path(
    os.environ.get("CONDUCTOR_UPLOAD_DIR", PROJECT_ROOT / "backend" / "uploads")
).resolve()

# Cap upload size — a personal tool has no reason to accept huge files, and an
# unbounded upload is a trivial way to fill the disk.
MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB

# ---- Local durable state -----------------------------------------------------
# Run history (logs/steps/results) survives backend restarts. Not job-search —
# this is Conductor's own orchestration history.
HISTORY_DB = Path(
    os.environ.get("CONDUCTOR_DB_PATH", PROJECT_ROOT / "backend" / "conductor.db")
).resolve()

# How long a finished run's full transcript stays in conductor.db before
# startup prunes it (Phase 7). Personal single-user tool, so this is a simple
# ceiling rather than a real retention policy: 90 days comfortably outlives
# "what did I ask it last week" without letting the DB grow unbounded.
HISTORY_RETENTION_DAYS = 90
UPLOAD_RETENTION_DAYS = 30

# ---- Models (Sonnet <-> Opus only; NO Haiku, per Roman) ----------------------
CLAUDE_MODELS = {
    "sonnet": "claude-sonnet-5",
    "opus": "claude-opus-4-8",
}
CLAUDE_DEFAULT_MODEL = "sonnet"
CLAUDE_PERMISSION_MODES = ["plan", "default", "dontAsk", "acceptEdits", "auto"]

CODEX_DEFAULT_MODEL = "gpt-5.6-sol"

# Codex file-write policy. read-only is the safe default: a chat turn answers and
# reasons but cannot touch the disk. A worker that must edit files opts in to
# workspace-write per call. danger-full-access is never a default here.
CODEX_SANDBOX_MODES = ["read-only", "workspace-write", "danger-full-access"]
CODEX_SANDBOX_DEFAULT = "read-only"


def restrict_sandbox(agent_max: str | None, run_grant: str | None) -> str:
    """Return the least-privileged sandbox allowed by both agent and run.

    Agent definitions declare the maximum they may need. A concrete run must
    grant writes explicitly and can always downscope that maximum.
    """
    rank = {mode: index for index, mode in enumerate(CODEX_SANDBOX_MODES)}
    agent = agent_max if agent_max in rank else CODEX_SANDBOX_DEFAULT
    grant = run_grant if run_grant in rank else CODEX_SANDBOX_DEFAULT
    return min((agent, grant), key=rank.__getitem__)

# ---- Engine-specific effort profiles ----------------------------------------
# Effort is intentionally NOT a shared scale. Conductor exposes the controls
# Roman uses in each surface and translates only where the installed CLI has a
# smaller native vocabulary.
#
# Claude Code 2.1.77 accepts low | medium | high | max. The two upper Conductor
# profiles add product behaviour on top of that native ceiling:
#   extra_high -> native max
#   max        -> native max + one-turn `ultrathink` guidance (engines.py)
#   ultracode  -> max guidance + parallel execution/verification (jobs.py)
# Thinking remains a separate boolean and is never inferred from this scale.
#
# Codex accepts the five levels Roman asked to see directly. Ultra is a genuine
# model_reasoning_effort value on supported current models; unsupported models
# report that provider error rather than being silently downgraded.
CLAUDE_LOAD_LEVELS = [
    "low", "medium", "high", "extra_high", "max", "ultracode",
]
CODEX_LOAD_LEVELS = ["low", "medium", "high", "xhigh", "ultra"]
LOAD_LEVELS_BY_ENGINE = {
    "claude": CLAUDE_LOAD_LEVELS,
    "codex": CODEX_LOAD_LEVELS,
}
LOAD_DEFAULT = "high"
LOAD_DEFAULTS = {"claude": LOAD_DEFAULT, "codex": LOAD_DEFAULT}

# Kept as the union for old callsites/history import. New validation must use
# effort_levels(engine), otherwise a Claude-only profile could reach Codex.
LOAD_LEVELS = list(dict.fromkeys(CLAUDE_LOAD_LEVELS + CODEX_LOAD_LEVELS))

CLAUDE_EFFORT_MAP = {
    "low": "low",
    "medium": "medium",
    "high": "high",
    "extra_high": "max",
    "max": "max",
    "ultracode": "max",
}
CODEX_EFFORT_MAP = {
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "xhigh",
    "ultra": "ultra",
}


def effort_levels(engine: str) -> list[str]:
    """Return the only effort keys valid for one engine."""
    return LOAD_LEVELS_BY_ENGINE.get(engine, [])


def validate_effort(engine: str, effort: str | None) -> str:
    """Normalize an omitted effort or reject an engine-incompatible value."""
    value = effort or LOAD_DEFAULTS.get(engine, LOAD_DEFAULT)
    if value not in effort_levels(engine):
        raise ValueError(f"unknown {engine} effort level: {value}")
    return value


def is_ultra_profile(engine: str, effort: str | None) -> bool:
    """Whether this profile opts into Conductor's deepest orchestration path."""
    return (engine == "claude" and effort == "ultracode") or (
        engine == "codex" and effort == "ultra"
    )


_EFFORT_BRIDGE = {
    ("claude", "codex"): {
        "low": "low",
        "medium": "medium",
        "high": "high",
        "extra_high": "xhigh",
        "max": "xhigh",
        "ultracode": "ultra",
    },
    ("codex", "claude"): {
        "low": "low",
        "medium": "medium",
        "high": "high",
        "xhigh": "extra_high",
        "ultra": "ultracode",
    },
}


def bridge_effort(source_engine: str, target_engine: str, effort: str | None) -> str:
    """Carry an orchestrator profile across engines without leaking its key."""
    source = validate_effort(source_engine, effort)
    if source_engine == target_engine:
        return source
    try:
        return _EFFORT_BRIDGE[(source_engine, target_engine)][source]
    except KeyError as exc:
        raise ValueError(
            f"cannot bridge effort {source!r} from {source_engine} to {target_engine}"
        ) from exc

# ---- Speed (separate axis from effort) ---------------------------------------
# Fast is a Codex-only axis (service_tier). Claude exposes Thinking instead.
SPEED_LEVELS = ["standard", "fast"]
SPEED_DEFAULT = "standard"
CODEX_SERVICE_TIER = {"standard": "default", "fast": "fast"}

CLAUDE_THINKING_DEFAULT = True

# ---- Visible-console mode (Roman: "не в тени") -------------------------------
# Every agent run should open a VISIBLE terminal, not a hidden subprocess pipe.
# The exact mechanism (CREATE_NEW_CONSOLE vs file-bridge vs ConPTY) is settled in
# Phase 1; this flag gates it so Phase 0 can boot without it.
VISIBLE_CONSOLE = True

# ---- CORS (local dev frontend) ----------------------------------------------
CORS_ORIGINS = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
]

# ---- Budget ------------------------------------------------------------------
# Hard per-run ceiling passed to `claude --max-budget-usd`. None = no cap.
DEFAULT_MAX_BUDGET_USD: float | None = None
