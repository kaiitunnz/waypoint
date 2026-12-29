"""Prepare what a start needs beside the running version, then swap it in.

Packages are installed and apps built in folders named for one operation, so the
services keep running from the live folders until renames put the new ones in
their place. A folder left by an operation that did not finish is never reused.
"""

import contextlib
import errno
import functools
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

from waypointctl import frontend_build, frontend_install
from waypointctl.config import StackConfig
from waypointctl.procgroup import popen_logged, terminate_group
from waypointctl.services import LogFn, emit_recent_log
from waypointctl.workspace import (
    APP_DIRS,
    ROOT_LOCKFILE,
    FrontendVariant,
    workspace_dirs,
)

STAGE_PREFIX = ".waypoint-stage-"
# The token in the name of every folder one operation makes.
_TOKEN = r"\d+-[0-9a-f]{6}"
_ROOT_FILES = ("package.json", ROOT_LOCKFILE, ".npmrc")
# What a build takes from the last one in `.next/cache`: the type check's
# incremental state and the keys built into pages. Turbopack's cache there is
# tied to the folder it was built in, which is new every time.
_BUILD_STATE = (".tsbuildinfo", ".rscinfo", ".previewinfo")
# Passes `prepare` makes over a checkout that keeps changing.
_ATTEMPTS = 3
# How often a running command checks for cancellation.
_POLL_SECONDS = 0.2
# Two of these can meet on one folder, so what is already gone is not an error.
# The folder's own `.gitignore` goes last, and only once the rest has, so git
# never sees a folder that is half deleted.
_DELETE_SCRIPT = """\
import contextlib, os, shutil, sys
for path in sys.argv[1:]:
    with contextlib.suppress(OSError):
        if os.path.islink(path):
            os.unlink(path)
            continue
        for entry in list(os.scandir(path)):
            if entry.name == ".gitignore":
                continue
            with contextlib.suppress(OSError):
                if entry.is_dir(follow_symlinks=False):
                    shutil.rmtree(entry.path, ignore_errors=True)
                else:
                    os.unlink(entry.path)
        if os.listdir(path) in ([], [".gitignore"]):
            shutil.rmtree(path, ignore_errors=True)
"""


class Cancelled(Exception):
    """The operation was asked to end while it prepared."""


class _CheckoutChanged(OSError):
    """A file went away while it was copied."""


class Runner:
    """Runs preparation commands, ending them when the operation is cancelled."""

    def __init__(self, cancelled: Callable[[], object]) -> None:
        self._cancelled = cancelled
        self._aborted = threading.Event()

    def check(self) -> None:
        if self._aborted.is_set() or self._cancelled():
            raise Cancelled

    def abort(self) -> None:
        """End every command, from whichever thread runs it."""
        self._aborted.set()

    def run(
        self, argv: list[str], *, cwd: Path, env: dict[str, str], log_path: Path
    ) -> int:
        self.check()
        proc = popen_logged(argv, cwd=cwd, env=env, log_path=log_path)
        try:
            while True:
                try:
                    return proc.wait(timeout=_POLL_SECONDS)
                except subprocess.TimeoutExpired:
                    self.check()
        finally:
            if proc.poll() is None:
                terminate_group(proc.pid)


class Swap(NamedTuple):
    """One folder to replace."""

    # The folder the services run from.
    live: Path
    # The prepared folder. Where there is none, or it does not exist, the live one
    # is only moved away.
    staged: Path | None
    # Where the replaced folder goes.
    old: Path


