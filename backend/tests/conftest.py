import os
import shutil
import tempfile
from pathlib import Path


_ROOT = Path(tempfile.mkdtemp(prefix="conductor-tests-"))
os.environ["CONDUCTOR_DB_PATH"] = str(_ROOT / "test.db")
os.environ["CONDUCTOR_UPLOAD_DIR"] = str(_ROOT / "uploads")


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(_ROOT, ignore_errors=True)
