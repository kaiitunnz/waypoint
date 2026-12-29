"""A start or restart prepared beside the running version, against stand-in tools.

The stand-in `uv` and `npm` install and build for real into whatever folder they
are pointed at, and serve HTTP, so the stack runs its own processes end to end.
"""

import errno
import json
import os
import shutil
import signal
import sys
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

import pytest
from ports import free_port
from process_helpers import wait_until
from service_guard import ServiceGuard

from waypointctl import cli, commands, operation, staging
from waypointctl.config import StackConfig
from waypointctl.process import is_pid_running, read_pid_file
from waypointctl.services import ServiceResult
from waypointctl.stack import WaypointStack

_HOLD = """\
[ -e "$ctl/hold-$step" ] && echo $$ > "$ctl/holding-$step"
i=0; while [ -e "$ctl/hold-$step" ] && [ $i -lt 600 ]; do sleep 0.05; i=$((i+1)); done"""

_UV = """\
ctl="@CTL@"
step="uv-$1"; [ "$2" = --check ] && step="uv-check"
@HOLD@
[ -e "$ctl/fail-$step" ] && { echo "$step went wrong"; exit 3; }
case "$1" in
  venv) mkdir -p "$3" && : > "$3/pyvenv.cfg" ;;
  sync)
    [ "$2" = --check ] && { cmp -s "$UV_PROJECT_ENVIRONMENT/synced" uv.lock; exit $?; }
    cp uv.lock "$UV_PROJECT_ENVIRONMENT/synced" ;;
  run)
    [ -e "$ctl/exit-backend" ] && exit 1
    [ -e "$ctl/late-backend" ] && exec sleep 60
    mkdir -p "$WAYPOINT_DATA_DIR/www" && : > "$WAYPOINT_DATA_DIR/www/health"
    exec "@PYTHON@" -m http.server "$WAYPOINT_PORT" --bind 127.0.0.1 \\
      --directory "$WAYPOINT_DATA_DIR/www" ;;
esac
"""

_NPM = """\
ctl="@CTL@"
step="npm-$1"; [ "$1" = run ] && step="npm-$2-$(basename "$PWD")"
@HOLD@
[ -e "$ctl/fail-$step" ] && { echo "$step went wrong"; exit 3; }
case "$1" in
  ci|install)
    # A version of its own for one app, as npm makes on a version conflict.
    mkdir -p node_modules frontend-v2/node_modules
    cat package-lock.json 2>/dev/null > node_modules/installed
    cp node_modules/installed frontend-v2/node_modules/nested
    : > node_modules/.package-lock.json ;;
  run)
    case "$2" in
      build) mkdir -p .next && cat src/* > .next/built && : > .next/BUILD_ID ;;
      *) exec "@PYTHON@" -m http.server "$PORT" --bind 127.0.0.1 --directory "$ctl" ;;
    esac ;;
esac
"""

# Generous for a loaded runner; the wait returns as soon as the folders are gone.
_DELETE_TIMEOUT = 30.0
_APPS = ("frontend", "frontend-v2")
_LIVE = (
    "backend/.venv",
    "node_modules",
    "frontend-v2/node_modules",
    "frontend/.next",
    "frontend-v2/.next",
)


class Checkout:
    def __init__(self, root: Path, guard: ServiceGuard) -> None:
        self.home = root / "repo"
        self.ctl = root / "ctl"
        self.guard = guard
        self.ctl.mkdir()
        self.write("package.json", '{"workspaces": ["frontend*", "packages/*"]}')
        self.write("package-lock.json", "lock 1")
        self.write("backend/uv.lock", "lock 1")
        for app in _APPS:
            self.write(f"{app}/package.json", json.dumps({"name": app}))
            self.write(f"{app}/next.config.ts", "export default {}")
            self.write(f"{app}/tsconfig.json", "{}")
            self.write(f"{app}/.env.local", "SECRET=untracked")
            self.write(f"{app}/src/page.ts", f"{app} 1\n")
        self.write("packages/web-core/package.json", '{"name": "@waypoint/web-core"}')
        self.write("packages/web-core/src/index.ts", "core 1")
        for name, body in (("uv", _UV), ("npm", _NPM)):
            self.stand_in(name, body)
        self.stack = self.make_stack()

    def stand_in(self, name: str, body: str, first: str = "") -> None:
        """Stand ``body`` in for ``name``, running the lines of ``first`` before it."""
        self.guard.stand_in(
            name,
            body.replace("@HOLD@", first + _HOLD)
            .replace("@CTL@", str(self.ctl))
            .replace("@PYTHON@", sys.executable),
        )

    def make_stack(self, **overrides: object) -> WaypointStack:
        settings: dict[str, object] = dict(
            home=self.home,
            state_dir=Path(os.environ["WAYPOINTCTL_STATE_DIR"]),
            backend_host="127.0.0.1",
            backend_port=free_port(),
            backend_config=self.home / "backend" / "waypoint.yaml",
            backend_data_dir=self.ctl / "data",
            frontend_host="127.0.0.1",
            frontend_port=free_port(),
            frontend_preview_port=free_port(),
            frontend_dev=False,
            # A passing start never waits it out, and a loaded box is slow.
            start_timeout=60,
            uv_cache_dir=self.ctl / "uv-cache",
            force_frontend_build=False,
            caffeinate=False,
            control_host="127.0.0.1",
            control_port=0,
            child_env=dict(os.environ),
        )
        settings.update(overrides)
        return WaypointStack(StackConfig(**settings))  # type: ignore[arg-type]

    def write(self, name: str, text: str) -> None:
        path = self.home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def read(self, name: str) -> str:
        return (self.home / name).read_text()

    def flag(self, name: str) -> Path:
        path = self.ctl / name
        path.touch()
        return path

    def update(self) -> None:
        """New packages and new code for both halves, as a pull brings them."""
        self.write("backend/uv.lock", "lock 2")
        self.write("package-lock.json", "lock 2")
        for app in _APPS:
            self.write(f"{app}/src/page.ts", f"{app} 2\n")

    def calls(self, *tools: str) -> list[str]:
        """The install and build commands run so far, in order; clears the log."""
        wanted = tools or ("uv venv", "uv sync --compile", "npm ci", "npm run build")
        return [c for c in self.guard.take() if c.startswith(wanted)]

    def pids(self) -> dict[str, int | None]:
        return {s.name: read_pid_file(s.pid_path) for s in self.stack.services}

    def healthy(self) -> list[str]:
        return [s.name for s in self.stack.services if s.status().health == "healthy"]

    def live_files(self) -> dict[str, bytes]:
        return {
            str(path): path.read_bytes()
            for name in _LIVE
            for path in (self.home / name).rglob("*")
            if path.is_file()
        }

    def leftovers(self) -> list[Path]:
        return [
            *self.home.glob(".waypoint-stage-*"),
            *(self.home / "backend").glob(".venv-*"),
        ]

    def swept(self) -> bool:
        """Whether the deleter, which runs on its own, takes every leftover."""
        return wait_until(lambda: not self.leftovers(), timeout=_DELETE_TIMEOUT)

    def in_thread(
        self, call: Callable[[], ServiceResult]
    ) -> tuple[threading.Thread, list[ServiceResult]]:
        results: list[ServiceResult] = []
        thread = threading.Thread(target=lambda: results.append(call()), daemon=True)
        thread.start()
        return thread, results

    def reached(self, command: str) -> None:
        assert wait_until(
            lambda: any(c.startswith(command) for c in self.guard.calls()), timeout=15
        ), self.guard.calls()