class Stage:
    """The folders one operation prepares in, all named for it."""

    def __init__(self, config: StackConfig) -> None:
        self.home = config.home
        self.token = f"{int(time.time())}-{secrets.token_hex(3)}"
        self.env = backend_env_dir(config)
        self.env_next = self.env.with_name(f"{self.env.name}-next-{self.token}")
        self.env_old = self.env.with_name(f"{self.env.name}-old-{self.token}")
        # The workspace copy in use, None until something is prepared in one.
        self.root: Path | None = None
        self._roots: list[Path] = []
        self._replaced = 0
        # Folders a failed swap needs left alone.
        self._kept: set[Path] = set()

    def new_root(self) -> Path:
        root = self.home / f"{STAGE_PREFIX}{self.token}-{len(self._roots)}"
        root.mkdir()
        # Ignored by git whatever the checked-out revision ignores.
        (root / ".gitignore").write_text("*\n", encoding="utf-8")
        self._roots.append(root)
        self.root = root
        return root

    def old_path(self) -> Path:
        assert self.root is not None
        self._replaced += 1
        return self.root / "old" / str(self._replaced)

    def folders(self) -> list[Path]:
        """Every folder this operation may have made and is to delete."""
        folders = [*self._roots, self.env_next, self.env_old]
        return [folder for folder in folders if folder not in self._kept]

    def keep(self, stranded: Sequence[Path]) -> list[Path]:
        """Spare the folders holding ``stranded`` from every sweep; returns them."""
        holders = {f for p in stranded for f in self.folders() if p.is_relative_to(f)}
        self._kept |= holders
        kept = []
        for folder in holders:
            # A name no later sweep takes for a stage.
            renamed = folder.with_name(f"{folder.name}-kept")
            try:
                folder.rename(renamed)
            except OSError:
                renamed = folder
            kept.append(renamed)
        return kept


def backend_env_dir(config: StackConfig) -> Path:
    backend = config.home / "backend"
    raw = config.child_env.get("UV_PROJECT_ENVIRONMENT")
    env = backend / Path(raw) if raw else backend / ".venv"
    # What a link names is what gets replaced, so the link stays.
    return env.resolve() if env.is_symlink() else env


@contextlib.contextmanager
def open_stage(config: StackConfig) -> Iterator[Stage]:
    """A stage for one operation, deleted on exit along with earlier ones.

    Only the operation lock's holder may open one.
    """
    stage = Stage(config)
    earlier = _leftovers(config)
    try:
        yield stage
    finally:
        # Last, so deleting does not compete for the disk with the preparation
        # or the start.
        discard([*earlier, *stage.folders()])


def _leftovers(config: StackConfig) -> list[Path]:
    env = backend_env_dir(config)
    return [
        *_named(config.home, rf"{re.escape(STAGE_PREFIX)}{_TOKEN}-\d+"),
        *_named(env.parent, rf"{re.escape(env.name)}-(next|old)-{_TOKEN}"),
    ]


def _named(folder: Path, pattern: str) -> list[Path]:
    try:
        return [p for p in folder.iterdir() if re.fullmatch(pattern, p.name)]
    except OSError:
        return []


