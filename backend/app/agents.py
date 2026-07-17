"""Agent registry — reads and writes agent definitions.

An agent definition is a Markdown file with YAML frontmatter, the format Claude
Code already uses under .claude/agents/*.md (name, description, tools, model,
permissionMode, effort, …). Conductor reads these into a list for the UI and
writes new ones from the create-agent form.

Read/write asymmetry is deliberate: Conductor reads every source it knows about
(the Workbench's .claude/agents and .codex/agents, plus its own dir) but writes
ONLY to its own `agents/` dir. The Workbench directories hold Roman's real
working agents — a form submit must never clobber them.

Memory + run history are a separate layer added in Phase 3 (PLAN.md §3).

We parse the frontmatter with a tiny hand-rolled reader rather than pulling in
PyYAML — the fields are flat scalars and simple lists, and keeping the dependency
surface small matters for a local tool.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from . import atomicio, config

# Fields we surface to the UI. Everything else in the frontmatter is kept under
# `extra` so nothing is silently dropped.
_KNOWN = {
    "name", "description", "model", "permissionmode", "effort", "maxturns",
    "engine", "sandbox", "tools", "disallowedtools", "thinking",
}

# An agent id becomes a filename, so it must not be able to escape the agents
# dir or collide with shell/OS oddities. Lowercase kebab only.
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")

# Windows treats these as device names in ANY directory and with any extension:
# opening `con.md` talks to the console, not a file. They pass the regex above,
# so they are excluded explicitly.
_RESERVED_IDS = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


class AgentError(ValueError):
    """Invalid agent definition — surfaced to the API as a 400."""


def _parse_frontmatter(text: str) -> dict[str, Any]:
    """Extract the leading `--- ... ---` YAML-ish frontmatter block.

    Supports flat `key: value` pairs and simple inline lists (`tools: [a, b]`).
    Block-style lists are read as a raw string — good enough to display; the
    create-agent form round-trips through structured fields anyway.
    """
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end == -1:
        return {}
    block = text[3:end].strip("\n")
    out: dict[str, Any] = {}
    for line in block.splitlines():
        line = line.rstrip()
        if not line or line.lstrip().startswith("#") or ":" not in line:
            continue
        # Only treat top-level `key: value` lines as fields (ignore indented
        # continuation lines from block lists).
        if line[0].isspace():
            continue
        key, _, value = line.partition(":")
        key = key.strip()
        value = value.strip()
        if value.startswith("[") and value.endswith("]"):
            items = [v.strip().strip("'\"") for v in value[1:-1].split(",") if v.strip()]
            out[key] = items
        else:
            out[key] = value.strip("'\"")
    return out


def _body_of(text: str) -> str:
    """Everything after the frontmatter block — the agent's system prompt."""
    if not text.startswith("---"):
        return text.strip()
    end = text.find("\n---", 3)
    if end == -1:
        return text.strip()
    return text[end + 4 :].lstrip("\n").strip()


def _as_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if not value:
        return []
    return [item.strip() for item in str(value).split(",") if item.strip()]


def _as_optional_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if value is None or str(value).strip() == "":
        return None
    normalized = str(value).strip().lower()
    if normalized in {"true", "1", "yes", "on"}:
        return True
    if normalized in {"false", "0", "no", "off"}:
        return False
    return None


def _read_dir(directory: Path, engine: str, *, editable: bool) -> list[dict]:
    if not directory.exists():
        return []
    agents: list[dict] = []
    for md in sorted(directory.glob("*.md")):
        try:
            text = md.read_text(encoding="utf-8")
        except OSError:
            continue
        fm = _parse_frontmatter(text)
        # A .md without frontmatter is documentation sitting in the folder (a
        # README, a note), not an agent definition. Skip it rather than surface
        # a phantom agent named after the file.
        if not fm.get("name"):
            continue
        known = {k: v for k, v in fm.items() if k.lower() in _KNOWN}
        extra = {k: v for k, v in fm.items() if k.lower() not in _KNOWN}
        agents.append(
            {
                "id": md.stem,
                # A Conductor-authored agent declares its own engine in
                # frontmatter; agents read from a Workbench dir are typed by
                # which dir they came from.
                "engine": known.get("engine", engine),
                "file": str(md),
                "editable": editable,
                "name": known.get("name", md.stem),
                "description": known.get("description", ""),
                "model": known.get("model", ""),
                "effort": known.get("effort", ""),
                "thinking": _as_optional_bool(known.get("thinking")),
                "permission_mode": known.get("permissionMode", known.get("permissionmode", "")),
                "tools": _as_list(known.get("tools")),
                "disallowed_tools": _as_list(
                    known.get("disallowedTools", known.get("disallowedtools"))
                ),
                # Codex-only: file-write policy this agent runs under. Empty means
                # "use the caller's default" (read-only). A codex EXECUTOR sets
                # this to workspace-write so the orchestrator can delegate real
                # code changes to it (Phase 16).
                "sandbox": known.get("sandbox", ""),
                "prompt": _body_of(text),
                "extra": extra,
            }
        )
    return agents


