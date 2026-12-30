import asyncio
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

import waypoint.process_lifetime as lifetime
from opencode_stubs import FakeOpenCode, fake_opencode

linux_only = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="Linux-only signal"
)

_ENV = {**os.environ, "PYTHONPATH": str(Path(lifetime.__file__).resolve().parents[1])}

# A parent that imports the backend takes many seconds on a loaded machine.
_PARENT_START_SECONDS = 60

# The parent holds uvicorn's kind of Python-level SIGTERM handler, which the child
# inherits. The sleep in the hook stands for the time from arming to exec.
_UNDER_UVICORN = """
import os, signal, subprocess, sys, time
from waypoint.process_lifetime import die_with_parent

signal.signal(signal.SIGTERM, lambda *_: None)
arm = die_with_parent()

def hook():
    arm()
    open(sys.argv[1], "w").write(str(os.getpid()))
    time.sleep(10)

subprocess.Popen(["sleep", "30"], preexec_fn=hook).wait()
"""

_BACKEND = """
import asyncio, sys
from waypoint.backends.opencode.adapter import OpenCodeAdapter

async def emit(*_args):
    return None

async def main():
    adapter = OpenCodeAdapter(emit_event=emit, binary=sys.argv[2], workdir=sys.argv[3])
    await adapter.start()
    open(sys.argv[1], "w").write(str(adapter._server_process.pid))
    await asyncio.sleep(60)

asyncio.run(main())
"""

_ORPHANED = """
import os, subprocess
from waypoint.process_lifetime import die_with_parent

hook = die_with_parent()
os.getppid = lambda: 1  # as if the parent had already died
print(subprocess.Popen(["sleep", "30"], preexec_fn=hook).wait())
"""


def _is_running(pid: int) -> bool:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except (FileNotFoundError, ProcessLookupError):
        # The second comes from reading a process that is just going away.
        return False
    # A zombie that nothing reaped has exited but keeps its /proc entry.
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


async def _child_dies_with_its_parent(script: str, pid_file: Path, *args: str) -> None:
    """Run ``script`` as a parent that writes its child's pid to ``pid_file``,
    SIGKILL it, and expect the child to exit."""
    # No stdout pipe: a child holding it open would keep wait() blocked until it exits.
    parent = await asyncio.create_subprocess_exec(
        sys.executable, "-c", script, str(pid_file), *args, env=_ENV
    )
    child = 0
    try:
        async with asyncio.timeout(_PARENT_START_SECONDS):
            while not (pid_file.exists() and pid_file.read_text()):
                # Its error is on this test's captured stderr.
                assert parent.returncode is None, "the parent exited early"
                await asyncio.sleep(0.05)
        child = int(pid_file.read_text())
        assert _is_running(child)
        parent.kill()  # SIGKILL: no shutdown path runs
        await parent.wait()
        async with asyncio.timeout(10):
            while _is_running(child):
                await asyncio.sleep(0.05)
    finally:
        if parent.returncode is None:
            parent.kill()
            await parent.wait()
        if child and _is_running(child):
            os.kill(child, signal.SIGKILL)


@linux_only
@pytest.mark.asyncio
async def test_the_local_opencode_server_stops_when_its_backend_is_killed(
    tmp_path: Path,
) -> None:
    async with FakeOpenCode().serving() as url:
        binary, _ = fake_opencode(tmp_path, int(url.rsplit(":", 1)[1]))
        await _child_dies_with_its_parent(
            _BACKEND, tmp_path / "server.pid", binary, str(tmp_path)
        )


@linux_only
@pytest.mark.asyncio
async def test_an_inherited_python_sigterm_handler_does_not_absorb_the_signal(
    tmp_path: Path,
) -> None:
    await _child_dies_with_its_parent(_UNDER_UVICORN, tmp_path / "child.pid")


@linux_only
def test_a_child_whose_parent_died_before_the_hook_is_killed_before_exec() -> None:
    result = subprocess.run(
        [sys.executable, "-c", _ORPHANED],
        env=_ENV,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.stdout.strip() == str(-signal.SIGKILL)


@linux_only
@pytest.mark.asyncio
async def test_a_child_forked_from_a_worker_thread_starts() -> None:
    await asyncio.to_thread(
        subprocess.run, ["true"], check=True, preexec_fn=lifetime.die_with_parent()
    )


def test_there_is_no_hook_off_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    assert lifetime.die_with_parent() is None
