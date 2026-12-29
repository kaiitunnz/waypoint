"""A start or restart prepared beside the running version, against stand-in tools.

The stand-in `uv` and `npm` install and build for real into whatever folder they
are pointed at, and serve HTTP, so the stack runs its own processes end to end.
"""

import json
import os
import shutil
import signal
import socket
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from process_helpers import wait_until
from service_guard import ServiceGuard

from waypointctl import operation, staging
from waypointctl.config import StackConfig
from waypointctl.process import read_pid_file
from waypointctl.services import ServiceResult
from waypointctl.stack import WaypointStack

_HOLD = 'i=0; while [ -e "$ctl/hold-$step" ] && [ $i -lt 600 ]; do sleep 0.05; i=$((i+1)); done'

_UV = """\
ctl="@CTL@"
step="uv-$1"; [ "$2" = --check ] && step="uv-check"
@HOLD@
[ -e "$ctl/fail-$step" ] && exit 3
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
[ -e "$ctl/fail-$step" ] && exit 3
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

_APPS = ("frontend", "frontend-v2")
_LIVE = (
    "backend/.venv",
    "node_modules",
    "frontend-v2/node_modules",
    "frontend/.next",
    "frontend-v2/.next",
)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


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
            guard.stand_in(
                name,
                body.replace("@HOLD@", _HOLD)
                .replace("@CTL@", str(self.ctl))
                .replace("@PYTHON@", sys.executable),
            )
        self.stack = self.make_stack()

    def make_stack(self, **overrides: object) -> WaypointStack:
        settings: dict[str, object] = dict(
            home=self.home,
            state_dir=Path(os.environ["WAYPOINTCTL_STATE_DIR"]),
            backend_host="127.0.0.1",
            backend_port=_free_port(),
            backend_config=self.home / "backend" / "waypoint.yaml",
            backend_data_dir=self.ctl / "data",
            frontend_host="127.0.0.1",
            frontend_port=_free_port(),
            frontend_preview_port=_free_port(),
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
    result = checkout.stack.start(_quiet)
    assert result.ok, result.message
    # Its stage is deleted in the background; a test must not find it.
    assert wait_until(lambda: not checkout.leftovers())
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
    assert wait_until(lambda: not checkout.leftovers())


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
    assert wait_until(lambda: not running.leftovers())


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
    assert wait_until(lambda: not running.leftovers())


@pytest.mark.parametrize(
    ("step", "names_backend_alone"), [("npm-build-frontend", True), ("uv-sync", False)]
)
def test_a_page_that_fails_names_the_way_to_deploy_the_backend(
    running: Checkout, step: str, names_backend_alone: bool
) -> None:
    running.update()
    running.flag(f"fail-{step}")

    result = running.stack.restart("all", _quiet)

    assert ("waypointctl restart backend" in result.message) is names_backend_alone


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


def test_a_build_starts_from_the_last_builds_state(running: Checkout) -> None:
    # What `next build` in the app's own folder would find there.
    running.write("frontend/.next/cache/.tsbuildinfo", "checked")
    running.write("frontend/.next/cache/turbopack/entry", "compiled")
    running.write("frontend/src/page.ts", "frontend 2\n")

    result = running.stack.restart("frontend", _quiet)

    # The stand-in build leaves its cache alone, so what the stage was given is
    # what the swap made live.
    assert result.ok, result.message
    assert running.read("frontend/.next/built") == "frontend 2\n"
    assert running.read("frontend/.next/cache/.tsbuildinfo") == "checked"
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

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", crashing)
        patch.setattr(staging, "discard", lambda _paths: None)
        try:
            running.stack.restart("all", _quiet)
        except _Crash:
            pass
        else:
            assert renames >= len(done)

    result = running.stack.start(_quiet)

    assert result.ok, result.message
    assert running.read("backend/.venv/synced") == "lock 2"
    assert running.read("node_modules/installed") == "lock 2"
    assert running.read("frontend-v2/node_modules/nested") == "lock 2"
    for app in _APPS:
        assert running.read(f"{app}/.next/built") == f"{app} 2\n"
    assert len(running.healthy()) == 3
    assert wait_until(lambda: not running.leftovers())


def test_an_interrupt_during_the_swap_is_held_until_it_is_done(
    running: Checkout, monkeypatch: pytest.MonkeyPatch
) -> None:
    running.update()
    rename = Path.rename
    sent: list[bool] = []

    def interrupted(path: Path, target: Path) -> Path:
        if path.name == ".venv" and not sent:
            sent.append(True)
            signal.raise_signal(signal.SIGINT)
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", interrupted)

    with pytest.raises(KeyboardInterrupt):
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


@pytest.mark.parametrize("held", ["uv-sync", "npm-ci", "npm-build-frontend"])
def test_a_stop_during_preparation_cancels_the_operation(
    running: Checkout, held: str
) -> None:
    before, pids = running.live_files(), running.pids()
    running.update()
    running.flag(f"hold-{held}")
    thread, results = running.in_thread(lambda: running.stack.restart("all", _quiet))
    command = held.replace("npm-build-frontend", "npm run build").replace("-", " ")
    running.reached(command)

    assert running.stack.stop(_quiet, "frontend-preview").ok
    thread.join(timeout=30)

    assert results[0].ok is False
    assert results[0].message == "cancelled by stop frontend-preview"
    assert running.live_files() == before
    assert running.pids() == {**pids, "frontend-preview": None}
    assert running.healthy() == ["backend", "frontend"]
    assert any("cancelled by" in line for line in _lines(running.stack))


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


def test_a_start_follows_a_stop_that_cancelled_a_restart(running: Checkout) -> None:
    running.update()
    running.flag("hold-npm-ci")
    thread, _ = running.in_thread(lambda: running.stack.restart("all", _quiet))
    running.reached("npm ci")
    running.stack.stop(_quiet)
    (running.ctl / "hold-npm-ci").unlink()

    result = running.stack.start(_quiet)

    assert result.ok, result.message
    thread.join(timeout=30)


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
