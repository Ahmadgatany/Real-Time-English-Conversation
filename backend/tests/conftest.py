import os
import tempfile
from pathlib import Path

_TEST_DATABASE_DIRECTORY = tempfile.TemporaryDirectory(prefix="real-time-english-tests-")
os.environ["ENVIRONMENT"] = "test"
os.environ["DATABASE_URL"] = (
    "sqlite+aiosqlite:///" + (Path(_TEST_DATABASE_DIRECTORY.name) / "application.db").as_posix()
)
