import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

import waypoint.process_lifetime as lifetime


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux-only signal")
def test_a_detached_child_dies_when_its_parent_is_killed(tmp_path) -> None:
    pid_file = tmp_path / "child.pid"
    script = textwrap.dedent(f"""
        import subprocess, time
        from waypoint.process_lifetime import die_with_parent
        child = subprocess.Popen(["sleep", "60"], start_new_session=True, preexec_fn=die_with_parent())
        open({str(pid_file)!r}, "w").write(str(child.pid))
        time.sleep(60)
        """)
    src = str(Path(lifetime.__file__).resolve().parents[1])
    parent = subprocess.Popen(
        [sys.executable, "-c", script], env={**os.environ, "PYTHONPATH": src}
    )
    deadline = time.time() + 10
    while not (pid_file.exists() and pid_file.read_text()):
        assert time.time() < deadline
        time.sleep(0.05)
    child = int(pid_file.read_text())
    parent.kill()  # SIGKILL: no shutdown path runs
    parent.wait(timeout=10)
    deadline = time.time() + 5
    while Path(f"/proc/{child}").exists() and time.time() < deadline:
        time.sleep(0.05)
    assert not Path(f"/proc/{child}").exists()
