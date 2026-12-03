"""The worker backstop script of the waypoint-lead skill.

The script runs against fake `waypoint` and `sleep` executables on PATH.
"""

import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

import pytest

_SCRIPT = (
    Path(__file__).resolve().parents[2]
    / ".agents/skills/waypoint-lead/scripts/backstop.sh"
)

# Each `sessions show` takes the next line of the `probes` file
# ("<status> <last_event_at>" or "fail"); the last line repeats once the others
# are used up.
_FAKE_WAYPOINT = """#!{python}
import json, os, sys
from pathlib import Path

root = Path(os.environ["FAKE_ROOT"])
args = sys.argv[1:]
if args == ["sessions", "output", "sid-1", "--messages", "1", "--text"]:
    print("last words of the worker")
    sys.exit(0)
if args != ["sessions", "show", "sid-1"]:
    sys.exit(f"unexpected command: {{args}}")
probes = (root / "probes").read_text().splitlines()
calls = root / "calls"
n = int(calls.read_text()) if calls.exists() else 0
calls.write_text(str(n + 1))
probe = probes[min(n, len(probes) - 1)]
if probe == "fail":
    print("error: session not found", file=sys.stderr)
    sys.exit(1)
status, event = probe.split()
print(json.dumps({{"session": {{"status": status, "last_event_at": event}}}}))
"""
_FAKE_SLEEP = '#!/bin/sh\necho "$1" >> "$FAKE_ROOT/sleeps"\n'


class Run(NamedTuple):
    result: subprocess.CompletedProcess[str]  # the script's exit and output
    calls: int  # `sessions show` invocations
    sleeps: list[str]  # the argument of each `sleep`


def _executable(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def _run(root: Path, probes: list[str], *args: str) -> Run:
    bin_dir = root / "bin"
    bin_dir.mkdir()
    _executable(bin_dir / "waypoint", _FAKE_WAYPOINT.format(python=sys.executable))
    _executable(bin_dir / "sleep", _FAKE_SLEEP)
    (root / "probes").write_text("\n".join(probes), encoding="utf-8")
    result = subprocess.run(
        [shutil.which("bash") or "/bin/bash", str(_SCRIPT), *args],
        env={
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "FAKE_ROOT": str(root),
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    calls = root / "calls"
    sleeps = root / "sleeps"
    return Run(
        result,
        int(calls.read_text()) if calls.exists() else 0,
        sleeps.read_text().split() if sleeps.exists() else [],
    )


def test_returns_after_the_quiet_window_and_restarts_it_on_activity(
    tmp_path: Path,
) -> None:
    probes = [
        "idle e1",
        "idle e1",
        "running e1",  # a running turn restarts the window
        "idle e1",
        "starting e1",  # so does a starting one
        "idle e1",
        "idle e1",
        "idle e2",  # and a new event
        "idle e2",
        "idle e2",
        "idle e2",
    ]

    run = _run(tmp_path, probes, "sid-1", "item", "3")

    assert run.result.returncode == 0, run.result.stderr
    assert run.calls == len(probes)
    assert run.sleeps == ["60"] * (len(probes) - 1)
    assert "item sid-1 quiet for 3m, status=idle last_event_at=e2" in run.result.stdout
    assert "last words of the worker" in run.result.stdout


def test_the_label_is_the_session_id_and_the_window_twenty_minutes_by_default(
    tmp_path: Path,
) -> None:
    run = _run(tmp_path, ["idle e1"], "sid-1")

    assert run.result.returncode == 0, run.result.stderr
    assert run.calls == 21  # the first sight, then twenty quiet minutes
    assert "sid-1 sid-1 quiet for 20m" in run.result.stdout


def test_a_failed_probe_neither_counts_nor_restarts_the_window(
    tmp_path: Path,
) -> None:
    # Three separate failures: as many as the window, but never in a row.
    probes = ["waiting_input e1", "fail"] * 3 + ["waiting_input e1"]

    run = _run(tmp_path, probes, "sid-1", "item", "3")

    assert run.result.returncode == 0, run.result.stdout
    assert run.calls == len(probes)


@pytest.mark.parametrize(
    ("probes", "expected_calls"),
    # the failing probes, then the one that prints the error
    [(["fail"], 2), (["idle e1", "fail"], 4)],
    ids=["at the start", "for the whole window"],
)
def test_returns_when_the_session_cannot_be_read(
    tmp_path: Path, probes: list[str], expected_calls: int
) -> None:
    run = _run(tmp_path, probes, "sid-1", "item", "2")

    assert run.result.returncode == 1
    assert run.calls == expected_calls
    assert "item sid-1 unreadable" in run.result.stdout
    assert "session not found" in run.result.stdout


@pytest.mark.parametrize("args", [(), ("sid-1", "item", "0"), ("sid-1", "item", "x")])
def test_rejects_bad_arguments(tmp_path: Path, args: tuple[str, ...]) -> None:
    run = _run(tmp_path, ["idle e1"], *args)

    assert run.result.returncode == 2
    assert "usage" in run.result.stderr
    assert run.calls == 0
