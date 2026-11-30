import asyncio
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

import waypoint.process_lifetime as lifetime
from opencode_stubs import FakeOpenCode, fake_opencode

_SRC = str(Path(lifetime.__file__).resolve().parents[1])

linux_only = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="Linux-only signal"
)

_BACKEND = """
import asyncio, sys
from waypoint.backends.opencode.adapter import OpenCodeAdapter

async def emit(*_args):
    return None

async def main():
    adapter = OpenCodeAdapter(emit_event=emit, binary=sys.argv[1], workdir=sys.argv[2])
    await adapter.start()
    print(adapter._server_process.pid, flush=True)
    await asyncio.sleep(60)

asyncio.run(main())
"""


def _is_running(pid: int) -> bool:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except FileNotFoundError:
        return False
    # A zombie that nothing reaped has exited but keeps its /proc entry.
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


@linux_only
def test_a_detached_child_dies_when_its_parent_is_killed(tmp_path) -> None:
    pid_file = tmp_path / "child.pid"
    script = textwrap.dedent(f"""
        import subprocess, time
        from waypoint.process_lifetime import die_with_parent
        child = subprocess.Popen(["sleep", "60"], start_new_session=True, preexec_fn=die_with_parent())
        open({str(pid_file)!r}, "w").write(str(child.pid))
        time.sleep(60)
        """)
    parent = subprocess.Popen(
        [sys.executable, "-c", script], env={**os.environ, "PYTHONPATH": _SRC}
    )
    child = 0
    try:
        deadline = time.time() + 10
        while not (pid_file.exists() and pid_file.read_text()):
            assert time.time() < deadline
            time.sleep(0.05)
        child = int(pid_file.read_text())
        parent.kill()  # SIGKILL: no shutdown path runs
        parent.wait(timeout=10)
        deadline = time.time() + 5
        while _is_running(child) and time.time() < deadline:
            time.sleep(0.05)
        assert not _is_running(child)
    finally:
        parent.kill()
        parent.wait()
        if child and _is_running(child):
            os.kill(child, signal.SIGKILL)


@linux_only
def test_a_child_whose_parent_died_before_the_hook_is_killed_before_exec() -> None:
    script = textwrap.dedent("""
        import os, subprocess
        from waypoint.process_lifetime import die_with_parent
        hook = die_with_parent()
        os.getppid = lambda: 1  # as if the parent had already died
        print(subprocess.Popen(["sleep", "30"], preexec_fn=hook).wait())
        """)
    result = subprocess.run(
        [sys.executable, "-c", script],
        env={**os.environ, "PYTHONPATH": _SRC},
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.stdout.strip() == str(-signal.SIGKILL)


@linux_only
def test_an_inherited_python_sigterm_handler_does_not_absorb_the_signal(
    tmp_path,
) -> None:
    pid_file = tmp_path / "child.pid"
    # The backend runs under uvicorn, whose Python-level SIGTERM handler the child
    # inherits. The sleep in the hook stands for the time from arming to exec.
    script = textwrap.dedent(f"""
        import os, signal, subprocess, time
        from waypoint.process_lifetime import die_with_parent
        signal.signal(signal.SIGTERM, lambda *_: None)
        arm = die_with_parent()
        def hook():
            arm()
            open({str(pid_file)!r}, "w").write(str(os.getpid()))
            time.sleep(10)
        subprocess.Popen(["sleep", "30"], preexec_fn=hook).wait()
        """)
    parent = subprocess.Popen(
        [sys.executable, "-c", script], env={**os.environ, "PYTHONPATH": _SRC}
    )
    child = 0
    try:
        deadline = time.time() + 10
        while not (pid_file.exists() and pid_file.read_text()):
            assert time.time() < deadline
            time.sleep(0.05)
        child = int(pid_file.read_text())
        parent.kill()
        parent.wait(timeout=10)
        deadline = time.time() + 5
        while _is_running(child) and time.time() < deadline:
            time.sleep(0.05)
        assert not _is_running(child)
    finally:
        parent.kill()
        parent.wait()
        if child and _is_running(child):
            os.kill(child, signal.SIGKILL)


@linux_only
def test_a_child_spawned_from_a_worker_thread_starts() -> None:
    returncodes: list[int] = []
    thread = threading.Thread(
        target=lambda: returncodes.append(
            subprocess.run(["true"], preexec_fn=lifetime.die_with_parent()).returncode
        )
    )
    thread.start()
    thread.join()
    assert returncodes == [0]


def test_there_is_no_hook_where_the_signal_is_unavailable(monkeypatch) -> None:
    monkeypatch.setattr(lifetime, "_PRCTL", None)
    assert lifetime.die_with_parent() is None


@linux_only
@pytest.mark.asyncio
async def test_the_local_opencode_server_stops_when_its_backend_is_killed(
    tmp_path: Path,
) -> None:
    async with FakeOpenCode().serving() as url:
        binary, _ = fake_opencode(tmp_path, int(url.rsplit(":", 1)[1]))
        backend = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            _BACKEND,
            binary,
            str(tmp_path),
            stdout=asyncio.subprocess.PIPE,
            env={**os.environ, "PYTHONPATH": _SRC},
        )
        server = 0
        try:
            assert backend.stdout is not None
            async with asyncio.timeout(20):
                server = int(await backend.stdout.readline())
            assert _is_running(server)
            backend.kill()  # SIGKILL: no shutdown path runs
            await backend.wait()
            async with asyncio.timeout(10):
                while _is_running(server):
                    await asyncio.sleep(0.05)
        finally:
            if backend.returncode is None:
                backend.kill()
                await backend.wait()
            if server and _is_running(server):
                os.kill(server, 9)