def _quiet(_stream: str, _line: str) -> None:
    pass


def _lines(stack: WaypointStack) -> list[str]:
    lines: list[str] = []
    stack.status(lambda _stream, line: lines.append(line))
    return lines


@pytest.fixture
def checkout(tmp_path: Path, service_guard: ServiceGuard) -> Iterator[Checkout]:
    checkout = Checkout(tmp_path, service_guard)
    yield checkout
    for flag in checkout.ctl.glob("hold-*"):
        flag.unlink()
    checkout.stack.stop(_quiet)
    service_guard.take()


@pytest.fixture
def running(checkout: Checkout) -> Checkout:
    lines: list[str] = []
    result = checkout.stack.start(lambda _stream, line: lines.append(line))
    assert result.ok, "\n".join([result.message, *lines])
    # Its stage is deleted in the background; a test must not find it.
    assert checkout.swept()
    checkout.guard.take()
    return checkout


def test_a_first_start_prepares_everything_and_deletes_its_stage(
    checkout: Checkout,
) -> None:
    result = checkout.stack.start(_quiet)

    assert result.ok, result.message
    assert checkout.healthy() == ["backend", "frontend", "frontend-preview"]
    calls = checkout.calls()
    assert [c.split()[:2] for c in calls].count(["npm", "ci"]) == 1
    assert calls.count("npm run build") == 2
    assert checkout.read("node_modules/installed") == "lock 1"
    assert checkout.read("frontend/.next/built") == "frontend 1\n"
    assert checkout.read("backend/.venv/synced") == "lock 1"
    assert checkout.swept()


def test_a_restart_with_nothing_to_do_installs_and_builds_nothing(
    running: Checkout,
) -> None:
    before = running.pids()
    logs: list[str] = []

    assert running.stack.restart("all", lambda _stream, line: logs.append(line)).ok

    # Its own status at the end names no operation: there is none left to follow.
    assert not any(line.startswith("operation:") for line in logs)
    assert running.calls() == []
    assert running.pids()["backend"] != before["backend"]


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("backend", ["uv venv", "uv sync --compile"]),
        ("frontend", ["npm ci", "npm run build", "npm run build"]),
    ],
)
def test_a_restart_prepares_only_its_target(
    running: Checkout, target: str, expected: list[str]
) -> None:
    running.update()

    assert running.stack.restart(target, _quiet).ok

    calls = running.calls()
    assert len(calls) == len(expected)
    assert all(
        call.startswith(want) for call, want in zip(calls, expected, strict=True)
    )


def test_an_update_swaps_in_the_new_packages_and_builds(running: Checkout) -> None:
    running.update()

    assert running.stack.restart("all", _quiet).ok

    assert running.read("backend/.venv/synced") == "lock 2"
    assert running.read("frontend/.next/built") == "frontend 2\n"
    assert running.read("frontend-v2/.next/built") == "frontend-v2 2\n"
    assert len(running.healthy()) == 3
    assert running.swept()
    record = operation.current_record()
    assert record is not None and record.succeeded


@pytest.mark.parametrize(
    ("step", "reason"),
    [
        ("uv-venv", "backend dependency install exited with 3"),
        ("uv-sync", "backend dependency install exited with 3"),
        ("npm-ci", "frontend dependency install exited with 3"),
        ("npm-build-frontend", "frontend build exited with 3"),
        ("npm-build-frontend-v2", "frontend-preview build exited with 3"),
    ],
)
def test_a_failed_preparation_changes_nothing(
    running: Checkout, step: str, reason: str
) -> None:
    before, pids = running.live_files(), running.pids()
    running.update()
    running.flag(f"fail-{step}")
    logs: list[str] = []

    result = running.stack.restart("all", lambda _stream, line: logs.append(line))

    assert result.ok is False
    assert reason in result.message and "nothing was restarted" in result.message
    assert running.live_files() == before
    assert running.pids() == pids and len(running.healthy()) == 3
    assert any(reason in line for line in _lines(running.stack))
    assert running.swept()
    # The command's own output reaches the caller and the service's log.
    assert f"{step} went wrong" in logs
    assert any(
        f"{step} went wrong" in svc.log_path.read_text()
        for svc in running.stack.services
    )
    # Where only a page failed, the backend can be deployed on its own.
    hinted = "waypointctl restart backend" in result.message
    assert hinted is not step.startswith("uv-")


def test_a_failed_start_keeps_the_services_it_could_prepare(
    checkout: Checkout,
) -> None:
    checkout.flag("fail-npm-build-frontend")

    result = checkout.stack.start(_quiet)

    assert result.ok is False and "frontend build exited with 3" in result.message
    assert checkout.healthy() == ["backend", "frontend-preview"]


