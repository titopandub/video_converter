"""Shared helpers for the test suite."""

import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TMP_ROOT = REPO_ROOT / ".tmp-tests"


def workspace_temp_dir() -> tempfile.TemporaryDirectory:
    """Temp dir inside the repo.

    The DSH sandbox does not allow writes into the system TEMP directory, and
    working inside the repo also makes leftover test files easy to spot.
    """
    TMP_ROOT.mkdir(exist_ok=True)
    return tempfile.TemporaryDirectory(dir=TMP_ROOT)
