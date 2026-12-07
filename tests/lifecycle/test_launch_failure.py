"""Normal launcher failures release their owners in an isolated Qt process."""

import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    "stage", ["qapplication", "window", "event_loop", "active_metadata"]
)
def test_launch_failure_joins_owners_created_before_qt(
    tmp_path: Path, stage: str
) -> None:
    # The launcher owns one QApplication per process. A child access violation
    # fails this case with its original exit status and faulthandler stack.
    root = Path(__file__).resolve().parents[2]
    env = dict(
        os.environ,
        QT_QPA_PLATFORM="offscreen",
        PYTHONPATH=os.pathsep.join(str(root / p) for p in ("", "src")),
    )
    result = subprocess.run(
        [
            sys.executable,
            "-X",
            "faulthandler",
            "-m",
            "tests.support.launch_failure_probe",
            stage,
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
