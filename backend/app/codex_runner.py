"""Headless Codex runner (`codex exec --json`).

Twin of claude_runner: prompt on stdin, JSONL events on stdout. Codex's event
shape differs from Claude's (verified live, PLAN.md §6):

    {"type":"thread.started","thread_id":"..."}
    {"type":"turn.started"}
    {"type":"item.completed","item":{"type":"agent_message","text":"..."}}
    {"type":"turn.completed","usage":{"input_tokens":N,"output_tokens":N,...}}

Effort maps to ``-c model_reasoning_effort=<low|medium|high|xhigh|ultra>``
and speed to ``-c service_tier=<default|fast>``. Sandbox defaults to read-only;
callers that need file writes pass ``sandbox="workspace-write"``.
"""
from __future__ import annotations

import asyncio
import json
import threading
from typing import Optional

from . import config
from .procio import EventSink, LogSink, popen_stream


async def run_codex(
    prompt: str,
    *,
    on_log: Optional[LogSink] = None,
    on_event: Optional[EventSink] = None,
    model: str = config.CODEX_DEFAULT_MODEL,
    effort: Optional[str] = None,        # low | medium | high | xhigh | ultra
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
        if on_event:
            for activity in _activity_from_event(event):
                on_event(activity)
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
        "native_effort": effort,
        "service_tier": service_tier,
    }


def _detail(value, limit: int = 12_000) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        text = value
    else:
        text = json.dumps(value, ensure_ascii=False, indent=2, default=str)
    return text[:limit]


def _activity_from_event(event: dict) -> list[dict]:
    """Normalize Codex JSONL into stable UI events without leaking raw protocol shape."""
    etype = str(event.get("type") or "")
    if etype == "thread.started":
        return [
            {
                "kind": "status",
                "title": "Codex thread started",
                "detail": str(event.get("thread_id") or "ready"),
                "meta": {"thread_id": event.get("thread_id")},
            }
        ]
    if etype == "turn.started":
        return [{"kind": "status", "title": "Codex turn started", "detail": "working"}]
    if etype == "turn.completed":
        return [
            {
                "kind": "status",
                "title": "Codex completed",
                "detail": "done",
                "meta": {"usage": event.get("usage") or {}},
            }
        ]
    if etype == "error" or event.get("error"):
        return [
            {
                "kind": "error",
                "title": "Codex error",
                "detail": _detail(event.get("message") or event.get("error")),
            }
        ]
    if etype not in {"item.started", "item.completed", "item.updated"}:
        return []

    item = event.get("item") or {}
    item_type = str(item.get("type") or "activity")
    state = etype.split(".", 1)[1]
    meta = {
        "item_id": item.get("id"),
        "state": state,
        "status": item.get("status"),
        "exit_code": item.get("exit_code"),
    }
    if item_type == "agent_message":
        if state != "completed" or not item.get("text"):
            return []
        return [{"kind": "message", "title": "Codex response", "detail": item["text"], "meta": meta}]
    if item_type == "command_execution":
        command = _detail(item.get("command") or item.get("cmd") or "Command")
        output = _detail(
            item.get("aggregated_output")
            or item.get("output")
            or item.get("stdout")
            or item.get("stderr")
        )
        return [
            {
                "kind": "command",
                "title": command or "Command",
                "detail": output,
                "meta": meta,
            }
        ]
    if item_type in {"tool_call", "mcp_tool_call", "web_search"}:
        name = item.get("name") or item.get("tool") or item_type.replace("_", " ")
        detail = item.get("arguments") or item.get("input") or item.get("result") or item.get("error")
        return [{"kind": "tool", "title": str(name), "detail": _detail(detail), "meta": meta}]
    if item_type == "file_change":
        changes = item.get("changes") or item.get("files") or item
        return [{"kind": "file", "title": "File changes", "detail": _detail(changes), "meta": meta}]
    if item_type == "reasoning":
        summary = item.get("summary") or item.get("text") or "Reasoning step"
        return [{"kind": "reasoning", "title": "Reasoning summary", "detail": _detail(summary), "meta": meta}]
    return [
        {
            "kind": "status",
            "title": item_type.replace("_", " "),
            "detail": _detail(item.get("text") or item.get("message") or ""),
            "meta": meta,
        }
    ]
