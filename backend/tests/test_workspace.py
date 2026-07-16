import subprocess

import pytest

from app import config, workspace


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.setattr(config, "WORKSPACE_ROOTS", [tmp_path])
    return root


def test_tree_and_file_preview_are_scoped_and_hide_secrets(project):
    (project / "src").mkdir()
    (project / "src" / "app.py").write_text("print('ok')\n", encoding="utf-8")
    (project / ".env").write_text("TOKEN=secret", encoding="utf-8")
    (project / "node_modules").mkdir()

    root = workspace.list_directory(str(project))
    assert [entry["name"] for entry in root["entries"]] == ["src"]
    src = workspace.list_directory(str(project), "src")
    assert src["entries"][0]["path"] == "src/app.py"
    preview = workspace.read_file(str(project), "src/app.py")
    assert preview["content"].splitlines() == ["print('ok')"]
    assert preview["language"] == "python"

    with pytest.raises(workspace.WorkspaceError, match="sensitive"):
        workspace.read_file(str(project), ".env")
    with pytest.raises(workspace.WorkspaceError, match="escapes"):
        workspace.read_file(str(project), "../outside.txt")


def test_git_status_and_diff_cover_tracked_and_untracked_files(project):
    def git(*args):
        return subprocess.run(
            ["git", "-C", str(project), *args],
            check=True,
            capture_output=True,
            text=True,
        )

    git("init")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Conductor Test")
    tracked = project / "tracked.py"
    tracked.write_text("value = 1\n", encoding="utf-8")
    git("add", "tracked.py")
    git("commit", "-m", "initial")

    tracked.write_text("value = 2\n", encoding="utf-8")
    (project / "new.py").write_text("created = True\n", encoding="utf-8")

    status = workspace.git_status(str(project))
    by_path = {item["path"]: item for item in status["changes"]}
    assert by_path["tracked.py"]["unstaged"] is True
    assert by_path["new.py"]["untracked"] is True
    assert "-value = 1" in workspace.git_diff(str(project), "tracked.py")["diff"]
    assert "+value = 2" in workspace.git_diff(str(project), "tracked.py")["diff"]
    assert "+created = True" in workspace.git_diff(str(project), "new.py")["diff"]
