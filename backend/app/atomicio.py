"""Atomic, lock-guarded reads/writes for the flat-file stores.

Conductor keeps durable state (agent memory, chat sessions, run history side
files) in plain files. Two hazards come with concurrent access:

* **Torn writes.** A plain ``open("w")`` truncates the file *before* the new
  bytes land. A crash mid-write leaves a half-file. We avoid this by writing to
  a temp file in the same directory, fsync-ing it, then ``os.replace`` — an
  atomic rename on both NTFS and POSIX. A reader/crash sees either the whole old
  file or the whole new one, never a torn one.

* **Read-modify-write races.** FastAPI's sync endpoints run in a threadpool, so
  two near-simultaneous edits each do their own ``read -> mutate -> write``; the
  second write clobbers the first. A per-path re-entrant lock serializes the
  whole read-modify-write, so edits compose instead of racing. Callers wrap
  their critical section in ``guard(path)``.

Both hazards are in-process only (one backend, one box). We deliberately do not
reach for OS file locks — they would not coordinate with an agent's own writes,
and agents are serialized by the single job worker.
"""
from __future__ import annotations

import os
import threading
from collections import defaultdict
from contextlib import contextmanager
from pathlib import Path

# One re-entrant lock per absolute path. RLock so a guarded section may call
# another helper that re-enters guard() for the same path without deadlocking.
_locks: dict[str, threading.RLock] = defaultdict(threading.RLock)
_locks_guard = threading.Lock()


def _lock_for(path: Path) -> threading.RLock:
    key = str(path.resolve())
    with _locks_guard:
        return _locks[key]


@contextmanager
def guard(path: Path):
    """Serialize a read-modify-write critical section for ``path``."""
    lock = _lock_for(path)
    lock.acquire()
    try:
        yield
    finally:
        lock.release()


def atomic_write_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    """Write ``text`` to ``path`` atomically (temp file + fsync + os.replace)."""
    atomic_write_bytes(path, text.encode(encoding))


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write ``data`` to ``path`` atomically.

    The temp file is created in the *same directory* so ``os.replace`` is a true
    atomic rename (cross-device renames are not atomic). fsync before replace so
    the bytes are durable on disk before the rename publishes them.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
