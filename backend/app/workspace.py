"""Read-only workspace inspection for the in-browser developer console."""
from __future__ import annotations

import difflib
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

from . import config

MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_DIFF_CHARS = 500_000
MAX_ENTRIES = 1_000
MAX_SEARCH_RESULTS = 250

_SKIP_DIRS = {
    ".git",
    ".next",
    ".pytest_cache",
    ".venv",
    "__pycache__",
    "dist",
    "node_modules",
    "uploads",
    "venv",
}
_SENSITIVE_NAMES = {"auth.json", "credentials.json", "secrets.json"}
_LANGUAGES = {
    ".css": "css",
    ".go": "go",
    ".html": "html",
    ".java": "java",
    ".js": "javascript",
    ".json": "json",
    ".jsx": "jsx",
    ".md": "markdown",
    ".py": "python",
    ".rs": "rust",
    ".scss": "scss",
    ".sh": "shell",
    ".sql": "sql",
    ".toml": "toml",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".vue": "vue",
    ".xml": "xml",
    ".yaml": "yaml",
    ".yml": "yaml",
}


class WorkspaceError(ValueError):
    pass


def _root(cwd: str | None) -> Path:
    raw = cwd or str(config.WORKBENCH)
    try:
        resolved = config.resolve_workspace(raw)
    except ValueError as exc:
        raise WorkspaceError(str(exc)) from exc
    return Path(resolved or config.WORKBENCH).resolve()


def _is_sensitive(path: Path) -> bool:
    name = path.name.lower()
    return (
        name in _SENSITIVE_NAMES
        or name == ".env"
        or name.startswith(".env.")
        or path.suffix.lower() in {".key", ".pem", ".pfx", ".secret"}
    )


def _entry(root: Path, relative: str | None, *, must_exist: bool = True) -> Path:
    raw = (relative or "").replace("\\", "/").lstrip("/")
    candidate = (root / raw).resolve()
    if candidate != root and root not in candidate.parents:
        raise WorkspaceError("path escapes the selected workspace")
    if must_exist and not candidate.exists():
        raise WorkspaceError(f"path not found: {relative}")
    parts = candidate.relative_to(root).parts if candidate != root else ()
    if any(part in _SKIP_DIRS for part in parts):
        raise WorkspaceError("path is not exposed in the workspace console")
    if _is_sensitive(candidate):
        raise WorkspaceError("sensitive files are not exposed in the workspace console")
    return candidate


