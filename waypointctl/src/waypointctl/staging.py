"""Prepare what a start needs beside the running version, then swap it in.

Packages are installed and apps built in folders named for one operation, so the
services keep running from the live folders until renames put the new ones in
their place. A folder left by an operation that did not finish is never reused.
"""

import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

from waypointctl import frontend_build, frontend_install
from waypointctl.config import StackConfig
from waypointctl.procgroup import terminate_group
from waypointctl.workspace import (
    APP_DIRS,
    ROOT_LOCKFILE,
    FrontendVariant,
    workspace_dirs,
)

LogFn = Callable[[str, str], None]

STAGE_PREFIX = ".waypoint-stage-"
_ROOT_FILES = ("package.json", ROOT_LOCKFILE, ".npmrc")
# What a build takes from the last one in `.next/cache`: the type check's
# incremental state and the keys built into pages. Turbopack's cache there is
# tied to the folder it was built in, which is new every time.
_BUILD_STATE = (".tsbuildinfo", ".rscinfo", ".previewinfo")
# A checkout that changes while it is being prepared is prepared again.
_ATTEMPTS = 3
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
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as log_file:
            proc = subprocess.Popen(
                argv,
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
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
        return [*self._roots, self.env_next, self.env_old]


def backend_env_dir(config: StackConfig) -> Path:
    backend = config.home / "backend"
    if raw := config.child_env.get("UV_PROJECT_ENVIRONMENT"):
        return backend / Path(raw)
    return backend / ".venv"


def leftovers(config: StackConfig) -> list[Path]:
    """Folders of earlier operations. Only the operation lock's holder may ask."""
    env = backend_env_dir(config)
    return [
        *config.home.glob(f"{STAGE_PREFIX}*"),
        *env.parent.glob(f"{env.name}-next-*"),
        *env.parent.glob(f"{env.name}-old-*"),
    ]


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

    # Names the artifact, once however many services need it.
    key: str
    # What `status` says while it is made.
    phase: str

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
    up_to_date: str

    def install(self, runner: Runner, log: LogFn) -> str | None:
        """Install into the stage; returns why it failed."""
        raise NotImplementedError


class BackendPackages(Install):
    key = "backend packages"
    phase = "installing backend packages"
    up_to_date = "backend dependencies up to date"

    def is_stale(self, runner: Runner) -> bool:
        env = self.stage.env_next
        if not env.exists():
            env = self.stage.env
        if not (env / "pyvenv.cfg").is_file():
            return True
        # Extra packages installed by hand are no reason to replace the env.
        return (
            self._uv(
                runner, ["sync", "--check", "--inexact"], env, log=Path(os.devnull)
            )
            != 0
        )

    def install(self, runner: Runner, log: LogFn) -> str | None:
        log("stdout", "installing backend dependencies")
        env = self.stage.env_next
        rc = 0
        if not env.exists():
            rc = self._uv(runner, ["venv", "--relocatable", str(env)], env)
        # Not --frozen: `uv run` and the check above both lock a changed project.
        # Bytecode is compiled here rather than during the start.
        rc = rc or self._uv(runner, ["sync", "--compile-bytecode"], env)
        return f"backend dependency install exited with {rc}" if rc else None

    def swaps(self) -> list[Swap]:
        if not self.stage.env_next.exists():
            return []
        return [Swap(self.stage.env, self.stage.env_next, self.stage.env_old)]

    def _uv(
        self, runner: Runner, args: list[str], env: Path, log: Path | None = None
    ) -> int:
        return runner.run(
            ["uv", *args],
            cwd=self.config.home / "backend",
            env=dict(
                self.config.child_env,
                UV_CACHE_DIR=str(self.config.uv_cache_dir),
                UV_PROJECT_ENVIRONMENT=str(env),
            ),
            log_path=log or self.log_path,
        )


class FrontendPackages(Install):
    key = "frontend packages"
    phase = "installing frontend packages"
    up_to_date = "frontend dependencies up to date"

    def __init__(self, config: StackConfig, stage: Stage, log_path: Path) -> None:
        super().__init__(config, stage, log_path)
        # When the manifests of the staged install were copied.
        self.installed_at: float | None = None

    def is_stale(self, runner: Runner) -> bool:
        if self.installed_at is None:
            return frontend_install.needs_install(self.config.home)
        return frontend_install.manifests_newer(self.config.home, self.installed_at)

    def install(self, runner: Runner, log: LogFn) -> str | None:
        log("stdout", "installing frontend dependencies")
        self.installed_at = None
        root = self.stage.new_root()
        stamp = _stamp(root)
        _copy_workspace(self.config.home, root, workspace_dirs(self.config.home))
        rc = runner.run(
            frontend_install.install_command(root),
            cwd=root,
            env=dict(self.config.child_env),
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
        self.phase = f"building {name}"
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
        # A build made with the packages being replaced never starts on the new.
        if staged is None and self.packages.installed_at is not None:
            return True
        return not frontend_build.is_fresh(
            self.config.home,
            self.variant,
            backend_port=self.config.backend_port,
            force=staged is None and self.config.force_frontend_build,
            next_dir=staged,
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
    """Make everything stale among ``artifacts``; returns why each one failed.

    Ends with a pass that finds nothing stale, so a checkout that changed while a
    command ran is prepared again.
    """
    installs = [a for a in artifacts if isinstance(a, Install)]
    builds = [a for a in artifacts if isinstance(a, AppBuild)]
    failed: dict[str, str] = {}
    first = True
    for _ in range(_ATTEMPTS):
        prepared = False
        for install in installs:
            if install.key in failed:
                continue
            if not install.is_stale(runner):
                if first:
                    log("stdout", install.up_to_date)
                continue
            prepared = True
            report(install.phase)
            if error := install.install(runner, log):
                failed[install.key] = error

        stale: list[AppBuild] = []
        for build in builds:
            if build.packages.key in failed:
                failed[build.key] = failed[build.packages.key]
            if build.key in failed:
                continue
            if build.is_stale(runner):
                stale.append(build)
            elif first:
                log("stdout", f"{build.name} build up to date, skipping rebuild")
        if stale:
            prepared = True
            report(f"building {', '.join(build.name for build in stale)}")
            failed.update(_build(stale, runner, log))

        if not prepared:
            return failed
        first = False

    for artifact in artifacts:
        if artifact.key not in failed and artifact.is_stale(runner):
            failed[artifact.key] = (
                f"{artifact.key} still out of date after {_ATTEMPTS} attempts; "
                "the checkout may be changing"
            )
    return failed


def swap(artifacts: Sequence[Artifact]) -> str | None:
    """Put the prepared folders in place; returns why they were put back."""
    done: list[tuple[Path, Path]] = []
    try:
        for artifact in artifacts:
            for live, staged, old in artifact.swaps():
                if live.exists() or live.is_symlink():
                    old.parent.mkdir(exist_ok=True)
                    live.rename(old)
                    done.append((old, live))
                if staged is not None and staged.exists():
                    staged.rename(live)
                    done.append((live, staged))
    except BaseException as exc:
        # The folders this would otherwise leave half swapped are deleted next.
        for source, target in reversed(done):
            source.rename(target)
        if not isinstance(exc, OSError):
            raise
        return f"could not swap in the new version: {exc}"
    return None


def _build(builds: list[AppBuild], runner: Runner, log: LogFn) -> dict[str, str]:
    stage = builds[0].stage
    home = stage.home
    packages = builds[0].packages
    root = stage.root or stage.new_root()
    stamp = _stamp(root)
    head = frontend_build.current_git_head(home)
    shared = [name for name in workspace_dirs(home) if name not in APP_DIRS.values()]
    names = [*shared, *(build.app_dir for build in builds)]
    _copy_workspace(home, root, names)
    for build in builds:
        _copy_build_state(home / build.app_dir, root / build.app_dir)
    if packages.installed_at is None:
        _link_live_packages(home, root, names)

    with ThreadPoolExecutor(max_workers=len(builds)) as pool:
        futures = [
            pool.submit(build.build, runner, log, stamp=stamp, head=head)
            for build in builds
        ]
        try:
            errors = [future.result() for future in futures]
        except BaseException:
            # Leaving the pool waits for the builds, so end them first.
            runner.abort()
            raise
    return {
        build.key: error for build, error in zip(builds, errors, strict=True) if error
    }


def _stamp(root: Path) -> float:
    # From the filesystem's clock, which also stamps the edits compared with it.
    path = root / "stamp"
    path.touch()
    return path.stat().st_mtime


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


def _copy_build_state(app: Path, staged: Path) -> None:
    for name in _BUILD_STATE:
        source = app / ".next" / "cache" / name
        if source.is_file():
            target = staged / ".next" / "cache"
            target.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target / name)


def _link_live_packages(home: Path, root: Path, names: Sequence[str]) -> None:
    """Resolve the staged copy's imports with the checkout's installed packages.

    Module resolution walks up from the stage into the checkout's
    ``node_modules``. Only the workspace's own packages must resolve to their
    staged copies instead.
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
    for path in next_dir.rglob("*"):
        if not path.is_symlink():
            continue
        target = Path(os.path.realpath(path))
        if target.is_relative_to(os.path.realpath(root)):
            target = home / target.relative_to(os.path.realpath(root))
        final_parent = home / path.parent.relative_to(root)
        path.unlink()
        path.symlink_to(os.path.relpath(target, final_parent))
