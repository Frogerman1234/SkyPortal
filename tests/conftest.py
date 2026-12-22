import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


@pytest.fixture
def shm_file(tmp_path, monkeypatch):
    path = tmp_path / "shm.bin"
    monkeypatch.setenv("SKYPORTAL_SHM_FILE", str(path))
    return path


def wait_for(check, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = check()
        if value:
            return value
        time.sleep(0.005)
    raise AssertionError("timed out")
