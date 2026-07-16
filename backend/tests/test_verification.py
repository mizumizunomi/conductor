import asyncio
import json
import sys

import pytest

from app import config, history, jobs, verification


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.setattr(config, "WORKSPACE_ROOTS", [tmp_path])
    return root


def test_discovers_only_known_project_checks(project):
    frontend = project / "frontend"
    frontend.mkdir()
    (frontend / "package.json").write_text(
        json.dumps(
            {
                "scripts": {
                    "test": "node --test",
                    "build": "vite build",
                    "deploy": "dangerous custom command",
                }
            }
        ),
        encoding="utf-8",
    )
    backend = project / "backend"
    (backend / "tests").mkdir(parents=True)
    (backend / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    python = backend / ".venv" / "Scripts" / "python.exe"
    python.parent.mkdir(parents=True)
    python.write_bytes(b"")

    result = verification.discover_checks(str(project))
    ids = {check["id"] for check in result["checks"]}

    assert ids == {"frontend:node:test", "frontend:node:build", "backend:python:pytest"}
    assert all("deploy" not in check["command"] for check in result["checks"])
    with pytest.raises(verification.VerificationError, match="unknown"):
        verification.resolve_check(str(project), "frontend:node:deploy")


def test_verification_job_streams_output_and_reports_exit_code(project, monkeypatch):
    history.init_db()
    spec = verification.CheckSpec(
        id="python:smoke",
        label="Python smoke",
        kind="test",
        cwd=str(project),
        args=(sys.executable, "-c", "print('verification passed')"),
        timeout_sec=30,
    )
    monkeypatch.setattr(verification, "resolve_check", lambda *_: spec)
    job = jobs.Job("verify", {"cwd": str(project), "check": spec.id})

    result = asyncio.run(jobs._run_job(job))

    assert result["returncode"] == 0
    assert result["is_error"] is False
    assert "verification passed" in result["full_text"]
    assert job.steps[0]["status"] == "done"
    assert [event["kind"] for event in job.activity] == [
        "plan_step", "command", "plan_step", "tool_result"
    ]


def test_verification_job_marks_nonzero_exit_as_failure(project, monkeypatch):
    history.init_db()
    spec = verification.CheckSpec(
        id="python:failure",
        label="Python failure",
        kind="test",
        cwd=str(project),
        args=(sys.executable, "-c", "print('failed check'); raise SystemExit(3)"),
        timeout_sec=30,
    )
    monkeypatch.setattr(verification, "resolve_check", lambda *_: spec)
    job = jobs.Job("verify", {"cwd": str(project), "check": spec.id})

    result = asyncio.run(jobs._run_job(job))

    assert result["returncode"] == 3
    assert result["is_error"] is True
    assert job.steps[0]["status"] == "error"
    assert job.activity[-1]["kind"] == "error"
