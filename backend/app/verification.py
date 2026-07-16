"""Discover and run only project-defined verification commands.

The browser never submits raw shell text.  It picks a stable check id from the
allowlist discovered here, and the backend resolves that id again immediately
before execution.  This keeps the Workspace Console useful without turning it
into an arbitrary command-execution API.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from . import config

_NODE_SCRIPTS = ("test", "build", "lint")
_PROJECT_MARKERS = ("package.json", "pytest.ini", "pyproject.toml", "tox.ini")
_SKIP_DIRS = {".git", ".next", ".venv", "dist", "node_modules", "uploads", "venv"}


class VerificationError(ValueError):
    pass


@dataclass(frozen=True)
class CheckSpec:
    id: str
    label: str
    kind: str
    cwd: str
    args: tuple[str, ...]
    timeout_sec: int

    def public(self, root: Path) -> dict:
        workdir = Path(self.cwd)
        relative = "." if workdir == root else workdir.relative_to(root).as_posix()
        return {
            "id": self.id,
            "label": self.label,
            "kind": self.kind,
            "cwd": relative,
            "command": subprocess.list2cmdline(list(self.args)),
            "timeout_sec": self.timeout_sec,
        }


def _root(cwd: str | None) -> Path:
    raw = cwd or str(config.WORKBENCH)
    try:
        resolved = config.resolve_workspace(raw)
    except ValueError as exc:
        raise VerificationError(str(exc)) from exc
    return Path(resolved or config.WORKBENCH).resolve()


def _project_dirs(root: Path) -> list[Path]:
    candidates = [root]
    try:
        children = sorted(
            (
                path
                for path in root.iterdir()
                if path.is_dir() and path.name not in _SKIP_DIRS and not path.name.startswith(".")
            ),
            key=lambda path: path.name.casefold(),
        )
    except OSError:
        children = []
    for child in children:
        if any((child / marker).exists() for marker in _PROJECT_MARKERS) or (child / "tests").is_dir():
            candidates.append(child)
    return candidates


def _prefix(root: Path, project: Path) -> str:
    return "" if project == root else f"{project.relative_to(root).as_posix()}:"


def _label_prefix(root: Path, project: Path) -> str:
    return "" if project == root else f"{project.relative_to(root).as_posix()} · "


def _node_checks(root: Path, project: Path) -> list[CheckSpec]:
    package = project / "package.json"
    if not package.is_file() or package.stat().st_size > 2 * 1024 * 1024:
        return []
    try:
        scripts = json.loads(package.read_text(encoding="utf-8")).get("scripts", {})
    except (OSError, UnicodeError, json.JSONDecodeError, AttributeError):
        return []
    if not isinstance(scripts, dict):
        return []
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm") or (
        "npm.cmd" if os.name == "nt" else "npm"
    )
    checks = []
    for script in _NODE_SCRIPTS:
        if not isinstance(scripts.get(script), str):
            continue
        checks.append(
            CheckSpec(
                id=f"{_prefix(root, project)}node:{script}",
                label=f"{_label_prefix(root, project)}npm {script}",
                kind=script,
                cwd=str(project),
                args=(npm, "run", script),
                timeout_sec=900 if script == "build" else 600,
            )
        )
    return checks


def _python_for(project: Path) -> Path | None:
    candidates = (
        project / ".venv" / "Scripts" / "python.exe",
        project / ".venv" / "bin" / "python",
        project / "venv" / "Scripts" / "python.exe",
        project / "venv" / "bin" / "python",
    )
    return next((path.resolve() for path in candidates if path.is_file()), None)


def _pytest_check(root: Path, project: Path) -> CheckSpec | None:
    has_tests = (project / "tests").is_dir() or (project / "pytest.ini").is_file()
    pyproject = project / "pyproject.toml"
    if pyproject.is_file():
        try:
            has_tests = has_tests or "[tool.pytest" in pyproject.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            pass
    python = _python_for(project)
    if not has_tests or python is None:
        return None
    return CheckSpec(
        id=f"{_prefix(root, project)}python:pytest",
        label=f"{_label_prefix(root, project)}pytest",
        kind="test",
        cwd=str(project),
        args=(str(python), "-m", "pytest", "-q"),
        timeout_sec=600,
    )


def discover_checks(cwd: str | None) -> dict:
    root = _root(cwd)
    specs: list[CheckSpec] = []
    for project in _project_dirs(root):
        specs.extend(_node_checks(root, project))
        pytest_spec = _pytest_check(root, project)
        if pytest_spec:
            specs.append(pytest_spec)
    specs.sort(key=lambda spec: (spec.kind != "test", spec.label.casefold()))
    return {"root": str(root), "checks": [spec.public(root) for spec in specs]}


def resolve_check(cwd: str | None, check_id: str) -> CheckSpec:
    root = _root(cwd)
    for project in _project_dirs(root):
        specs = _node_checks(root, project)
        pytest_spec = _pytest_check(root, project)
        if pytest_spec:
            specs.append(pytest_spec)
        for spec in specs:
            if spec.id == check_id:
                return spec
    raise VerificationError(f"unknown verification check: {check_id}")
