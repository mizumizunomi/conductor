"""Engine dispatch — the single place the UI's controls become CLI parameters.

The chat/orchestrator layer speaks in UI terms: engine, model, that engine's own
effort profile, and its separate mode (Claude Thinking or Codex Fast). This
module is the only place those controls become native CLI parameters.
"""
from __future__ import annotations

from typing import Optional

from . import claude_runner, codex_runner, config
from .procio import EventSink, LogSink, ProcessCancelled

# The two engines Conductor drives.
ENGINES = ("claude", "codex")


def resolve_load(engine: str, load: str) -> str:
    """Map one engine's validated UI profile to its native effort value."""
    load = config.validate_effort(engine, load)
    if engine == "codex":
        return config.CODEX_EFFORT_MAP[load]
    return config.CLAUDE_EFFORT_MAP[load]


def resolve_speed(engine: str, speed: str) -> Optional[str]:
    """Map a UI speed (standard/fast) to the engine's native value, if any.

    Codex has a native fast tier. Claude uses a separate Thinking control, so
    speed never reaches its runner.
    """
    speed = speed if speed in config.SPEED_LEVELS else config.SPEED_DEFAULT
    if engine == "codex":
        return config.CODEX_SERVICE_TIER[speed]
    return None  # Claude fast mode handled later (Opus-only)


# How many times to retry a run that failed in a way that looks transient
# (timeout, or a launch that produced nothing at all). A real model refusal —
# an error WITH output — is not retried: the same prompt would refuse again, so
# a retry just burns tokens. 2 attempts total (1 retry) is the sweet spot for a
# flaky CLI launch without turning a genuinely stuck run into a long stall.
MAX_ATTEMPTS = 2


def _is_transient(result: dict) -> bool:
    """A failure worth retrying: errored but produced NO output.

    An error with output is a real answer the model stands behind (e.g. a
    refusal) — retrying is pointless and costs tokens. An error with nothing at
    all is usually a launch/stream glitch, which a fresh attempt often clears.
    """
    if not result.get("is_error"):
        return False
    produced = (result.get("full_text") or result.get("result") or "").strip()
    return not produced


async def run(
    engine: str,
    prompt: str,
    *,
    on_log: Optional[LogSink] = None,
    on_event: Optional[EventSink] = None,
    model: Optional[str] = None,
    load: str = config.LOAD_DEFAULT,
    speed: str = config.SPEED_DEFAULT,
    thinking: bool = config.CLAUDE_THINKING_DEFAULT,
    timeout_sec: int = 1200,
    visible_console: bool = False,
    **extra,
) -> dict:
    """Dispatch a single agent run, retrying transient failures (empty/timeout).

    Both runners return a normalized shape: ``result``, ``full_text``, ``usage``
    (codex) / cost fields (claude), ``is_error``, ``returncode``, ``engine``.
    """
    if engine not in ENGINES:
        raise ValueError(f"unknown engine: {engine!r} (expected one of {ENGINES})")

    last: dict = {}
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            result = await _run_once(
                engine, prompt, on_log=on_log, on_event=on_event, model=model, load=load,
                speed=speed, thinking=thinking, timeout_sec=timeout_sec,
                visible_console=visible_console, **extra,
            )
        except ProcessCancelled as exc:
            return {
                "type": "result", "result": str(exc), "full_text": "",
                "is_error": True, "cancelled": True, "engine": engine,
                "returncode": None,
            }
        except RuntimeError as exc:
            # popen_stream raises this on timeout-kill. Treat as transient.
            last = {
                "type": "result", "result": str(exc), "full_text": "",
                "is_error": True, "engine": engine, "returncode": None,
            }
            if attempt < MAX_ATTEMPTS and on_log:
                on_log(f"⟳ таймаут, попытка {attempt + 1}/{MAX_ATTEMPTS}")
            if attempt < MAX_ATTEMPTS and on_event:
                on_event(
                    {
                        "kind": "status",
                        "title": "Retry after timeout",
                        "detail": f"attempt {attempt + 1}/{MAX_ATTEMPTS}",
                    }
                )
            if attempt < MAX_ATTEMPTS:
                continue
            return last

        if not _is_transient(result) or attempt == MAX_ATTEMPTS:
            return result
        last = result
        if on_log:
            on_log(f"⟳ пустой ответ, попытка {attempt + 1}/{MAX_ATTEMPTS}")
        if on_event:
            on_event(
                {
                    "kind": "status",
                    "title": "Retry after empty response",
                    "detail": f"attempt {attempt + 1}/{MAX_ATTEMPTS}",
                }
            )
    return last


async def _run_once(
    engine: str,
    prompt: str,
    *,
    on_log: Optional[LogSink] = None,
    on_event: Optional[EventSink] = None,
    model: Optional[str] = None,
    load: str = config.LOAD_DEFAULT,
    speed: str = config.SPEED_DEFAULT,
    thinking: bool = config.CLAUDE_THINKING_DEFAULT,
    timeout_sec: int = 1200,
    visible_console: bool = False,
    **extra,
) -> dict:
    """One dispatch to the named engine's runner (no retry — that's run's job)."""
    load = config.validate_effort(engine, load)
    effort = resolve_load(engine, load)

    if engine == "codex":
        return await codex_runner.run_codex(
            prompt,
            on_log=on_log,
            on_event=on_event,
            model=model or config.CODEX_DEFAULT_MODEL,
            effort=effort,
            service_tier=resolve_speed(engine, speed),
            timeout_sec=timeout_sec,
            visible_console=visible_console,
            **extra,
        )

    # Image attachments are a Codex-only path (its native -i). Claude's headless
    # -p has no equivalent local-image flag (it needs a pre-uploaded file_id), so
    # strip images here and tell the user rather than crash run_claude with an
    # unexpected kwarg.
    images = extra.pop("images", None)
    if images and on_log:
        on_log("⚠ вложения-картинки поддерживаются только Codex — проигнорированы для Claude")

    # `cwd` is shared by both engines (the UI's workspace tab). Codex takes it as
    # a named arg already; for Claude it flows through **extra the same way.
    # Claude Code's installed CLI tops out at native `max`. Conductor's Max and
    # Ultracode profiles stay meaningfully distinct by using Claude's documented
    # one-turn deep-reasoning keyword; Ultracode adds multi-pass verification in
    # jobs.py on top of this.
    claude_prompt = f"ultrathink\n\n{prompt}" if load in {"max", "ultracode"} else prompt
    return await claude_runner.run_claude(
        claude_prompt,
        on_log=on_log,
        on_event=on_event,
        model=model or config.CLAUDE_DEFAULT_MODEL,
        effort=effort,
        thinking=thinking,
        max_budget_usd=config.DEFAULT_MAX_BUDGET_USD,
        timeout_sec=timeout_sec,
        visible_console=visible_console,
        **extra,
    )
