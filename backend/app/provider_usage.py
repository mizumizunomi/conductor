"""Truthful provider limit snapshots for the Conductor workspace.

The providers expose account limits through different local surfaces:

* Codex has a supported app-server request that returns rate-limit windows.
* Claude Code's ``/usage`` screen reads its OAuth usage endpoint. Conductor uses
  the same local OAuth credential in memory, sends it only to Anthropic, and
  never returns or logs the token.

Both adapters are best-effort. A broken or changed provider integration becomes
an explicit ``unavailable`` card; it never becomes a guessed percentage.
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from . import config


CLAUDE_USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
CLAUDE_OAUTH_BETA = "oauth-2025-04-20"
CACHE_TTL_SECONDS = 45
PROVIDER_TIMEOUT_SECONDS = 10

_cache_lock = threading.Lock()
_cache: dict[str, Any] = {"at": 0.0, "snapshot": None}


def _clamp_percent(value: Any) -> float:
    try:
        return round(max(0.0, min(100.0, float(value))), 1)
    except (TypeError, ValueError):
        return 0.0


def _iso_from_unix(value: Any) -> str | None:
    try:
        return datetime.fromtimestamp(float(value), timezone.utc).isoformat()
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _window(
    window_id: str,
    label: str,
    used_percent: Any,
    resets_at: Any,
    *,
    duration_minutes: Any = None,
    scope: str | None = None,
    active: bool = True,
) -> dict[str, Any]:
    used = _clamp_percent(used_percent)
    return {
        "id": window_id,
        "label": label,
        "used_percent": used,
        "remaining_percent": round(100.0 - used, 1),
        "resets_at": resets_at,
        "duration_minutes": duration_minutes,
        "scope": scope,
        "active": bool(active),
    }


def _provider_remaining(windows: list[dict[str, Any]]) -> float | None:
    visible = [item["remaining_percent"] for item in windows if item.get("active")]
    if not visible:
        visible = [item["remaining_percent"] for item in windows]
    return min(visible) if visible else None


def normalize_claude_usage(payload: dict[str, Any], account: dict[str, Any]) -> dict[str, Any]:
    """Turn Claude's provider payload into the UI's stable window schema."""
    specs = [
        ("five_hour", "Session", 5 * 60),
        ("seven_day", "Weekly", 7 * 24 * 60),
        ("seven_day_opus", "Opus weekly", 7 * 24 * 60),
        ("seven_day_sonnet", "Sonnet weekly", 7 * 24 * 60),
    ]
    windows: list[dict[str, Any]] = []
    for key, label, duration in specs:
        raw = payload.get(key)
        if not isinstance(raw, dict):
            continue
        utilization = raw.get("utilization")
        reset = raw.get("resets_at")
        active = utilization not in (None, 0, 0.0) or bool(reset)
        windows.append(
            _window(
                key,
                label,
                utilization,
                reset,
                duration_minutes=duration,
                active=active,
            )
        )

    extra = payload.get("extra_usage") if isinstance(payload.get("extra_usage"), dict) else {}
    return {
        "id": "claude",
        "label": "Claude",
        "status": "available",
        "plan": account.get("subscriptionType") or "Claude account",
        "source": "Claude Code OAuth usage",
        "remaining_percent": _provider_remaining(windows),
        "windows": windows,
        "extra_usage": {
            "enabled": bool(extra.get("is_enabled")),
            "used_credits": extra.get("used_credits"),
            "monthly_limit": extra.get("monthly_limit"),
            "currency": extra.get("currency"),
        },
        "error": None,
    }


def _claude_credentials_path() -> Path:
    root = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude"))
    return root / ".credentials.json"


def fetch_claude_usage() -> dict[str, Any]:
    path = _claude_credentials_path()
    try:
        credentials = json.loads(path.read_text(encoding="utf-8"))
        account = credentials.get("claudeAiOauth") or {}
        token = account.get("accessToken")
        if not token:
            raise RuntimeError("Claude OAuth login not found; run `claude login`")

        request = Request(
            CLAUDE_USAGE_URL,
            headers={
                "Authorization": f"Bearer {token}",
                "anthropic-beta": CLAUDE_OAUTH_BETA,
                "User-Agent": "claude-code/conductor",
                "Content-Type": "application/json",
            },
            method="GET",
        )
        with urlopen(request, timeout=PROVIDER_TIMEOUT_SECONDS) as response:  # noqa: S310 - fixed HTTPS provider URL
            payload = json.loads(response.read().decode("utf-8"))
        return normalize_claude_usage(payload, account)
    except (OSError, ValueError, KeyError, HTTPError, URLError, RuntimeError) as exc:
        return {
            "id": "claude",
            "label": "Claude",
            "status": "unavailable",
            "plan": None,
            "source": "Claude Code /usage",
            "remaining_percent": None,
            "windows": [],
            "extra_usage": None,
            "error": _safe_error(exc),
        }


def _read_response(
    messages: "queue.Queue[dict[str, Any]]", request_id: int, timeout: float
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"Codex app-server request {request_id} timed out")
        message = messages.get(timeout=remaining)
        if message.get("id") != request_id:
            continue
        if message.get("error"):
            error = message["error"]
            detail = error.get("message") if isinstance(error, dict) else str(error)
            raise RuntimeError(detail or "Codex app-server request failed")
        return message.get("result") or {}


def _codex_app_server_snapshot() -> tuple[dict[str, Any], dict[str, Any]]:
    proc = subprocess.Popen(
        [config.CODEX_BIN, "app-server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(config.PROJECT_ROOT),
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )
    messages: "queue.Queue[dict[str, Any]]" = queue.Queue()

    def read_stdout() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            try:
                messages.put(json.loads(line))
            except (TypeError, ValueError):
                continue

    reader = threading.Thread(target=read_stdout, daemon=True)
    reader.start()

    def send(message: dict[str, Any]) -> None:
        assert proc.stdin is not None
        proc.stdin.write(json.dumps(message, separators=(",", ":")) + "\n")
        proc.stdin.flush()

    try:
        send({
            "id": 1,
            "method": "initialize",
            "params": {
                "clientInfo": {"name": "conductor", "title": "Conductor", "version": "0.1.0"}
            },
        })
        _read_response(messages, 1, PROVIDER_TIMEOUT_SECONDS)
        send({"method": "initialized"})
        send({"id": 2, "method": "account/rateLimits/read", "params": None})
        limits = _read_response(messages, 2, PROVIDER_TIMEOUT_SECONDS)
        send({"id": 3, "method": "account/usage/read", "params": None})
        try:
            usage = _read_response(messages, 3, PROVIDER_TIMEOUT_SECONDS)
        except (RuntimeError, TimeoutError, queue.Empty):
            usage = {}
        return limits, usage
    finally:
        try:
            if proc.stdin:
                proc.stdin.close()
            proc.terminate()
            proc.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            proc.kill()


def normalize_codex_usage(
    limits_payload: dict[str, Any], usage_payload: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Normalize every Codex limit bucket without losing model-scoped limits."""
    legacy = limits_payload.get("rateLimits") or {}
    buckets = limits_payload.get("rateLimitsByLimitId") or {}
    if not buckets and legacy:
        buckets = {legacy.get("limitId") or "codex": legacy}

    windows: list[dict[str, Any]] = []
    for bucket_id, bucket in buckets.items():
        if not isinstance(bucket, dict):
            continue
        bucket_label = bucket.get("limitName") or ("Codex" if bucket_id == "codex" else bucket_id)
        for key, suffix in (("primary", "Primary"), ("secondary", "Secondary")):
            raw = bucket.get(key)
            if not isinstance(raw, dict):
                continue
            duration = raw.get("windowDurationMins")
            if duration == 10080:
                label = f"{bucket_label} weekly"
            elif duration:
                hours = round(float(duration) / 60, 1)
                label = f"{bucket_label} {hours:g}h"
            else:
                label = f"{bucket_label} {suffix.lower()}"
            windows.append(
                _window(
                    f"{bucket_id}:{key}",
                    label,
                    raw.get("usedPercent"),
                    _iso_from_unix(raw.get("resetsAt")),
                    duration_minutes=duration,
                    scope=bucket.get("limitName"),
                    active=True,
                )
            )

    summary = (usage_payload or {}).get("summary") or {}
    daily = (usage_payload or {}).get("dailyUsageBuckets") or []
    reset_credits = limits_payload.get("rateLimitResetCredits") or {}
    return {
        "id": "codex",
        "label": "Codex",
        "status": "available",
        "plan": legacy.get("planType") or "ChatGPT account",
        "source": "Codex app-server",
        "remaining_percent": _provider_remaining(windows),
        "windows": windows,
        "account_usage": {
            "lifetime_tokens": summary.get("lifetimeTokens"),
            "current_streak_days": summary.get("currentStreakDays"),
            "daily": daily[-14:] if isinstance(daily, list) else [],
        },
        "reset_credits": reset_credits.get("availableCount"),
        "error": None,
    }


