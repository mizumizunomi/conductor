"""Low-level process spawning shared by the Claude and Codex runners.

Both engines are headless CLIs driven the same way: prompt in via stdin, JSONL
events out on stdout (stderr merged), line-by-line streaming, a hard timeout, and
a kill-the-whole-tree on timeout. Factoring it here keeps claude_runner and
codex_runner thin and identical in behaviour.

Windows note: we use a blocking ``subprocess.Popen`` in a worker thread
(``asyncio.to_thread``) rather than ``asyncio.create_subprocess_exec``. On
Windows uvicorn may install a SelectorEventLoop, under which asyncio subprocess
support raises NotImplementedError. The thread approach is loop-agnostic.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from typing import Optional

# Callback for streamed output lines (synchronous — just appends to a list).
LogSink = Callable[[str], None]
EventSink = Callable[[dict], None]


class ProcessCancelled(RuntimeError):
    """Raised after a user-requested cancellation kills the child process."""

# Force UTF-8 on every child. On Windows the default codepage is cp1251/OEM, so a
# child that writes Cyrillic without an explicit encoding silently corrupts it.
_UTF8_ENV = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}

# Windows CreateProcess flag: open the child in its OWN visible console window.
# This is how Conductor keeps agent runs on-screen ("не в тени", PLAN.md §5b)
# rather than in a hidden pipe. Reconciling a visible console with stdout capture
# is a Phase-1 task; for now the flag is plumbed but off by default.
CREATE_NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)


def kill_tree(pid: int) -> None:
    """Kill a process and its whole child tree (best-effort, never raises).

    ``proc.kill()`` only kills the direct child; a CLI that spawns a detached
    helper (browser, sandbox) leaves it holding the stdout pipe open. On Windows
    ``taskkill /T /F`` takes the whole subtree down so the pipe finally closes.
    """
    try:
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            timeout=15,
        )
    except Exception:  # noqa: BLE001 - cleanup must not break the caller
        pass


def popen_stream(
    args: list[str],
    cwd: str,
    on_line: Optional[LogSink],
    timeout_sec: int,
    input_text: Optional[str] = None,
    visible_console: bool = False,
    cancel_event: Optional[threading.Event] = None,
    env_overrides: Optional[dict[str, str]] = None,
) -> tuple[int, list[str]]:
    """Run a process, stream stdout (stderr merged) line-by-line, return (rc, lines).

    ``input_text`` (if given) is written to stdin and the pipe closed before
    reading output.

    ``visible_console`` runs the child in its OWN terminal window (Windows) so a
    run is watchable live rather than hidden in a pipe (PLAN.md §5b). A console
    child owns its stdout, so it cannot also be piped back to us; instead the
    child is wrapped in ``cmd /c … > <tee-file>`` and we tail that file. Both
    requirements are met: the window is on screen AND the output reaches the UI.
    """
    child_env = {**_UTF8_ENV, **(env_overrides or {})}

    if visible_console:
        return _popen_visible(
            args, cwd, on_line, timeout_sec, input_text, cancel_event, child_env
        )

    proc = subprocess.Popen(
        args,
        stdin=subprocess.PIPE if input_text is not None else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        cwd=cwd,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        env=child_env,
    )

    if input_text is not None:
        assert proc.stdin is not None
        proc.stdin.write(input_text)
        proc.stdin.close()

    lines: list[str] = []

    # Read stdout in a daemon thread so the main thread can enforce the timeout
    # independently — a surviving detached child could otherwise keep the pipe
    # open and wedge us past the watchdog.
    def _read() -> None:
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.rstrip("\r\n")
            if not line:
                continue
            lines.append(line)
            if on_line:
                on_line(line)

    reader = threading.Thread(target=_read, daemon=True)
    reader.start()

    killed = False
    cancelled = False
    deadline = time.monotonic() + timeout_sec
    while proc.poll() is None:
        if cancel_event and cancel_event.is_set():
            cancelled = True
            kill_tree(proc.pid)
            break
        if time.monotonic() >= deadline:
            killed = True
            kill_tree(proc.pid)
            break
        time.sleep(0.1)

    if killed or cancelled:
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass

    reader.join(timeout=5)

    if cancelled:
        raise ProcessCancelled("run cancelled by user")
    if killed:
        raise RuntimeError(f"process exceeded {timeout_sec}s and was killed")
    return proc.returncode, lines


def _popen_visible(
    args: list[str],
    cwd: str,
    on_line: Optional[LogSink],
    timeout_sec: int,
    input_text: Optional[str],
    cancel_event: Optional[threading.Event],
    child_env: dict[str, str],
) -> tuple[int, list[str]]:
    """Run the child in a visible console while still capturing its output.

    A CREATE_NEW_CONSOLE child writes to its own window, so there is no pipe to
    read. The bridge: launch it as ``cmd /c <child> > teefile 2>&1`` in that new
    window and tail the file from here. The window shows the run live; the tail
    feeds the same lines to the UI.

    stdin is handled by writing the prompt to a temp file and redirecting it in,
    since a new-console child does not inherit our stdin pipe.
    """
    tmpdir = tempfile.mkdtemp(prefix="conductor-run-")
    tee_path = os.path.join(tmpdir, "output.jsonl")
    in_path = os.path.join(tmpdir, "input.txt")

    # `cmd` parses the command line itself, so quote every argument for cmd's
    # rules (not the C runtime's) or a path with spaces splits into two tokens.
    def q(s: str) -> str:
        return f'"{s}"' if (" " in s or "\t" in s) else s

    child = " ".join(q(a) for a in args)
    if input_text is not None:
        with open(in_path, "w", encoding="utf-8") as fh:
            fh.write(input_text)
        child = f"{child} < {q(in_path)}"
    # /d skips AutoRun scripts that could inject noise into the captured stream.
    #
    # The outer quotes around the whole command are required, not stylistic:
    # with `cmd /c "a b\c.exe" > out`, cmd strips the first and last quote it
    # sees across the WHOLE line, so a quoted exe path plus a redirect leaves the
    # path split at its space ("C:\AI" is not recognized as a command). Wrapping
    # everything in one more pair makes cmd strip THAT pair and parse the rest
    # intact. `/s` makes this stripping rule explicit rather than heuristic.
    cmdline = f'cmd /d /s /c "{child} > {q(tee_path)} 2>&1"'

    open(tee_path, "w", encoding="utf-8").close()  # exist before the tail starts

    proc = subprocess.Popen(
        cmdline,
        cwd=cwd,
        env=child_env,
        creationflags=CREATE_NEW_CONSOLE,
    )

    lines: list[str] = []
    stop = threading.Event()

    def _tail() -> None:
        # Poll the tee file and forward whole lines as they land. A partial
        # trailing line is held back until its newline arrives, so a JSONL
        # consumer never sees a half-written record.
        pending = ""
        with open(tee_path, "r", encoding="utf-8", errors="replace") as fh:
            while True:
                chunk = fh.read()
                if chunk:
                    pending += chunk
                    while "\n" in pending:
                        line, _, pending = pending.partition("\n")
                        line = line.rstrip("\r")
                        if not line:
                            continue
                        lines.append(line)
                        if on_line:
                            on_line(line)
                elif stop.is_set():
                    # Process is gone and the file is drained — flush any
                    # unterminated final line, then finish.
                    leftover = pending.strip()
                    if leftover:
                        lines.append(leftover)
                        if on_line:
                            on_line(leftover)
                    return
                else:
                    time.sleep(0.15)

    tail = threading.Thread(target=_tail, daemon=True)
    tail.start()

    killed = False
    cancelled = False
    deadline = time.monotonic() + timeout_sec
    while proc.poll() is None:
        if cancel_event and cancel_event.is_set():
            cancelled = True
            kill_tree(proc.pid)
            break
        if time.monotonic() >= deadline:
            killed = True
            kill_tree(proc.pid)
            break
        time.sleep(0.1)

    if killed or cancelled:
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass

    # Let the tail catch up on anything written just before exit, then stop it.
    time.sleep(0.3)
    stop.set()
    tail.join(timeout=5)

    shutil.rmtree(tmpdir, ignore_errors=True)

    if cancelled:
        raise ProcessCancelled("run cancelled by user")
    if killed:
        raise RuntimeError(f"process exceeded {timeout_sec}s and was killed")
    return proc.returncode, lines