def list_agents() -> list[dict]:
    """All agent definitions Conductor can see, across every source.

    Conductor's own agents come first — they are the ones Roman creates and
    edits here. The Workbench agents follow as read-only entries.
    """
    return (
        _read_dir(config.OWN_AGENTS_DIR, "claude", editable=True)
        + _read_dir(config.CLAUDE_AGENTS_DIR, "claude", editable=False)
        + _read_dir(config.CODEX_AGENTS_DIR, "codex", editable=False)
    )


def get_agent(agent_id: str) -> dict | None:
    for agent in list_agents():
        if agent["id"] == agent_id:
            return agent
    return None


def _validate(agent_id: str, engine: str, model: str, effort: str) -> None:
    if not _ID_RE.match(agent_id):
        raise AgentError(
            "id must be lowercase kebab-case, 1-63 chars, starting with a letter or digit"
        )
    if agent_id in _RESERVED_IDS:
        raise AgentError(f"'{agent_id}' is a reserved Windows device name")
    if engine not in ("claude", "codex"):
        raise AgentError(f"unknown engine: {engine}")
    if effort and effort not in config.effort_levels(engine):
        raise AgentError(f"unknown {engine} effort level: {effort}")
    if engine == "claude" and model and model not in config.CLAUDE_MODELS:
        raise AgentError(f"unknown claude model: {model}")


def save_agent(
    *,
    agent_id: str,
    name: str,
    prompt: str,
    description: str = "",
    engine: str = "claude",
    model: str = "",
    effort: str = "",
    thinking: bool | None = None,
    permission_mode: str = "",
    sandbox: str = "",
    tools: list[str] | None = None,
    disallowed_tools: list[str] | None = None,
) -> dict:
    """Create or overwrite an agent in Conductor's OWN agents dir.

    Writing is restricted to `config.OWN_AGENTS_DIR`: the id is validated against
    a strict pattern and the resolved path is re-checked against the directory,
    so a crafted id (`../../CLAUDE`) cannot escape it.
    """
    agent_id = (agent_id or "").strip().lower()
    _validate(agent_id, engine, model, effort)
    if not (name or "").strip():
        raise AgentError("name is required")
    if not (prompt or "").strip():
        raise AgentError("system prompt is required")
    # sandbox only applies to codex; validate it so a bad value never reaches the
    # CLI, and refuse it for claude (which has no sandbox concept here).
    if sandbox:
        if sandbox not in config.CODEX_SANDBOX_MODES:
            raise AgentError(f"unknown sandbox mode: {sandbox}")
        if engine != "codex":
            raise AgentError("sandbox applies only to codex agents")
    if permission_mode and permission_mode not in config.CLAUDE_PERMISSION_MODES:
        raise AgentError(f"unknown Claude permission mode: {permission_mode}")

    directory = config.OWN_AGENTS_DIR
    path = (directory / f"{agent_id}.md").resolve()
    # Defense in depth: the regex already blocks separators, but re-check the
    # resolved path rather than trusting one layer.
    if path.parent != directory.resolve():
        raise AgentError("invalid agent id")

    fm_lines = [
        "---",
        f"name: {name.strip()}",
        f"description: {description.strip()}",
        f"engine: {engine}",
    ]
    if model:
        fm_lines.append(f"model: {model}")
    if effort:
        fm_lines.append(f"effort: {effort}")
    if engine == "claude" and thinking is not None:
        fm_lines.append(f"thinking: {'true' if thinking else 'false'}")
    if permission_mode:
        fm_lines.append(f"permissionMode: {permission_mode}")
    if tools:
        fm_lines.append(f"tools: [{', '.join(tools)}]")
    if disallowed_tools:
        fm_lines.append(f"disallowedTools: {', '.join(disallowed_tools)}")
    if sandbox:
        fm_lines.append(f"sandbox: {sandbox}")
    fm_lines.append("---")

    text = "\n".join(fm_lines) + "\n\n" + prompt.strip() + "\n"

    with atomicio.guard(path):
        atomicio.atomic_write_text(path, text)

    saved = get_agent(agent_id)
    if saved is None:  # pragma: no cover - only if the write vanished
        raise AgentError("agent was written but could not be read back")
    return saved


def delete_agent(agent_id: str) -> bool:
    """Delete one of Conductor's own agents. Workbench agents are never touched."""
    agent_id = (agent_id or "").strip().lower()
    if not _ID_RE.match(agent_id) or agent_id in _RESERVED_IDS:
        raise AgentError("invalid agent id")

    directory = config.OWN_AGENTS_DIR
    path = (directory / f"{agent_id}.md").resolve()
    if path.parent != directory.resolve():
        raise AgentError("invalid agent id")
    if not path.exists():
        return False

    with atomicio.guard(path):
        path.unlink()
    return True