def fetch_codex_usage() -> dict[str, Any]:
    try:
        limits, usage = _codex_app_server_snapshot()
        return normalize_codex_usage(limits, usage)
    except (OSError, ValueError, RuntimeError, TimeoutError, queue.Empty) as exc:
        return {
            "id": "codex",
            "label": "Codex",
            "status": "unavailable",
            "plan": None,
            "source": "Codex /usage",
            "remaining_percent": None,
            "windows": [],
            "account_usage": None,
            "reset_credits": None,
            "error": _safe_error(exc),
        }


def _safe_error(exc: Exception) -> str:
    """Return actionable provider errors while never serializing credentials."""
    if isinstance(exc, HTTPError):
        if exc.code == 401:
            return "Claude session expired; run `claude login`"
        return f"Claude usage endpoint returned HTTP {exc.code}"
    if isinstance(exc, URLError):
        return "Provider usage service is unreachable"
    text = str(exc).strip()
    return text[:240] if text else type(exc).__name__


def snapshot(force: bool = False) -> dict[str, Any]:
    """Return a cached cross-provider snapshot; refresh both providers in parallel."""
    now = time.monotonic()
    with _cache_lock:
        cached = _cache.get("snapshot")
        if not force and cached and now - float(_cache.get("at") or 0) < CACHE_TTL_SECONDS:
            return cached

    results: dict[str, dict[str, Any]] = {}

    def collect(provider_id: str, fetcher) -> None:
        results[provider_id] = fetcher()

    workers = [
        threading.Thread(target=collect, args=("claude", fetch_claude_usage), daemon=True),
        threading.Thread(target=collect, args=("codex", fetch_codex_usage), daemon=True),
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(PROVIDER_TIMEOUT_SECONDS + 5)

    providers = []
    for provider_id, label in (("claude", "Claude"), ("codex", "Codex")):
        providers.append(results.get(provider_id) or {
            "id": provider_id,
            "label": label,
            "status": "unavailable",
            "plan": None,
            "source": "local provider CLI",
            "remaining_percent": None,
            "windows": [],
            "error": "Usage check timed out",
        })

    value = {
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "cache_ttl_seconds": CACHE_TTL_SECONDS,
        "providers": providers,
    }
    with _cache_lock:
        _cache["at"] = time.monotonic()
        _cache["snapshot"] = value
    return value