@pytest.mark.parametrize(
    ("flag", "message", "left_running"),
    [
        ("late-backend", "did not become healthy within 8s; it is left", True),
        ("exit-backend", "backend exited while starting", False),
    ],
)
def test_a_late_or_exited_service_does_not_take_down_the_others(
    checkout: Checkout, flag: str, message: str, left_running: bool
) -> None:
    checkout.stack = checkout.make_stack(start_timeout=8)
    checkout.flag(flag)

    result = checkout.stack.start(_quiet)

    assert result.ok is False and message in result.message
    assert checkout.healthy() == ["frontend", "frontend-preview"]
    assert checkout.stack.backend.running is left_running


def test_an_edit_during_a_build_is_built_again(running: Checkout) -> None:
    running.update()
    hold = running.flag("hold-npm-build-frontend")
    thread, results = running.in_thread(lambda: running.stack.restart("all", _quiet))
    running.reached("npm run build")

    running.write("frontend/src/page.ts", "frontend 3\n")
    hold.unlink()
    thread.join(timeout=30)

    assert results[0].ok, results[0].message
    assert running.calls("npm run build") == ["npm run build"] * 3
    assert running.read("frontend/.next/built") == "frontend 3\n"


def test_packages_that_change_during_a_build_are_installed_again(
    running: Checkout,
) -> None:
    running.write("frontend/src/page.ts", "frontend 2\n")
    hold = running.flag("hold-npm-build-frontend")
    thread, results = running.in_thread(lambda: running.stack.restart("all", _quiet))
    running.reached("npm run build")

    running.write("backend/uv.lock", "lock 2")
    running.write("package-lock.json", "lock 2")
    hold.unlink()
    thread.join(timeout=30)

    assert results[0].ok, results[0].message
    assert running.read("backend/.venv/synced") == "lock 2"
    calls = running.calls("npm ci", "npm run build")
    # The build made with the old packages is made again with the new.
    assert calls == ["npm run build", "npm ci", "npm run build", "npm run build"]


def test_an_interrupt_as_the_builds_start_ends_them(
    running: Checkout, monkeypatch: pytest.MonkeyPatch
) -> None:
    running.update()
    running.flag("hold-npm-build-frontend")

    class Interrupted(ThreadPoolExecutor):
        def submit[**P, T](
            self, fn: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs
        ) -> Future[T]:
            super().submit(fn, *args, **kwargs)
            running.reached("npm run build")
            raise KeyboardInterrupt

    monkeypatch.setattr(staging, "ThreadPoolExecutor", Interrupted)
    started = time.monotonic()

    with pytest.raises(KeyboardInterrupt):
        running.stack.restart("all", _quiet)

    # Far short of the hold, which the build would otherwise be left to.
    assert time.monotonic() - started < 15


def _delete_as_it_is_copied(monkeypatch: pytest.MonkeyPatch) -> None:
    """Delete any ``gone.ts`` between the listing of its folder and its copy."""
    ignore_patterns = shutil.ignore_patterns

    def patterns(*names: str) -> Callable[[str, list[str]], set[str]]:
        ignore = ignore_patterns(*names)

        def ignoring(folder: str, entries: list[str]) -> set[str]:
            if "gone.ts" in entries:
                (Path(folder) / "gone.ts").unlink(missing_ok=True)
            return ignore(folder, entries)

        return ignoring

    monkeypatch.setattr(shutil, "ignore_patterns", patterns)


@pytest.mark.parametrize("packages_changed", [True, False])
def test_a_file_that_goes_away_while_copied_is_prepared_again(
    running: Checkout, monkeypatch: pytest.MonkeyPatch, packages_changed: bool
) -> None:
    # A build that needs the checkout's own packages, as a new dependency does.
    running.stand_in(
        "npm",
        _NPM,
        first='if [ "$1" = run ]; then\n'
        "  nm=../node_modules/installed; [ -e $nm ] || nm=../../node_modules/installed\n"
        '  cmp -s "$nm" ../package-lock.json || { echo stale packages; exit 3; }\n'
        "fi\n",
    )
    if packages_changed:
        running.update()
    running.write("frontend/src/page.ts", "frontend 2\n")
    running.write("frontend/src/gone.ts", "gone")
    _delete_as_it_is_copied(monkeypatch)

    result = running.stack.restart("all", _quiet)

    assert result.ok, result.message
    assert running.read("frontend/.next/built") == "frontend 2\n"


def test_a_file_that_goes_away_from_a_shared_workspace_is_prepared_again(
    running: Checkout, monkeypatch: pytest.MonkeyPatch
) -> None:
    running.write("frontend/src/page.ts", "frontend 2\n")
    running.write("packages/web-core/src/gone.ts", "gone")
    _delete_as_it_is_copied(monkeypatch)

    result = running.stack.restart("all", _quiet)

    assert result.ok, result.message
    assert running.read("frontend/.next/built") == "frontend 2\n"


def test_a_file_that_goes_away_on_the_last_attempt_fails_the_restart(
    running: Checkout, monkeypatch: pytest.MonkeyPatch
) -> None:
    running.write("frontend/src/gone.ts", "gone")
    _delete_as_it_is_copied(monkeypatch)
    monkeypatch.setattr(staging, "_ATTEMPTS", 1)

    result = running.stack.restart("all", _quiet)

    assert result.ok is False and "No such file or directory" in result.message


def test_a_checkout_that_keeps_changing_fails_the_restart(running: Checkout) -> None:
    pids = running.pids()
    running.write("frontend/src/page.ts", "frontend 2\n")
    running.guard.stand_in(
        "npm",
        "mkdir -p .next && : > .next/BUILD_ID\n"
        f'sleep 0.1; echo "$$" > "{running.home}/frontend/src/page.ts"',
    )

    result = running.stack.restart("frontend", _quiet)

    assert result.ok is False and "still out of date after 3 attempts" in result.message
    assert running.pids() == pids


def test_a_build_goes_unused_with_packages_that_keep_changing(
    running: Checkout,
) -> None:
    running.stack.stop(_quiet)
    running.write("package-lock.json", "lock 2")
    for app in _APPS:
        running.write(f"{app}/src/page.ts", f"{app} 2\n")
    # An input of the packages and of one app's build, not of the other's.
    manifest = running.home / "frontend-v2" / "package.json"
    running.stand_in(
        "npm",
        _NPM,
        first='if [ "$1 $2" = "run build" ]; then\n'
        f'  sleep 0.2; touch "{manifest}"\n'
        "fi\n",
    )

    result = running.stack.start(_quiet)

    assert result.ok is False and "still out of date" in result.message
    assert running.read("frontend/.next/built") == "frontend 1\n"


