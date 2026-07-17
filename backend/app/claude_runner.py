"""Headless Claude Code runner (`claude -p`).

Each call spawns a fresh secondary worker with its own context. It receives the
task prompt on stdin (not argv — the Windows npm shim mangles multi-line argv)
and streams stream-json events back. Effort ("load dial") and model are passed
per call; the caller maps the UI load level to a Claude --effort value via
config.CLAUDE_EFFORT_MAP.

Verified live: `claude -p` supports `--effort low|medium|high|max`,
`--max-budget-usd`, and `--output-format stream-json` (PLAN.md §6).
"""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import threading
from typing import Optional

from . import config
from .procio import EventSink, LogSink, popen_stream


async def run_claude(
    prompt: str,
    *,
    on_log: Optional[LogSink] = None,
    on_event: Optional[EventSink] = None,
    model: str = config.CLAUDE_DEFAULT_MODEL,   # "sonnet" | "opus" (or a full id)
    effort: Optional[str] = None,                # "low" | "medium" | "high" | "max"
    thinking: bool = config.CLAUDE_THINKING_DEFAULT,
    permission_mode: str = "acceptEdits",
    skip_permissions: bool = False,
    allowed_tools: Optional[list[str]] = None,
    disallowed_tools: Optional[list[str]] = None,
    add_dirs: Optional[list[str]] = None,
    append_system_prompt: Optional[str] = None,
    max_budget_usd: Optional[float] = None,
    cwd: Optional[str] = None,
    timeout_sec: int = 1200,
    visible_console: bool = False,
    cancel_event: Optional[threading.Event] = None,
) -> dict:
    """Run `claude -p` and return the parsed final ``result`` event as a dict.

    ``cwd`` is the working directory the agent runs in — the "workspace tab"
    picked in the UI (Phase 10). It defaults to the Workbench root; whatever it
    is, it is also granted tool access via --add-dir so Claude can read/write
    inside it, matching how VS Code scopes an agent to the open folder.
    """
    resolved_model = config.CLAUDE_MODELS.get(model, model)
    work_dir = cwd or str(config.WORKBENCH)

    args: list[str] = [
        config.CLAUDE_BIN,
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--model",
        resolved_model,
    ]
    if effort:
        args += ["--effort", effort]
    # Thinking is independent from effort. A one-run settings layer makes the
    # toggle override Roman's persisted Claude preference, while the documented
    # environment switch force-disables generation when Off is selected.
    # Use a temporary file instead of inline JSON. Visible-console runs pass
    # through cmd.exe, whose quote stripping can corrupt JSON object keys.
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".json", prefix="conductor-claude-", delete=False, encoding="utf-8"
    ) as settings_file:
        json.dump({"alwaysThinkingEnabled": thinking}, settings_file)
        settings_path = settings_file.name
    args += ["--settings", settings_path]
    if skip_permissions:
        args.append("--dangerously-skip-permissions")
    else:
        args += ["--permission-mode", permission_mode]
    # Grant tool access to the working dir (and any extra dirs). Using work_dir
    # here keeps "where the agent runs" and "what it may touch" in sync.
    for d in add_dirs or [work_dir]:
        args += ["--add-dir", d]
    if allowed_tools:
        args += ["--allowedTools", " ".join(allowed_tools)]
    if disallowed_tools:
        args += ["--disallowedTools", " ".join(disallowed_tools)]
    if append_system_prompt:
        # claude.CMD is an npm batch-file shim, so Windows must launch it via
        # `cmd.exe /c` regardless of shell=False — and cmd's argv parser has no
        # way to carry a literal newline inside one %*-forwarded argument. A
        # multi-line value silently truncates at the first \n (verified live:
        # the reply came back cut off mid-stream). Collapse to one line; the
        # content survives, only the formatting is lost, which the model does
        # not need to use the facts.
        args += ["--append-system-prompt", " ".join(append_system_prompt.split())]
    if max_budget_usd is not None:
        args += ["--max-budget-usd", str(max_budget_usd)]

    final_result: dict = {}
    assistant_text: list[str] = []

    def on_line(line: str) -> None:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            if on_log:
                on_log(line)
            return
        _handle_event(event, assistant_text, on_log, on_event)
        if event.get("type") == "result":
            final_result.update(event)

    try:
        rc, _ = await asyncio.to_thread(
            popen_stream,
            args,
            work_dir,
            on_line,
            timeout_sec,
            prompt,
            visible_console,
            cancel_event,
            {"CLAUDE_CODE_DISABLE_THINKING": "0" if thinking else "1"},
        )
    finally:
        try:
            os.unlink(settings_path)
        except OSError:
            pass

    if not final_result:
        # No `result` event arrived, so fall back to the exit code. `rc` is None
        # when it could not be reaped (the npm shim exits differently than the
        # node child it spawns) — treat only a non-zero code as failure, since a
        # missing code says nothing about success.
        failed_rc = rc is not None and rc != 0
        final_result = {
            "type": "result",
            "subtype": "no_result_event",
            "result": "\n".join(assistant_text).strip(),
            # Text but no result event = the run produced output; trust the text.
            "is_error": failed_rc or not assistant_text,
            "returncode": rc,
        }
    # Expose the full concatenated assistant text too — `result` is only the
    # final reply, and multi-turn runs carry findings in earlier text blocks.
    final_result["full_text"] = "\n".join(assistant_text).strip()
    final_result["engine"] = "claude"
    final_result["thinking"] = thinking
    final_result["native_effort"] = effort
    return final_result


