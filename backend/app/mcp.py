"""MCP server discovery (Phase 12).

Conductor does not manage MCP servers — the engines do. Because it launches the
real `claude` / `codex` CLIs in Roman's environment (and does NOT pass
--strict-mcp-config), a headless run already inherits every MCP server he has
configured (verified live: Gmail, Drive, Calendar, Crypto.com, higgsfield all
show up in a Claude run). So "add MCP support" is really "make the inherited
support visible": list what an agent can already reach, so the UI can show it.

This module shells out to `claude mcp list` / `codex mcp list` and parses the
names + connection status. Read-only; it configures nothing.
"""
from __future__ import annotations

import re
import subprocess

from . import config

_ENV = None  # inherit the real environment so the CLIs see the user's config


def _run(args: list[str], timeout: int = 20) -> str:
    try:
        proc = subprocess.run(
            args, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout,
        )
        return proc.stdout or ""
    except Exception:  # noqa: BLE001 - discovery must never break the API
        return ""


# `claude mcp list` prints lines like:
#   claude.ai Gmail: https://…/mcp - ✓ Connected
#   claude.ai Notion: https://…/mcp - ! Needs authentication
_CLAUDE_LINE = re.compile(r"^(?P<name>.+?):\s+(?P<url>\S+)\s+-\s+(?P<status>.+)$")


def claude_servers() -> list[dict]:
    out = _run([config.CLAUDE_BIN, "mcp", "list"])
    servers = []
    for line in out.splitlines():
        line = line.strip()
        m = _CLAUDE_LINE.match(line)
        if not m:
            continue
        status = m.group("status").strip()
        servers.append({
            "engine": "claude",
            "name": m.group("name").strip(),
            "connected": "✓" in status or "Connected" in status,
            "status": status,
        })
    return servers


def codex_servers() -> list[dict]:
    # `codex mcp list` prints a table; the first column is the server name and
    # a "Status" column says enabled/disabled. Parse leniently — the exact
    # column layout is not a stable contract.
    out = _run([config.CODEX_BIN, "mcp", "list"])
    servers = []
    for line in out.splitlines():
        line = line.rstrip()
        if not line or line.lower().startswith("name"):
            continue  # header row
        name = line.split()[0] if line.split() else ""
        if not name:
            continue
        servers.append({
            "engine": "codex",
            "name": name,
            "connected": "enabled" in line.lower(),
            "status": "enabled" if "enabled" in line.lower() else "unknown",
        })
    return servers


def all_servers() -> list[dict]:
    """Every MCP server both engines can currently reach."""
    return claude_servers() + codex_servers()