def test_a_build_starts_from_the_last_builds_state(running: Checkout) -> None:
    # What `next build` in the app's own folder would find there.
    state = (".tsbuildinfo", ".rscinfo", ".previewinfo")
    for name in state:
        running.write(f"frontend/.next/cache/{name}", "carried")
    running.write("frontend/.next/cache/turbopack/entry", "compiled")
    running.write("frontend/src/page.ts", "frontend 2\n")

    result = running.stack.restart("frontend", _quiet)

    # The stand-in build leaves its cache alone, so what the stage was given is
    # what the swap made live.
    assert result.ok, result.message
    assert running.read("frontend/.next/built") == "frontend 2\n"
    for name in state:
        assert running.read(f"frontend/.next/cache/{name}") == "carried"
    assert not (running.home / "frontend/.next/cache/turbopack").exists()


class _Crash(BaseException):
    pass


@pytest.mark.parametrize("renames", range(11))
def test_the_start_after_a_crash_in_the_swap_recovers(
    running: Checkout, monkeypatch: pytest.MonkeyPatch, renames: int
) -> None:
    running.update()
    done: list[Path] = []
    rename = Path.rename

    def crashing(path: Path, target: Path) -> Path:
        # Renames beside the swap's, such as the record of the operation, go on.
        if Path(path).name.startswith("operation.json"):
            return rename(path, target)
        if len(done) == renames:
            raise _Crash
        done.append(path)
        return rename(path, target)

    crashed = False
    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", crashing)
        patch.setattr(staging, "discard", lambda _paths: None)
        try:
            running.stack.restart("all", _quiet)
        except _Crash:
            crashed = True

    # The swap renames ten times, so the last case finds nothing left to cut off.
    assert crashed == (renames < 10)

    result = running.stack.start(_quiet)

    assert result.ok, result.message
    assert running.read("backend/.venv/synced") == "lock 2"
    assert running.read("node_modules/installed") == "lock 2"
    assert running.read("frontend-v2/node_modules/nested") == "lock 2"
    for app in _APPS:
        assert running.read(f"{app}/.next/built") == f"{app} 2\n"
    assert len(running.healthy()) == 3
    assert running.swept()


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP])
def test_an_interrupt_during_the_swap_is_held_until_it_is_done(
    running: Checkout, monkeypatch: pytest.MonkeyPatch, signum: int
) -> None:
    if signum != signal.SIGINT and signal.getsignal(signum) != signal.SIG_DFL:
        pytest.skip("the signal does not have its default action here")
    running.update()
    rename = Path.rename
    sent: list[bool] = []

    def interrupted(path: Path, target: Path) -> Path:
        if path.name == ".venv" and not sent:
            sent.append(True)
            signal.raise_signal(signum)
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", interrupted)

    # As a command does, which makes a termination unwind like Ctrl+C.
    with cli._interruptible(), pytest.raises(KeyboardInterrupt):
        # Left at its default, the signal would end the test run.
        assert signum == signal.SIGINT or signal.getsignal(signum) != signal.SIG_DFL
        running.stack.restart("all", _quiet)

    assert running.read("backend/.venv/synced") == "lock 2"
    assert running.read("frontend-v2/.next/built") == "frontend-v2 2\n"
    assert len([pid for pid in running.pids().values() if pid]) == 3


