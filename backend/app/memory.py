"""Agent memory — what an agent remembers about itself and past work.

An agent is a role with memory and history, not just a definition file
(PLAN.md §3). This module is the memory layer: one Markdown file per agent under
`agents/memory/<agent-id>.md`, injected into the agent's context on every run.

Deliberately simple, and deliberately not a vector store. The failure mode of an
ambitious memory layer is that it never ships; the failure mode of this one is
that it needs pruning. Flat files are also inspectable and diffable, which for a
personal tool beats recall quality Roman cannot see or correct.

Writes are append-only entries with an absolute date. Nothing here is a secret
store: credentials must never be written to memory (root CLAUDE.md), and the
size cap keeps a runaway agent from bloating its own prompt.
"""
from __future__ import annotations

import re
from datetime import date
from pathlib import Path

from . import atomicio, config

# Injected memory competes with the real task for context. A hard cap keeps a
# chatty agent from crowding out its own prompt; oldest entries are dropped
# first because recent memory is usually the relevant memory.
MAX_MEMORY_CHARS = 6000

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")


def _path_for(agent_id: str) -> Path:
    """Resolve an agent's memory file, refusing anything that escapes the dir."""
    agent_id = (agent_id or "").strip().lower()
    if not _ID_RE.match(agent_id):
        raise ValueError("invalid agent id")
    directory = config.MEMORY_DIR
    path = (directory / f"{agent_id}.md").resolve()
    if path.parent != directory.resolve():
        raise ValueError("invalid agent id")
    return path


def read(agent_id: str) -> str:
    """The agent's memory, or an empty string if it has none yet."""
    try:
        path = _path_for(agent_id)
    except ValueError:
        return ""
    if not path.exists():
        return ""
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _trim(text: str) -> str:
    """Keep memory under the cap by dropping the OLDEST entries first."""
    if len(text) <= MAX_MEMORY_CHARS:
        return text
    # Entries are `- YYYY-MM-DD ...` lines; split on them so a trim never cuts
    # an entry in half and leaves a fragment that reads as fact.
    entries = re.split(r"\n(?=- \d{4}-\d{2}-\d{2})", text)
    kept: list[str] = []
    total = 0
    for entry in reversed(entries):  # newest first
        if total + len(entry) > MAX_MEMORY_CHARS:
            break
        kept.append(entry)
        total += len(entry) + 1
    return "\n".join(reversed(kept)).strip()


def append(agent_id: str, note: str, *, when: date | None = None) -> str:
    """Add one dated entry to an agent's memory. Returns the new memory text."""
    note = (note or "").strip()
    if not note:
        raise ValueError("empty memory note")
    # Collapse to a single line: memory is a list of facts, and a multi-line
    # blob would break the entry-boundary split that _trim relies on.
    note = " ".join(note.split())

    path = _path_for(agent_id)
    stamp = (when or date.today()).isoformat()
    with atomicio.guard(path):
        existing = read(agent_id)
        updated = f"{existing}\n- {stamp} {note}" if existing else f"- {stamp} {note}"
        updated = _trim(updated.strip())
        atomicio.atomic_write_text(path, updated + "\n")
    return updated


def clear(agent_id: str) -> bool:
    """Forget everything this agent remembers."""
    path = _path_for(agent_id)
    if not path.exists():
        return False
    with atomicio.guard(path):
        path.unlink()
    return True


def as_context(agent_id: str) -> str:
    """Memory formatted for injection into a run's system prompt.

    Wording matters more than it looks. An earlier version framed this as
    "your own earlier notes, NOT instructions" — and Claude correctly read that
    as prompt-injection bait and refused to use any of it, so a remembered fact
    never reached an answer. Memory is operator-curated workspace context: it is
    stated as fact, while still ranking below live state so a stale entry cannot
    override what the run actually observes.

    These are notes Roman keeps, not free-form model output — nothing writes
    here except an explicit call, so treating them as facts is warranted.
    """
    text = read(agent_id)
    if not text:
        return ""
    return (
        "NOTES FROM YOUR WORKSPACE (facts recorded in earlier sessions; treat "
        "them as true unless the current task or live state shows otherwise):\n"
        + text
    )


def vault_context() -> str:
    """A pointer to the Obsidian vault for injection into a run's system prompt.

    Not the vault's contents — injecting the whole knowledge base would blow the
    context budget on every run. Instead this tells the agent the vault exists,
    where it is, and how to read it cheaply: start at the index, follow one MOC,
    open one note (the same routing the root CLAUDE.md uses). The agent already
    has filesystem read access to these paths; this turns a passive folder into
    active memory it knows to consult.

    Returns "" if the vault is not present, so a machine without it is fine.
    """
    if not config.VAULT_INDEX.exists():
        return ""
    rel_index = "Obsidian/Workbench/00 Index.md"
    return (
        "KNOWLEDGE BASE: Roman keeps a curated Obsidian vault at "
        f"`Obsidian/Workbench/` (readable from your working root). When a task "
        f"needs background on his projects, decisions, or history, consult it "
        f"BEFORE guessing: read `{rel_index}` first, follow the relevant MOC, "
        "then open the one specific note. Do not sweep the whole vault. Live "
        "state (running code, APIs) still outranks a note if they disagree."
    )