def _relative(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


def list_directory(cwd: str | None, relative: str | None = None) -> dict:
    root = _root(cwd)
    directory = _entry(root, relative)
    if not directory.is_dir():
        raise WorkspaceError("path is not a directory")
    entries: list[dict[str, Any]] = []
    try:
        children = sorted(directory.iterdir(), key=lambda p: (not p.is_dir(), p.name.casefold()))
    except OSError as exc:
        raise WorkspaceError(f"cannot read directory: {exc}") from exc
    for child in children:
        if len(entries) >= MAX_ENTRIES:
            break
        if child.is_dir() and child.name in _SKIP_DIRS:
            continue
        if _is_sensitive(child):
            continue
        try:
            stat = child.stat()
        except OSError:
            continue
        entries.append(
            {
                "name": child.name,
                "path": _relative(root, child),
                "kind": "directory" if child.is_dir() else "file",
                "size": None if child.is_dir() else stat.st_size,
                "modified_at": stat.st_mtime,
                "language": None if child.is_dir() else _LANGUAGES.get(child.suffix.lower(), "text"),
            }
        )
    return {
        "root": str(root),
        "path": _relative(root, directory) if directory != root else "",
        "entries": entries,
        "truncated": len(entries) >= MAX_ENTRIES,
    }


def read_file(cwd: str | None, relative: str) -> dict:
    root = _root(cwd)
    path = _entry(root, relative)
    if not path.is_file():
        raise WorkspaceError("path is not a file")
    size = path.stat().st_size
    if size > MAX_FILE_BYTES:
        raise WorkspaceError(f"file is too large to preview ({size} bytes)")
    raw = path.read_bytes()
    if b"\0" in raw[:8192]:
        raise WorkspaceError("binary files are not previewed")
    return {
        "root": str(root),
        "path": _relative(root, path),
        "content": raw.decode("utf-8", errors="replace"),
        "size": size,
        "modified_at": path.stat().st_mtime,
        "language": _LANGUAGES.get(path.suffix.lower(), "text"),
    }


def search_text(cwd: str | None, query: str, limit: int = 100) -> dict:
    """Search workspace text with ripgrep while preserving preview guardrails."""
    root = _root(cwd)
    clean_query = query.strip()
    if len(clean_query) < 2:
        raise WorkspaceError("search query must contain at least 2 characters")
    if len(clean_query) > 200:
        raise WorkspaceError("search query is too long")
    safe_limit = max(1, min(limit, MAX_SEARCH_RESULTS))
    rg = shutil.which("rg")
    if not rg:
        raise WorkspaceError("ripgrep is not available")
    args = [
        rg,
        "--json",
        "--fixed-strings",
        "--smart-case",
        "--line-number",
        "--color",
        "never",
        "--glob",
        "!**/.git/**",
        "--glob",
        "!**/.next/**",
        "--glob",
        "!**/.venv/**",
        "--glob",
        "!**/dist/**",
        "--glob",
        "!**/node_modules/**",
        "--glob",
        "!**/uploads/**",
        "--glob",
        "!**/.env*",
        "--glob",
        "!**/*.key",
        "--glob",
        "!**/*.pem",
        "--glob",
        "!**/*.pfx",
        "--glob",
        "!**/*.secret",
        "--",
        clean_query,
        ".",
    ]
    try:
        result = subprocess.run(
            args,
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=12,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise WorkspaceError(f"workspace search failed: {exc}") from exc
    if result.returncode not in {0, 1}:
        detail = result.stderr.strip() or f"ripgrep exited with {result.returncode}"
        raise WorkspaceError(f"workspace search failed: {detail}")

    matches: list[dict[str, Any]] = []
    truncated = False
    for raw in result.stdout.splitlines():
        try:
            event = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if event.get("type") != "match":
            continue
        data = event.get("data") or {}
        relative = str((data.get("path") or {}).get("text") or "").replace("\\", "/")
        try:
            path = _entry(root, relative)
        except WorkspaceError:
            continue
        if not path.is_file():
            continue
        if len(matches) >= safe_limit:
            truncated = True
            break
        matches.append(
            {
                "path": _relative(root, path),
                "line": int(data.get("line_number") or 0),
                "preview": str((data.get("lines") or {}).get("text") or "").rstrip("\r\n")[:500],
            }
        )
    return {
        "root": str(root),
        "query": clean_query,
        "matches": matches,
        "truncated": truncated,
    }


def _git(root: Path, *args: str, timeout: int = 10, check: bool = True) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            text=False,
            timeout=timeout,
            check=check,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise WorkspaceError(f"git inspection failed: {exc}") from exc


def git_status(cwd: str | None) -> dict:
    root = _root(cwd)
    probe = _git(root, "rev-parse", "--show-toplevel", check=False)
    if probe.returncode != 0:
        return {"root": str(root), "is_git": False, "changes": []}
    top = probe.stdout.decode("utf-8", errors="replace").strip()
    result = _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--", ".")
    records = result.stdout.split(b"\0")
    changes = []
    skip_next = False
    for raw in records:
        if not raw:
            continue
        if skip_next:
            skip_next = False
            continue
        text = raw.decode("utf-8", errors="replace")
        if len(text) < 4:
            continue
        code, path = text[:2], text[3:]
        if "R" in code or "C" in code:
            skip_next = True
        changes.append(
            {
                "path": path.replace("\\", "/"),
                "status": code,
                "staged": code[0] not in {" ", "?"},
                "unstaged": code[1] not in {" ", "?"},
                "untracked": code == "??",
            }
        )
        if len(changes) >= MAX_ENTRIES:
            break
    return {"root": str(root), "git_root": top, "is_git": True, "changes": changes}


def git_diff(cwd: str | None, relative: str | None = None) -> dict:
    root = _root(cwd)
    path = _entry(root, relative, must_exist=False) if relative else None
    probe = _git(root, "rev-parse", "--verify", "HEAD", check=False)
    if probe.returncode != 0:
        raise WorkspaceError("workspace has no Git HEAD to diff against")
    args = ["diff", "--no-ext-diff", "--unified=3", "HEAD", "--"]
    if path:
        args.append(_relative(root, path))
    else:
        args.append(".")
    result = _git(root, *args, timeout=20)
    diff = result.stdout.decode("utf-8", errors="replace")

    if path and not diff and path.is_file():
        status = git_status(str(root))
        record = next((item for item in status["changes"] if item["path"] == _relative(root, path)), None)
        if record and record["untracked"]:
            file_data = read_file(str(root), _relative(root, path))
            lines = file_data["content"].splitlines()
            diff = "\n".join(
                difflib.unified_diff([], lines, fromfile="/dev/null", tofile=f"b/{relative}", lineterm="")
            )

    truncated = len(diff) > MAX_DIFF_CHARS
    return {
        "root": str(root),
        "path": relative or "",
        "diff": diff[:MAX_DIFF_CHARS],
        "truncated": truncated,
    }