def test_a_rename_that_fails_puts_the_old_version_back(
    running: Checkout, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = running.live_files()
    running.update()
    rename = Path.rename

    def failing(path: Path, target: Path) -> Path:
        if path.name == ".next" and ".waypoint-stage-" in str(path):
            raise OSError("device is busy")
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", failing)

    result = running.stack.restart("all", _quiet)

    assert result.ok is False and "device is busy" in result.message
    assert running.live_files() == before
    assert len(running.healthy()) == 3


@pytest.mark.parametrize("live", ["backend/.venv", "frontend/.next"])
def test_a_folder_made_in_a_live_ones_place_gives_way_to_the_old_one(
    running: Checkout, monkeypatch: pytest.MonkeyPatch, live: str
) -> None:
    before = running.live_files()
    running.update()
    rename = Path.rename
    folder = running.home / live
    made: list[bool] = []

    # As a `uv run` does between the two renames of a swap.
    def recreating(path: Path, target: Path) -> Path:
        moved = rename(path, target)
        if path == folder and not made:
            made.append(True)
            (folder / "other").mkdir(parents=True)
        return moved

    monkeypatch.setattr(Path, "rename", recreating)

    result = running.stack.restart("all", _quiet)

    assert result.ok is False and "could not swap in the new version" in result.message
    assert running.live_files() == before
    assert len(running.healthy()) == 3
    assert running.swept()


def test_an_old_folder_that_cannot_be_put_back_is_never_deleted(
    running: Checkout, monkeypatch: pytest.MonkeyPatch
) -> None:
    running.update()
    rename = Path.rename

    # Neither the new environment nor the old one can take the live place.
    def stuck(path: Path, target: Path) -> Path:
        if Path(target).name == ".venv":
            raise OSError("device is busy")
        return rename(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", stuck)
        result = running.stack.restart("all", _quiet)

    assert result.ok is False and "is kept in" in result.message
    assert len(running.healthy()) == 3
    kept = list((running.home / "backend").glob(".venv-old-*-kept/env/synced"))
    assert [path.read_text() for path in kept] == ["lock 1"]
    # Nor by a later operation, which sweeps what earlier ones left.
    assert running.stack.restart("all", _quiet).ok
    assert wait_until(
        lambda: all(p.name.endswith("-kept") for p in running.leftovers()),
        timeout=_DELETE_TIMEOUT,
    )
    assert kept[0].exists()


def test_a_new_folder_that_cannot_be_taken_back_does_not_stop_the_rest(
    running: Checkout, monkeypatch: pytest.MonkeyPatch
) -> None:
    running.update()
    rename = Path.rename

    # The frontend's build fails to swap, and then the new environment to leave.
    def stuck(path: Path, target: Path) -> Path:
        staged_build = path.name == ".next" and ".waypoint-stage-" in str(path)
        if staged_build or Path(target).name.startswith(".venv-next-"):
            raise OSError("device is busy")
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", stuck)

    result = running.stack.restart("all", _quiet)

    assert result.ok is False and "device is busy" in result.message
    assert running.read("backend/.venv/synced") == "lock 1"
    assert len(running.healthy()) == 3


def _full_disk(*_args: object, **_kwargs: object) -> None:
    raise OSError(errno.ENOSPC, "No space left on device")


def test_a_record_that_cannot_be_written_stops_nothing(
    running: Checkout, monkeypatch: pytest.MonkeyPatch
) -> None:
    running.update()
    write = operation._write_record

    # The disk fills once the operation has begun.
    def failing(record: operation.OperationRecord) -> None:
        if record.phase != "checking what changed":
            _full_disk()
        write(record)

    monkeypatch.setattr(operation, "_write_record", failing)

    result = running.stack.restart("all", _quiet)

    assert result.ok, result.message
    assert len(running.healthy()) == 3
    # Unlocked and never ended, as far as the record can tell.
    assert operation.current_record() is None


def test_an_operation_that_cannot_record_itself_does_not_begin(
    running: Checkout, monkeypatch: pytest.MonkeyPatch
) -> None:
    pids = running.pids()

    with monkeypatch.context() as patch:
        patch.setattr(operation, "_write_record", _full_disk)
        # The traceback is kept, so only a closed lock is a free one.
        with pytest.raises(OSError) as raised:
            running.stack.restart("all", _quiet)

    assert raised.value.errno == errno.ENOSPC
    assert running.pids() == pids
    # Nor does it keep the lock.
    assert running.stack.restart("all", _quiet).ok


def test_a_stop_that_cannot_write_its_reason_still_cancels(
    running: Checkout, monkeypatch: pytest.MonkeyPatch
) -> None:
    running.update()
    running.flag("hold-npm-ci")
    thread, results = running.in_thread(lambda: running.stack.restart("all", _quiet))
    running.reached("npm ci")
    write_text = Path.write_text

    def failing(path: Path, data: str, encoding: str | None = None) -> int:
        if path.name == "operation.cancel":
            path.touch()
            _full_disk()
        return write_text(path, data, encoding=encoding)

    monkeypatch.setattr(Path, "write_text", failing)

    # A raised error would hold the services lock until its traceback is gone.
    try:
        stopped = running.stack.stop(_quiet).ok
    except OSError:
        stopped = False
    assert stopped
    thread.join(timeout=30)

    assert results[0].message == "cancelled by stop"
    assert not any(running.pids().values()), running.pids()


@pytest.mark.parametrize("held", ["uv-sync", "npm-ci", "npm-build-frontend"])
def test_a_stop_during_preparation_cancels_the_operation(
    running: Checkout, held: str
) -> None:
    before, pids = running.live_files(), running.pids()
    running.update()
    running.flag(f"hold-{held}")
    thread, results = running.in_thread(lambda: running.stack.restart("all", _quiet))
    commands = {"uv-sync": "uv sync --compile", "npm-ci": "npm ci"}
    running.reached(commands.get(held, "npm run build"))
    holding = running.ctl / f"holding-{held}"
    assert wait_until(lambda: holding.exists() and holding.read_text(), timeout=15)
    command = int(holding.read_text())

    assert running.stack.stop(_quiet, "frontend-preview").ok
    thread.join(timeout=30)

    assert results[0].ok is False
    assert results[0].message == "cancelled by stop frontend-preview"
    assert running.live_files() == before
    assert running.pids() == {**pids, "frontend-preview": None}
    assert running.healthy() == ["backend", "frontend"]
    assert any("cancelled by" in line for line in _lines(running.stack))
    assert wait_until(lambda: not is_pid_running(command))


def test_a_full_stop_leaves_no_failure_behind(running: Checkout) -> None:
    running.update()
    running.flag("hold-npm-ci")
    thread, results = running.in_thread(lambda: running.stack.restart("all", _quiet))
    running.reached("npm ci")

    assert running.stack.stop(_quiet).ok
    thread.join(timeout=30)

    assert results[0].ok is False
    assert not any(line.startswith("operation:") for line in _lines(running.stack))
    assert not any(running.pids().values())


def test_a_full_stop_stays_one_when_another_stop_follows(running: Checkout) -> None:
    held = running.stack.begin("restart", "all")

    running.stack.claim_stop("all").close()
    running.stack.claim_stop("frontend").close()
    cancelled_by = held.cancelled_by()
    held.finish("cancelled")

    assert cancelled_by == "stop all"
    assert operation.current_record() is None


def test_a_start_follows_a_stop_that_cancelled_a_restart(running: Checkout) -> None:
    # An install that takes a while to end, so the restart is slow to let go.
    running.stand_in(
        "npm",
        _NPM,
        first='if [ "$1" = ci ] && [ -e "$ctl/slow" ]; then\n'
        "  trap 'touch \"$ctl/ending\"; sleep 3; exit 1' TERM\n"
        '  while [ -e "$ctl/slow" ]; do sleep 0.05; done\n'
        "fi\n",
    )
    running.update()
    slow = running.flag("slow")
    thread, _ = running.in_thread(lambda: running.stack.restart("all", _quiet))
    running.reached("npm ci")
    running.stack.stop(_quiet)
    assert wait_until((running.ctl / "ending").exists, timeout=15)
    slow.unlink()

    result = running.stack.start(_quiet)

    assert result.ok, result.message
    thread.join(timeout=30)


@pytest.mark.parametrize(
    ("restarted", "stopped"), [("all", "all"), ("frontend", "backend")]
)
def test_a_stop_given_while_a_start_waits_stops_that_start_too(
    running: Checkout,
    monkeypatch: pytest.MonkeyPatch,
    restarted: str,
    stopped: str,
) -> None:
    # An install that takes a while to end, so the restart is slow to let go.
    running.stand_in(
        "npm", _NPM, first="trap 'touch \"$ctl/ending\"; sleep 3; exit 1' TERM\n"
    )
    running.update()
    running.flag("hold-npm-ci")
    restart, _ = running.in_thread(lambda: running.stack.restart(restarted, _quiet))
    running.reached("npm ci")
    running.stack.stop(_quiet, restarted)
    assert wait_until((running.ctl / "ending").exists, timeout=15)
    looked = threading.Event()
    cancelled_at = operation._cancelled_at

    def looking() -> int | None:
        looked.set()
        return cancelled_at()

    monkeypatch.setattr(operation, "_cancelled_at", looking)
    start, results = running.in_thread(lambda: running.stack.start(_quiet))
    assert looked.wait(10)

    running.stack.stop(_quiet, stopped)
    start.join(timeout=30)
    restart.join(timeout=30)

    assert results[0].message == f"cancelled by stop {stopped}"
    assert not any(running.pids().values()), running.pids()


def test_a_second_operation_is_refused_with_what_is_running(
    running: Checkout,
) -> None:
    running.update()
    hold = running.flag("hold-npm-ci")
    thread, results = running.in_thread(lambda: running.stack.restart("all", _quiet))
    running.reached("npm ci")

    refused = running.stack.start(_quiet, "backend")
    lines = _lines(running.stack)
    hold.unlink()
    thread.join(timeout=30)

    assert refused.ok is False
    assert "restart all is already running (installing frontend" in refused.message
    assert "operation: restart all: installing frontend packages" in lines
    assert lines[0].startswith("backend: running pid=")
    assert results[0].ok
    assert not any(line.startswith("operation:") for line in _lines(running.stack))


@pytest.mark.parametrize("target", ["all", "frontend"])
def test_packages_are_not_replaced_under_a_preview_that_keeps_running(
    running: Checkout, target: str
) -> None:
    running.stack.stop(_quiet, "backend")
    running.stack.stop(_quiet, "frontend-preview")
    assert running.stack.start(_quiet, "frontend-preview").ok
    running.stack.frontend.stop(_quiet)
    running.guard.take()
    preview = running.pids()["frontend-preview"]
    running.write("package-lock.json", "lock 2")

    result = running.stack.start(_quiet, target)

    assert result.ok is False
    assert "while frontend-preview is running" in result.message
    assert running.calls("npm ci") == []
    assert running.pids()["frontend-preview"] == preview


def test_a_lone_preview_start_is_refused_when_packages_changed(
    running: Checkout,
) -> None:
    running.stack.frontend_preview.stop(_quiet)
    running.write("package-lock.json", "lock 2")

    result = running.stack.start(_quiet, "frontend-preview")

    assert result.ok is False and "while frontend is running" in result.message


def test_dev_mode_installs_and_builds_nothing_else(checkout: Checkout) -> None:
    checkout.stack = checkout.make_stack(frontend_dev=True)

    assert checkout.stack.start(_quiet).ok

    assert checkout.calls("npm ci", "npm run build") == ["npm ci"]


def test_a_checkout_without_a_lockfile_installs_and_gains_none(
    checkout: Checkout,
) -> None:
    (checkout.home / "package-lock.json").unlink()

    assert checkout.stack.start(_quiet).ok
    assert checkout.calls("npm ci", "npm install") == ["npm install"]
    assert not (checkout.home / "package-lock.json").exists()

    assert checkout.stack.restart("frontend", _quiet).ok
    assert checkout.calls("npm ci", "npm install", "npm run build") == []


def test_a_project_environment_elsewhere_is_the_one_replaced(
    checkout: Checkout, tmp_path: Path
) -> None:
    env = tmp_path / "elsewhere" / "venv"
    env.parent.mkdir()
    checkout.stack = checkout.make_stack(
        child_env={**os.environ, "UV_PROJECT_ENVIRONMENT": str(env)}
    )

    assert checkout.stack.start(_quiet, "backend").ok

    assert (env / "synced").read_text() == "lock 1"
    assert not (checkout.home / "backend" / ".venv").exists()


def test_the_stage_holds_the_untracked_inputs_and_is_ignored_by_git(
    running: Checkout,
) -> None:
    running.write("frontend/src/page.ts", "frontend 2\n")
    hold = running.flag("hold-npm-build-frontend")
    thread, _ = running.in_thread(lambda: running.stack.restart("all", _quiet))
    running.reached("npm run build")

    (stage,) = running.home.glob(".waypoint-stage-*")
    assert (stage / ".gitignore").read_text() == "*\n"
    assert (stage / "frontend" / ".env.local").read_text() == "SECRET=untracked"
    link = stage / "node_modules" / "@waypoint" / "web-core"
    assert link.resolve() == stage / "packages" / "web-core"
    hold.unlink()
    thread.join(timeout=30)


def test_links_a_build_makes_still_resolve_after_the_swap(
    running: Checkout,
) -> None:
    running.write("node_modules/external/index.js", "external")
    running.write("frontend/src/page.ts", "frontend 2\n")
    running.guard.stand_in(
        "npm",
        'case "$2" in build) mkdir -p .next/node_modules && : > .next/BUILD_ID\n'
        "  ln -s ../../../../node_modules/external .next/node_modules/external ;;\n"
        f'*) exec "{sys.executable}" -m http.server "$PORT" --bind 127.0.0.1 ;; esac',
    )

    assert running.stack.restart("frontend", _quiet).ok

    link = running.home / "frontend" / ".next" / "node_modules" / "external"
    assert (link / "index.js").read_text() == "external"


def test_a_crashed_operation_is_not_reported(running: Checkout) -> None:
    held = running.stack.begin("restart", "all")
    held.phase("building frontend")
    assert "operation: restart all: building frontend" in _lines(running.stack)

    # What the kernel does to the lock of a process that dies.
    held._lock.close()

    assert operation.current_record() is None
    assert not any(line.startswith("operation:") for line in _lines(running.stack))


def test_an_app_that_cannot_be_copied_leaves_the_others_to_start(
    running: Checkout,
) -> None:
    running.stack.stop(_quiet)
    for app in _APPS:
        running.write(f"{app}/src/page.ts", f"{app} 2\n")
    for name in ("pipe", "other-pipe"):
        os.mkfifo(running.home / "frontend-v2" / "src" / name)

    result = running.stack.start(_quiet)

    assert result.ok is False
    assert "cannot prepare frontend-preview build: " in result.message
    assert "is a named pipe (and 1 more)" in result.message
    assert running.healthy() == ["backend", "frontend"]
    assert running.read("frontend/.next/built") == "frontend 2\n"


def test_a_folder_that_is_not_a_venv_is_never_replaced(
    running: Checkout, tmp_path: Path
) -> None:
    folder = tmp_path / "prefix"
    folder.mkdir()
    (folder / "keep").write_text("mine")
    running.stack.stop(_quiet)
    running.stack = running.make_stack(
        child_env={**os.environ, "UV_PROJECT_ENVIRONMENT": str(folder)}
    )
    running.guard.take()
    lines: list[str] = []

    result = running.stack.start(lambda _stream, line: lines.append(line), "backend")

    assert result.ok, result.message
    assert (folder / "keep").read_text() == "mine"
    assert running.calls("uv venv", "uv sync") == []
    assert any("not a venv that can be swapped out" in line for line in lines)


def test_a_mounted_env_is_never_replaced(
    running: Checkout, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = running.home / "backend" / ".venv"
    is_mount = Path.is_mount
    monkeypatch.setattr(Path, "is_mount", lambda path: path == env or is_mount(path))
    running.update()

    result = running.stack.restart("backend", _quiet)

    assert result.ok, result.message
    assert (env / "synced").read_text() == "lock 1"
    assert running.calls("uv venv", "uv sync --compile") == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes anywhere")
def test_an_env_in_a_folder_that_cannot_be_written_is_left_to_uv(
    running: Checkout, tmp_path: Path
) -> None:
    parent = tmp_path / "opt"
    env = parent / "venv"
    env.mkdir(parents=True)
    (env / "pyvenv.cfg").touch()
    running.stack.stop(_quiet)
    running.stack = running.make_stack(
        child_env={**os.environ, "UV_PROJECT_ENVIRONMENT": str(env)}
    )
    running.guard.take()
    lines: list[str] = []
    parent.chmod(0o555)

    try:
        result = running.stack.start(
            lambda _stream, line: lines.append(line), "backend"
        )
    finally:
        parent.chmod(0o755)

    assert result.ok, result.message
    assert running.calls("uv venv", "uv sync") == []
    assert any("not a venv that can be swapped out" in line for line in lines)


def test_a_linked_env_is_replaced_where_it_points(
    running: Checkout, tmp_path: Path
) -> None:
    link = running.home / "backend" / ".venv"
    target = tmp_path / "disk" / "venv"
    target.parent.mkdir()
    link.rename(target)
    link.symlink_to(target)
    running.update()

    result = running.stack.restart("all", _quiet)

    assert result.ok, result.message
    assert link.is_symlink() and link.resolve() == target
    assert (target / "synced").read_text() == "lock 2"
    assert wait_until(
        lambda: list(target.parent.iterdir()) == [target], timeout=_DELETE_TIMEOUT
    )


def test_only_an_operations_own_folders_are_swept(running: Checkout) -> None:
    home = running.home
    kept = [home / "backend" / ".venv-old-backup", home / ".waypoint-stage-notes"]
    swept = [
        home / "backend" / ".venv-next-1700000000-0a1b2c",
        home / ".waypoint-stage-1700000000-0a1b2c-0",
    ]
    for folder in (*kept, *swept):
        folder.mkdir()

    assert running.stack.start(_quiet).ok

    assert wait_until(
        lambda: not any(folder.exists() for folder in swept), timeout=_DELETE_TIMEOUT
    )
    assert all(folder.exists() for folder in kept)


@pytest.mark.parametrize("name", ["frontend/src/page.ts", "package-lock.json"])
def test_an_input_dated_ahead_of_the_clock_is_not_an_edit(
    running: Checkout, name: str
) -> None:
    running.write(name, "changed\n")
    later = time.time() + 3600
    os.utime(running.home / name, (later, later))

    result = running.stack.restart("all", _quiet)

    assert result.ok, result.message


def test_a_switch_finishes_when_its_output_cannot_be_written(
    running: Checkout,
) -> None:
    running.update()
    gone: list[str] = []

    def log(_stream: str, line: str) -> None:
        if line.startswith("stopping "):
            gone.append(line)
        if gone:
            raise OSError("the terminal is gone")

    result = running.stack.restart("all", log)

    assert result.ok, result.message
    assert gone
    assert len(running.healthy()) == 3


def test_a_start_does_not_build_the_app_a_sibling_serves(running: Checkout) -> None:
    running.stack.frontend_preview.stop(_quiet)
    # The configured apps change places while the primary keeps serving v1.
    running.stack = running.make_stack(frontend_variant="v2")
    running.guard.take()

    result = running.stack.start(_quiet)

    assert result.ok is False and "already serving v1" in result.message
    assert running.calls("npm run build") == []


def test_a_stop_during_the_swap_waits_for_it(
    running: Checkout, monkeypatch: pytest.MonkeyPatch
) -> None:
    running.update()
    rename = Path.rename
    inside, release = threading.Event(), threading.Event()

    def paused(path: Path, target: Path) -> Path:
        if path.name == ".venv" and not inside.is_set():
            inside.set()
            release.wait(10)
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", paused)
    restart, _ = running.in_thread(lambda: running.stack.restart("all", _quiet))
    assert inside.wait(30)
    stop, _ = running.in_thread(lambda: running.stack.stop(_quiet))
    # Long enough for a stop that does not wait to have come and gone.
    stop.join(timeout=1.5)
    assert stop.is_alive()
    release.set()
    stop.join(timeout=30)
    restart.join(timeout=30)

    assert not any(running.pids().values()), running.pids()


def test_a_stop_during_the_health_wait_ends_it(running: Checkout) -> None:
    running.flag("late-backend")
    thread, results = running.in_thread(lambda: running.stack.restart("all", _quiet))
    running.reached("uv run")
    assert wait_until(lambda: running.pids()["backend"] is not None)

    assert running.stack.stop(_quiet, "frontend").ok
    # Far short of the deadline, which the backend would otherwise be given.
    thread.join(timeout=15)

    assert results[0].message == "cancelled by stop frontend"
    assert running.stack.backend.running


def test_an_interrupt_during_the_health_wait_ends_it(running: Checkout) -> None:
    running.flag("late-backend")
    main = threading.main_thread().ident
    assert main is not None

    def waiting() -> bool:
        record = operation.current_record()
        return record is not None and record.phase.startswith("waiting for")

    def interrupt() -> None:
        if wait_until(waiting, timeout=30):
            signal.pthread_kill(main, signal.SIGINT)

    interrupter = threading.Thread(target=interrupt, daemon=True)
    interrupter.start()
    started = time.monotonic()
    with pytest.raises(KeyboardInterrupt):
        running.stack.restart("all", _quiet)
    interrupter.join()

    # Far short of the deadline, which the backend would otherwise be given.
    assert time.monotonic() - started < 30
    assert "operation: restart all failed: interrupted" in _lines(running.stack)
    assert running.stack.backend.running


def test_a_link_into_the_stage_resolves_after_the_swap(running: Checkout) -> None:
    running.write("package-lock.json", "lock 2")
    running.stand_in(
        "npm",
        _NPM,
        first='if [ "$1" = ci ]; then\n'
        "  mkdir -p node_modules/external && echo ok > node_modules/external/index\n"
        "fi\n"
        'if [ "$1 $2" = "run build" ]; then\n'
        '  mkdir -p .next && ln -s "$(cd ../node_modules/external && pwd)" .next/ext\n'
        "fi\n",
    )

    result = running.stack.restart("frontend", _quiet)

    assert result.ok, result.message
    assert running.swept()
    assert running.read("frontend/.next/ext/index") == "ok\n"


def test_a_staged_build_gets_the_port_and_the_apps_own_packages(
    running: Checkout,
) -> None:
    running.stand_in(
        "npm",
        _NPM,
        first='if [ "$1 $2" = "run build" ]; then\n'
        '  echo "$NEXT_PUBLIC_BACKEND_PORT" > "$ctl/port-$(basename "$PWD")"\n'
        '  cp node_modules/nested "$ctl/nested-$(basename "$PWD")" 2>/dev/null\n'
        "fi\n",
    )
    for app in _APPS:
        running.write(f"{app}/src/page.ts", f"{app} 2\n")

    assert running.stack.restart("frontend", _quiet).ok

    port = running.stack.config.backend_port
    assert (running.ctl / "port-frontend").read_text() == f"{port}\n"
    assert (running.ctl / "nested-frontend-v2").read_text() == "lock 1"


def test_a_stop_of_a_service_outside_the_operation_cancels_nothing(
    running: Checkout,
) -> None:
    running.update()
    hold = running.flag("hold-npm-ci")
    thread, results = running.in_thread(
        lambda: running.stack.restart("frontend", _quiet)
    )
    running.reached("npm ci")

    assert running.stack.stop(_quiet, "backend").ok
    hold.unlink()
    thread.join(timeout=30)

    assert results[0].ok, results[0].message


def test_a_full_stop_clears_an_earlier_failure(running: Checkout) -> None:
    running.update()
    running.flag("fail-npm-ci")
    assert not running.stack.restart("all", _quiet).ok
    assert any(line.startswith("operation:") for line in _lines(running.stack))

    assert running.stack.stop(_quiet).ok

    assert not any(line.startswith("operation:") for line in _lines(running.stack))


def test_an_apps_own_standalone_install_is_removed(running: Checkout) -> None:
    running.write("frontend/node_modules/.package-lock.json", "{}")

    assert running.stack.restart("frontend", _quiet).ok

    assert not (running.home / "frontend" / "node_modules").exists()


def test_an_error_without_a_message_is_still_a_failure(
    running: Checkout, monkeypatch: pytest.MonkeyPatch
) -> None:
    running.update()

    def broken(_artifacts: object) -> None:
        raise KeyError

    monkeypatch.setattr(staging, "swap", broken)

    with pytest.raises(KeyError):
        running.stack.restart("all", _quiet)

    assert "operation: restart all failed: KeyError" in _lines(running.stack)


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGHUP])
def test_a_termination_unwinds_a_command_as_an_interrupt_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, signum: int
) -> None:
    if signal.getsignal(signum) != signal.SIG_DFL:
        pytest.skip("the signal does not have its default action here")
    home = tmp_path / "repo"
    for name in ("backend", "frontend", "scripts"):
        (home / name).mkdir(parents=True)

    def terminated(*_args: object) -> None:
        handler = signal.getsignal(signum)
        # Without one, the signal itself would end the test run.
        assert callable(handler), "the signal keeps its default action"
        handler(signum, None)

    monkeypatch.setattr(commands, "run_action", terminated)

    with pytest.raises(KeyboardInterrupt):
        cli._run_in_process(home, "restart", [])

    assert signal.getsignal(signum) == signal.SIG_DFL