def _detail(value, limit: int = 12_000) -> str:
    if isinstance(value, str):
        text = value
    else:
        text = json.dumps(value, ensure_ascii=False, indent=2, default=str)
    return text[:limit]


def _handle_event(
    event: dict,
    assistant_text: list[str],
    on_log: Optional[LogSink],
    on_event: Optional[EventSink] = None,
) -> None:
    etype = event.get("type")
    if etype == "system" and on_event:
        on_event(
            {
                "kind": "status",
                "title": "Claude session started",
                "detail": str(event.get("subtype") or event.get("model") or "ready"),
                "meta": {"session_id": event.get("session_id")},
            }
        )
    elif etype == "assistant":
        for block in event.get("message", {}).get("content", []):
            if block.get("type") == "text" and block.get("text"):
                assistant_text.append(block["text"])
                if on_log:
                    on_log(block["text"])
                if on_event:
                    on_event({"kind": "message", "title": "Claude response", "detail": block["text"]})
            elif block.get("type") == "tool_use":
                if on_log:
                    on_log(f"→ tool: {block.get('name')}")
                if on_event:
                    on_event(
                        {
                            "kind": "tool",
                            "title": str(block.get("name") or "Tool call"),
                            "detail": _detail(block.get("input") or {}),
                            "meta": {"tool_id": block.get("id")},
                        }
                    )
    elif etype == "user":
        for block in event.get("message", {}).get("content", []):
            if block.get("type") != "tool_result" or not on_event:
                continue
            on_event(
                {
                    "kind": "tool_result",
                    "title": "Tool result",
                    "detail": _detail(block.get("content") or ""),
                    "meta": {
                        "tool_id": block.get("tool_use_id"),
                        "is_error": bool(block.get("is_error")),
                    },
                }
            )
    elif etype == "result":
        if on_log:
            on_log(f"✓ done ({event.get('subtype', 'ok')})")
        if on_event:
            on_event(
                {
                    "kind": "error" if event.get("is_error") else "status",
                    "title": "Claude failed" if event.get("is_error") else "Claude completed",
                    "detail": str(event.get("subtype") or "done"),
                    "meta": {
                        "duration_ms": event.get("duration_ms"),
                        "total_cost_usd": event.get("total_cost_usd"),
                    },
                }
            )
