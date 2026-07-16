"""Headless Codex runner (`codex exec --json`).

Twin of claude_runner: prompt on stdin, JSONL events on stdout. Codex's event
shape differs from Claude's (verified live, PLAN.md §6):

    {"type":"thread.started","thread_id":"..."}
    {"type":"turn.started"}
    {"type":"item.completed","item":{"type":"agent_message","text":"..."}}
    {"type":"turn.completed","usage":{"input_tokens":N,"output_tokens":N,...}}

Effort ("load dial") maps to ``-c model_reasoning_effort=<low|medium|high|xhigh>``
and speed to ``-c service_tier=<default|fast>``. Sandbox defaults to read-only;
callers that need file writes pass ``sandbox="workspace-write"``.
"""
from __future__ import annotations

import asyncio
import json
import threading
from typing import Optional

from . import config
from .procio import LogSink, popen_stream


async def run_codex(
    prompt: str,
    *,
    on_log: Optional[LogSink] = None,
    model: str = config.CODEX_DEFAULT_MODEL,
    effort: Optional[str] = None,        # low | medium | high | xhigh
    service_tier: Optional[str] = None,  # default | fast
    cwd: Optional[str] = None,
    add_dirs: Optional[list[str]] = None,
    images: Optional[list[str]] = None,  # local image file paths (Codex -i)
    sandbox: str = "read-only",          # read-only | workspace-write | danger-full-access
    timeout_sec: int = 1200,
    visible_console: bool = False,
    cancel_event: Optional[threading.Event] = None,
) -> dict:
    """Run `codex exec --json` and return a normalized result dict.

    The result dict mirrors claude_runner's shape: ``result`` (final agent
    message), ``full_text`` (all agent messages concatenated), ``usage``,
    ``is_error``, ``returncode``, ``engine``.
    """
    work_dir = cwd or str(config.WORKBENCH)

    args: list[str] = [
        config.CODEX_BIN,
        "exec",
        "--json",
        "--color",
        "never",
        "--skip-git-repo-check",
        "-m",
        model,
        "-s",
        sandbox,
        "-C",
        work_dir,
    ]
    if effort:
        args += ["-c", f"model_reasoning_effort={effort}"]
    if service_tier:
        args += ["-c", f"service_tier={service_tier}"]
    for d in add_dirs or []:
        args += ["--add-dir", d]
    # Attached images (Phase 11). Codex takes them natively via -i; each is a
    # local path the backend already saved from the upload.
    for img in images or []:
        args += ["-i", img]

    agent_messages: list[str] = []
    usage: dict = {}
    saw_error = False

    def on_line(line: str) -> None:
        nonlocal saw_error
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            # Non-JSON line (a stray log/banner) — surface it but don't fail parse.
            if on_log:
                on_log(line)
            return
        etype = event.get("type")
        if etype == "item.completed":
            item = event.get("item", {})
            if item.get("type") == "agent_message" and item.get("text"):
                agent_messages.append(item["text"])
                if on_log:
                    on_log(item["text"])
            elif item.get("type") in ("command_execution", "tool_call"):
                if on_log:
                    on_log(f"→ {item.get('type')}: {item.get('command', item.get('name', ''))}")
        elif etype == "turn.completed":
            usage.update(event.get("usage", {}))
            if on_log:
                on_log("✓ done")
        elif etype == "error" or event.get("error"):
            saw_error = True
            if on_log:
                on_log(f"[error] {event.get('message', event.get('error'))}")

    rc, _ = await asyncio.to_thread(
        popen_stream,
        args,
        work_dir,
        on_line,
        timeout_sec,
        prompt,
        visible_console,
        cancel_event,
    )

    full_text = "\n".join(agent_messages).strip()
    # `rc` is None when the exit code could not be reaped (a shim/wrapper exits
    # differently than the real child — observed with the npm-shimmed CLI). That
    # is not a failure signal, so only a non-zero code counts as one; otherwise a
    # clean run gets mislabelled an error.
    failed_rc = rc is not None and rc != 0
    return {
        "type": "result",
        "result": agent_messages[-1] if agent_messages else "",
        "full_text": full_text,
        "usage": usage,
        "is_error": saw_error or failed_rc,
        "returncode": rc,
        "engine": "codex",
    }