def test_the_deleter_gets_past_files_another_deleter_took(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The sweep of the next operation can meet a deleter still at work.
    folders = [tmp_path / "old-env", tmp_path / "old-stage"]
    for folder in folders:
        (folder / "lib").mkdir(parents=True)
        (folder / "lib" / "module").write_text("")
        (folder / ".gitignore").write_text("*\n")
        (folder / "pyvenv.cfg").write_text("")
    scandir = os.scandir

    def taken_after_listing(path: str | int = ".") -> object:
        if not isinstance(path, str):
            return scandir(path)
        entries = list(scandir(path))
        for entry in entries:
            if entry.name == "pyvenv.cfg":
                os.unlink(entry.path)
        return entries

    monkeypatch.setattr(os, "scandir", taken_after_listing)
    monkeypatch.setattr(sys, "argv", ["-c", *map(str, folders)])

    exec(staging._DELETE_SCRIPT, {})

    assert not any(folder.exists() for folder in folders)


def test_a_folder_that_cannot_be_emptied_stays_ignored_by_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "old-env"
    (folder / "lib").mkdir(parents=True)
    (folder / ".gitignore").write_text("*\n")
    monkeypatch.setattr(shutil, "rmtree", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(sys, "argv", ["-c", str(folder)])

    exec(staging._DELETE_SCRIPT, {})

    assert (folder / ".gitignore").exists()