def discard(paths: Sequence[Path]) -> None:
    """Delete ``paths`` in a process of its own, which the caller does not wait for."""
    doomed = [str(path) for path in paths if path.exists() or path.is_symlink()]
    if not doomed:
        return
    subprocess.Popen(
        [sys.executable, "-I", "-c", _DELETE_SCRIPT, *doomed],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


class Artifact:
    """Something a service needs made before it can start on the checkout."""

    # Identifies the artifact, however many services need it.
    key: str

    def __init__(self, config: StackConfig, stage: Stage, log_path: Path) -> None:
        self.config = config
        self.stage = stage
        # The log of the service that needs it, which the commands write to.
        self.log_path = log_path

    def is_stale(self, runner: Runner) -> bool:
        """Whether the prepared copy, or else the live one, is behind the checkout."""
        raise NotImplementedError

    def swaps(self) -> list[Swap]:
        raise NotImplementedError


class Install(Artifact):
    # What `status` says while it installs.
    phase: str

    def skip_message(self) -> str:
        """What to log when nothing is installed."""
        raise NotImplementedError

    def install(self, runner: Runner, log: LogFn) -> str | None:
        """Install into the stage; returns why it failed."""
        raise NotImplementedError


class BackendPackages(Install):
    key = "backend packages"
    phase = "installing backend packages"

    @property
    def replaceable(self) -> bool:
        """Whether the live env can be swapped out: a venv or not there yet, not a
        mount, in a folder that can be written.

        Anything else is left where it is for `uv run` to sync.
        """
        env = self.stage.env
        # A swap renames folders beside it.
        if env.is_mount() or (
            env.parent.is_dir() and not os.access(env.parent, os.W_OK)
        ):
            return False
        return not env.exists() or (env / "pyvenv.cfg").is_file()

    def skip_message(self) -> str:
        if self.replaceable:
            return "backend dependencies up to date"
        return (
            f"{self.stage.env} is not a venv that can be swapped out; "
            "`uv run` syncs it as the backend starts"
        )

    def is_stale(self, runner: Runner) -> bool:
        if not self.replaceable:
            return False
        env = self.stage.env_next
        if not env.exists():
            env = self.stage.env
        if not (env / "pyvenv.cfg").is_file():
            return True
        # Extra packages installed by hand are no reason to replace the env.
        return (
            self._uv(
                runner, ["sync", "--check", "--inexact"], env, output=Path(os.devnull)
            )
            != 0
        )

    def install(self, runner: Runner, log: LogFn) -> str | None:
        log("stdout", "installing backend dependencies")
        env = self.stage.env_next
        rc = 0
        if not env.exists():
            rc = self._uv(runner, ["venv", "--relocatable", str(env)], env)
        # Not --frozen, so a changed project is locked here, as `uv run` would.
        # Compiling bytecode here keeps it out of the start's health deadline.
        rc = rc or self._uv(runner, ["sync", "--compile-bytecode"], env)
        return f"backend dependency install exited with {rc}" if rc else None

    def swaps(self) -> list[Swap]:
        if not self.stage.env_next.exists():
            return []
        return [Swap(self.stage.env, self.stage.env_next, self.stage.env_old / "env")]

    def _uv(
        self, runner: Runner, args: list[str], env: Path, output: Path | None = None
    ) -> int:
        return runner.run(
            ["uv", *args],
            cwd=self.config.home / "backend",
            env=dict(
                self.config.child_env,
                UV_CACHE_DIR=str(self.config.uv_cache_dir),
                UV_PROJECT_ENVIRONMENT=str(env),
            ),
            log_path=output or self.log_path,
        )


class FrontendPackages(Install):
    key = "frontend packages"
    phase = "installing frontend packages"

    def __init__(self, config: StackConfig, stage: Stage, log_path: Path) -> None:
        super().__init__(config, stage, log_path)
        # When the staged install's manifests were copied; None until one succeeds.
        self.installed_at: float | None = None

    def skip_message(self) -> str:
        return "frontend dependencies up to date"

    def is_stale(self, runner: Runner) -> bool:
        if self.installed_at is None or self.stage.root is None:
            return frontend_install.needs_install(self.config.home)
        return frontend_install.manifests_newer(
            self.config.home, self.installed_at, until=_stamp(self.stage.root)
        )

    def install(self, runner: Runner, log: LogFn) -> str | None:
        log("stdout", "installing frontend dependencies")
        self.installed_at = None
        root = self.stage.new_root()
        stamp = _stamp(root)
        _copy_workspace(self.config.home, root, workspace_dirs(self.config.home))
        rc = runner.run(
            frontend_install.install_command(root),
            cwd=root,
            env=self.config.child_env,
            log_path=self.log_path,
        )
        if rc:
            return f"frontend dependency install exited with {rc}"
        marker = root / "node_modules" / ".package-lock.json"
        if marker.exists():
            os.utime(marker, (stamp, stamp))
        self.installed_at = stamp
        return None

    def swaps(self) -> list[Swap]:
        root = self.stage.root
        if self.installed_at is None or root is None:
            return []
        live = self.config.home / "node_modules"
        # The root's goes aside first and comes back last, so that a swap cut
        # short leaves it missing and the next start installs again. Every
        # workspace's is swapped too, removing a standalone install in an app.
        return [
            Swap(live, None, self.stage.old_path()),
            *(
                Swap(
                    self.config.home / name / "node_modules",
                    root / name / "node_modules",
                    self.stage.old_path(),
                )
                for name in workspace_dirs(self.config.home)
            ),
            Swap(live, root / "node_modules", self.stage.old_path()),
        ]


class AppBuild(Artifact):
    def __init__(
        self,
        config: StackConfig,
        stage: Stage,
        log_path: Path,
        *,
        packages: FrontendPackages,
        name: str,
        variant: FrontendVariant,
        port: int,
    ) -> None:
        super().__init__(config, stage, log_path)
        self.key = f"{name} build"
        self.name = name
        self.app_dir = APP_DIRS[variant]
        self.variant: FrontendVariant = variant
        self.port = port
        self.packages = packages
        # The stage root holding this operation's build.
        self._built_in: Path | None = None

    @property
    def _staged(self) -> Path | None:
        if self.stage.root is None or self._built_in != self.stage.root:
            return None
        return self.stage.root / self.app_dir / ".next"

    def is_stale(self, runner: Runner) -> bool:
        staged = self._staged
        # Newly installed packages need a new build, however fresh the live one is.
        if staged is None and self.packages.installed_at is not None:
            return True
        until = None
        if staged is not None and self.stage.root is not None:
            until = _stamp(self.stage.root)
        return not frontend_build.is_fresh(
            self.config.home,
            self.variant,
            backend_port=self.config.backend_port,
            force=staged is None and self.config.force_frontend_build,
            next_dir=staged,
            until=until,
        )

    def build(
        self, runner: Runner, log: LogFn, *, stamp: float, head: str | None
    ) -> str | None:
        """Build the app's staged copy, taken at ``stamp`` and ``head``."""
        root = self.stage.root
        assert root is not None
        log("stdout", f"building {self.name}")
        rc = runner.run(
            ["npm", "run", "build"],
            cwd=root / self.app_dir,
            env=dict(
                self.config.child_env,
                PORT=str(self.port),
                NEXT_PUBLIC_BACKEND_PORT=str(self.config.backend_port),
            ),
            log_path=self.log_path,
        )
        if rc:
            return f"{self.name} build exited with {rc}"
        next_dir = root / self.app_dir / ".next"
        marker = next_dir / "BUILD_ID"
        if not marker.exists():
            return f"{self.name} build wrote no {self.app_dir}/.next/BUILD_ID"
        _repoint_links(next_dir, root, self.config.home)
        frontend_build.record_build(
            next_dir, backend_port=self.config.backend_port, head=head
        )
        # An input edited after it was copied counts as newer than this build.
        os.utime(marker, (stamp, stamp))
        self._built_in = root
        return None

    def swaps(self) -> list[Swap]:
        staged = self._staged
        if staged is None:
            return []
        return [
            Swap(
                self.config.home / self.app_dir / ".next",
                staged,
                self.stage.old_path(),
            )
        ]


def prepare(
    artifacts: Sequence[Artifact],
    runner: Runner,
    report: Callable[[str], None],
    log: LogFn,
) -> dict[str, str]:
    """Prepare whatever is stale among ``artifacts``; returns why each one failed.

    Passes repeat until one finds nothing stale, so a checkout that changed while a
    command ran is prepared again. What is still stale after ``_ATTEMPTS`` fails.
    """
    installs = [a for a in artifacts if isinstance(a, Install)]
    builds = [a for a in artifacts if isinstance(a, AppBuild)]
    failed: dict[str, str] = {}
    for attempt in range(_ATTEMPTS):
        prepared = False
        again = attempt < _ATTEMPTS - 1
        for install in installs:
            if install.key in failed:
                continue
            with _recording(failed, install, again=again):
                if not install.is_stale(runner):
                    if attempt == 0:
                        log("stdout", install.skip_message())
                    continue
                prepared = True
                report(install.phase)
                if error := install.install(runner, log):
                    failed[install.key] = error
                    emit_recent_log(install.log_path, log)

        stale: list[AppBuild] = []
        fail_builds_of_failed_packages(artifacts, failed)
        for build in builds:
            if build.key in failed:
                continue
            with _recording(failed, build):
                # An install that lost a file, or is behind again, comes first.
                if build.packages.is_stale(runner):
                    prepared = True
                    continue
                if build.is_stale(runner):
                    stale.append(build)
                elif attempt == 0:
                    log("stdout", f"{build.name} build up to date, skipping rebuild")
        if stale:
            prepared = True
            report(f"building {', '.join(build.name for build in stale)}")
            with _recording(failed, *stale, again=again):
                failed.update(_build(stale, runner, log, again=again))

        if not prepared:
            return failed

    for artifact in artifacts:
        if artifact.key in failed:
            continue
        with _recording(failed, artifact):
            if artifact.is_stale(runner):
                failed[artifact.key] = (
                    f"{artifact.key} still out of date after {_ATTEMPTS} attempts; "
                    "the checkout may be changing"
                )
    fail_builds_of_failed_packages(artifacts, failed)
    return failed


def fail_builds_of_failed_packages(
    artifacts: Sequence[Artifact], failed: dict[str, str]
) -> None:
    """Fail every build whose packages failed: it is not used without them."""
    for artifact in artifacts:
        if isinstance(artifact, AppBuild) and (
            why := failed.get(artifact.packages.key)
        ):
            failed.setdefault(artifact.key, why)


@contextlib.contextmanager
def _recording(
    failed: dict[str, str], *artifacts: Artifact, again: bool = False
) -> Iterator[None]:
    """Record an error raised while making ``artifacts`` as why each failed.

    A missing tool then fails only what needed it. With ``again``, a file that
    went away mid-copy records nothing, and the next pass prepares them afresh.
    """
    try:
        yield
    except (OSError, ValueError) as exc:
        if again and isinstance(exc, _CheckoutChanged):
            return
        for artifact in artifacts:
            message = f"cannot prepare {artifact.key}: {_reason(exc)}"
            failed.setdefault(artifact.key, message)


def _reason(error: Exception) -> str:
    # A copy lists every file it could not take, and one says what is wrong.
    if isinstance(error, shutil.Error) and isinstance(error.args[0], list):
        (_, _, why), *others = error.args[0]
        return f"{why} (and {len(others)} more)" if others else str(why)
    return str(error)


def swap(artifacts: Sequence[Artifact]) -> str | None:
    """Put the prepared folders in place; returns why they were put back."""
    # Takes each rename back, returning the old folder where it cannot.
    undo: list[Callable[[], Path | None]] = []
    try:
        for artifact in artifacts:
            for live, staged, old in artifact.swaps():
                if live.exists() or live.is_symlink():
                    old.parent.mkdir(exist_ok=True)
                    live.rename(old)
                    undo.append(functools.partial(_restore, old, live))
                if staged is not None and staged.exists():
                    staged.rename(live)
                    undo.append(functools.partial(_withdraw, live, staged))
    except BaseException as exc:
        stranded = [path for step in reversed(undo) if (path := step()) is not None]
        kept = artifacts[0].stage.keep(stranded) if stranded else []
        if not isinstance(exc, OSError):
            raise
        message = f"could not swap in the new version: {exc}"
        if kept:
            where = ", ".join(map(str, kept))
            message += f"; what could not be put back is kept in {where}"
        return message
    return None


def _withdraw(live: Path, staged: Path) -> None:
    # Where this fails, putting the old folder back moves the new one aside.
    with contextlib.suppress(OSError):
        live.rename(staged)


def _restore(old: Path, live: Path) -> Path | None:
    try:
        # Another process, such as a `uv run`, can have made a folder here since.
        if os.path.lexists(live):
            live.rename(old.with_name(f"{old.name}-displaced"))
        old.rename(live)
    except OSError:
        return old
    return None


def _build(
    builds: list[AppBuild], runner: Runner, log: LogFn, *, again: bool
) -> dict[str, str]:
    stage = builds[0].stage
    home = stage.home
    packages = builds[0].packages
    root = stage.root or stage.new_root()
    stamp = _stamp(root)
    head = frontend_build.current_git_head(home)
    shared = [name for name in workspace_dirs(home) if name not in APP_DIRS.values()]
    _copy_workspace(home, root, shared)
    failed: dict[str, str] = {}
    # An app that cannot be copied leaves the other to be built.
    copied: list[AppBuild] = []
    for build in builds:
        with _recording(failed, build, again=again):
            _copy_workspace(home, root, [build.app_dir])
            _copy_build_state(home / build.app_dir, root / build.app_dir)
            copied.append(build)
    if packages.installed_at is None:
        _link_live_packages(home, root, [*shared, *(b.app_dir for b in copied)])

    with ThreadPoolExecutor(max_workers=len(builds)) as pool:
        try:
            futures = [
                pool.submit(build.build, runner, log, stamp=stamp, head=head)
                for build in copied
            ]
            for build, future in zip(copied, futures, strict=True):
                with _recording(failed, build):
                    if error := future.result():
                        failed[build.key] = error
                        emit_recent_log(build.log_path, log)
        except BaseException:
            # Leaving the pool waits for the builds, so end them first.
            runner.abort()
            raise
    return failed


def _stamp(root: Path) -> float:
    # From the filesystem's clock, which also stamps the edits compared with it.
    path = root / "stamp"
    path.touch()
    return path.stat().st_mtime


@contextlib.contextmanager
def _copying() -> Iterator[None]:
    """Raise `_CheckoutChanged` where a file to copy went away."""
    try:
        yield
    except FileNotFoundError as exc:
        raise _CheckoutChanged(str(exc)) from exc
    except shutil.Error as exc:
        # One entry for each file it could not copy.
        gone = f"[Errno {errno.ENOENT}]"
        if not all(why.startswith(gone) for _, _, why in exc.args[0]):
            raise
        raise _CheckoutChanged(_reason(exc)) from exc


@_copying()
def _copy_workspace(home: Path, root: Path, names: Sequence[str]) -> None:
    for name in _ROOT_FILES:
        if (home / name).is_file():
            shutil.copy2(home / name, root / name)
    for name in names:
        target = root / name
        if target.is_dir():
            for child in target.iterdir():
                if child.name == "node_modules":
                    continue
                if child.is_dir() and not child.is_symlink():
                    shutil.rmtree(child)
                else:
                    child.unlink()
        shutil.copytree(
            home / name,
            target,
            ignore=shutil.ignore_patterns("node_modules", ".next"),
            ignore_dangling_symlinks=True,
            dirs_exist_ok=True,
        )


@_copying()
def _copy_build_state(app: Path, staged: Path) -> None:
    for name in _BUILD_STATE:
        source = app / ".next" / "cache" / name
        if source.is_file():
            target = staged / ".next" / "cache"
            target.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target / name)


@_copying()
def _link_live_packages(home: Path, root: Path, names: Sequence[str]) -> None:
    """Resolve the staged copy's imports with the checkout's installed packages.

    Module resolution walks up from the stage into the checkout's
    ``node_modules``. The workspace's own packages resolve to their staged copies.
    """
    for name in names:
        installed = home / name / "node_modules"
        if installed.is_dir() and not (root / name / "node_modules").exists():
            (root / name / "node_modules").symlink_to(installed)
        manifest = json.loads((home / name / "package.json").read_text("utf-8"))
        if not (package := manifest.get("name")):
            continue
        link = root / "node_modules" / package
        if not link.is_symlink():
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(os.path.relpath(root / name, link.parent))


def _repoint_links(next_dir: Path, root: Path, home: Path) -> None:
    # A build's relative links are made for the stage's depth, not the app's.
    real_root = os.path.realpath(root)
    for path in next_dir.rglob("*"):
        if not path.is_symlink():
            continue
        target = Path(os.path.realpath(path))
        if target.is_relative_to(real_root):
            target = home / target.relative_to(real_root)
        final_parent = home / path.parent.relative_to(root)
        path.unlink()
        path.symlink_to(os.path.relpath(target, final_parent))
