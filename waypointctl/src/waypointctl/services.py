import dataclasses
import platform
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from waypointctl import frontend_install
from waypointctl.config import StackConfig
from waypointctl.health import http_ok, wait_for_http
from waypointctl.net import port_in_use
from waypointctl.paths import (
    log_file_for,
    pid_file_for,
    state_log_dir,
    state_run_dir,
    variant_file_for,
)
from waypointctl.process import (
    can_read_process_state,
    is_service_running,
    read_pid_file,
    remove_pid_file,
    running_pid,
    write_pid_file,
)
from waypointctl.procgroup import spawn_detached, terminate_group
from waypointctl.workspace import APP_DIRS, FrontendVariant, as_variant

LogFn = Callable[[str, str], None]

ServiceState = Literal["running", "stopped", "unmanaged"]
HealthState = Literal["healthy", "unhealthy"]


@dataclass(slots=True, frozen=True)
class ServiceResult:
    ok: bool
    message: str = ""


@dataclass(slots=True, frozen=True)
class ServiceStatus:
    name: str
    state: ServiceState
    pid: int | None = None
    port: int | None = None
    health: HealthState | None = None
    variant: FrontendVariant | None = None


class ManagedService:
    name: str = ""

    def __init__(self, config: StackConfig) -> None:
        self.config = config

    @property
    def pid_path(self) -> Path:
        return pid_file_for(self.name)

    @property
    def log_path(self) -> Path:
        return log_file_for(self.name)

    @property
    def running(self) -> bool:
        return running_pid(self.pid_path) is not None

    def status(self) -> ServiceStatus:
        raise NotImplementedError

    def port_taken(self) -> str | None:
        """Why the service cannot take its port, if another process holds it."""
        return None

    def launch(
        self, log: LogFn, *, keep_log_from: int | None = None
    ) -> int | ServiceResult:
        """Spawn the service on what is installed and built.

        Returns the new process id, or the result where there is nothing to wait
        for. The log is emptied, but for what follows ``keep_log_from``: where
        the preparation for this start began writing to it.
        """
        raise NotImplementedError

    def wait_ready(
        self, log: LogFn, pid: int, cancelled: Callable[[], object] = lambda: False
    ) -> ServiceResult:
        """Wait for a launched service to become healthy, leaving it running."""
        raise NotImplementedError

    def stop(self, log: LogFn) -> ServiceResult:
        if pid := running_pid(self.pid_path):
            log("stdout", f"stopping {self.name} (pid {pid})")
            terminate_group(pid)
            # A start can replace the service while its old group is still exiting.
            if read_pid_file(self.pid_path) not in (pid, None):
                return ServiceResult(ok=True)
        else:
            log("stdout", f"{self.name} already stopped")
        self._remove_state_files()
        return ServiceResult(ok=True)

    def _remove_state_files(self) -> None:
        remove_pid_file(self.pid_path)

    def _wait_for(
        self,
        log: LogFn,
        *,
        url: str,
        pid: int,
        cancelled: Callable[[], object],
    ) -> ServiceResult:
        timeout = self.config.start_timeout
        if wait_for_http(url, timeout_seconds=timeout, pid=pid, cancelled=cancelled):
            return ServiceResult(ok=True)
        if cancelled():
            return ServiceResult(ok=False, message=f"{self.name} wait cancelled")
        if not is_service_running(pid):
            message = f"{self.name} exited while starting"
        else:
            message = f"{self.name} did not become healthy within {timeout:g}s"
            # Without /proc an exited process reads as running too.
            if can_read_process_state():
                message += "; it is left starting"
        log("stderr", message)
        emit_recent_log(self.log_path, log)
        return ServiceResult(ok=False, message=message)


class BackendService(ManagedService):
    name = "backend"

    def status(self) -> ServiceStatus:
        return _http_service_status(
            self.name,
            self.pid_path,
            port=self.config.backend_port,
            health_url=f"http://127.0.0.1:{self.config.backend_port}/health",
        )

    def port_taken(self) -> str | None:
        if self.running or not port_in_use(self.config.backend_port):
            return None
        return f"backend port {self.config.backend_port} is already in use"

    def launch(
        self, log: LogFn, *, keep_log_from: int | None = None
    ) -> int | ServiceResult:
        if pid := running_pid(self.pid_path):
            log("stdout", f"backend already running (pid {pid})")
            return ServiceResult(ok=True)

        if message := self.port_taken():
            return ServiceResult(ok=False, message=message)

        _ensure_state_dirs()
        _keep_log_from(self.log_path, keep_log_from)
        log(
            "stdout",
            f"starting backend on {self.config.backend_host}:{self.config.backend_port}",
        )

        env = dict(self.config.child_env)
        env.update(
            {
                "WAYPOINT_CONFIG_PATH": str(self.config.backend_config),
                "WAYPOINT_HOST": self.config.backend_host,
                "WAYPOINT_PORT": str(self.config.backend_port),
                "WAYPOINT_DATA_DIR": str(self.config.backend_data_dir),
                "UV_CACHE_DIR": str(self.config.uv_cache_dir),
            }
        )
        pid = spawn_detached(
            ["uv", "run", "waypoint", "serve"],
            cwd=self.config.home / "backend",
            env=env,
            log_path=self.log_path,
        )
        write_pid_file(self.pid_path, pid)
        return pid

    def wait_ready(
        self, log: LogFn, pid: int, cancelled: Callable[[], object] = lambda: False
    ) -> ServiceResult:
        return self._wait_for(
            log,
            url=f"http://127.0.0.1:{self.config.backend_port}/health",
            pid=pid,
            cancelled=cancelled,
        )


class FrontendService(ManagedService):
    def __init__(
        self,
        config: StackConfig,
        *,
        name: str,
        variant: FrontendVariant,
        port: int | None,
    ) -> None:
        super().__init__(config)
        self.name = name
        self.variant = variant
        self.port = port

    @property
    def configured(self) -> bool:
        return self.port is not None

    @property
    def variant_path(self) -> Path:
        return variant_file_for(self.name)

    def status(self) -> ServiceStatus:
        if self.port is not None:
            status = _http_service_status(
                self.name,
                self.pid_path,
                port=self.port,
                health_url=f"http://127.0.0.1:{self.port}",
            )
        elif pid := running_pid(self.pid_path):
            status = ServiceStatus(name=self.name, state="running", pid=pid)
        else:
            status = ServiceStatus(name=self.name, state="stopped")
        if status.state != "running":
            return status
        return dataclasses.replace(status, variant=_read_variant(self.variant_path))

    def _remove_state_files(self) -> None:
        super()._remove_state_files()
        self.variant_path.unlink(missing_ok=True)

    # Both frontends share one root node_modules and each build rewrites its own
    # .next, so neither may happen under a live sibling.
    def conflict(self) -> str | None:
        sibling = "frontend-preview" if self.name == "frontend" else "frontend"
        if running_pid(pid_file_for(sibling)) is None:
            return None
        if frontend_install.needs_install(self.config.home):
            return reinstall_refusal(sibling)
        if _read_variant(variant_file_for(sibling)) == self.variant:
            return (
                f"{sibling} is already serving {self.variant}; "
                "run `waypointctl restart frontend` to apply the new selection"
            )
        return None

    def port_taken(self) -> str | None:
        if self.port is None or self.running or not port_in_use(self.port):
            return None
        return f"{self.name} port {self.port} is already in use"

    def launch(
        self, log: LogFn, *, keep_log_from: int | None = None
    ) -> int | ServiceResult:
        if self.port is None:
            return ServiceResult(ok=True)

        if pid := running_pid(self.pid_path):
            log("stdout", f"{self.name} already running (pid {pid})")
            return ServiceResult(ok=True)

        if message := self.port_taken():
            return ServiceResult(ok=False, message=message)

        _ensure_state_dirs()
        _keep_log_from(self.log_path, keep_log_from)

        app_dir = self.config.home / APP_DIRS[self.variant]
        env = dict(
            self.config.child_env,
            PORT=str(self.port),
            NEXT_PUBLIC_BACKEND_PORT=str(self.config.backend_port),
        )
        address = f"{self.config.frontend_host}:{self.port}"
        if self.config.frontend_dev:
            log("stdout", f"starting {self.name} in development mode on {address}")
            script = "dev"
        else:
            log("stdout", f"starting {self.name} on {address}")
            script = "start"
        # The app's script names 0.0.0.0; Next takes the last `--hostname` given.
        argv = ["npm", "run", script, "--", "--hostname", self.config.frontend_host]
        pid = spawn_detached(argv, cwd=app_dir, env=env, log_path=self.log_path)

        write_pid_file(self.pid_path, pid)
        self.variant_path.write_text(f"{self.variant}\n", encoding="utf-8")
        return pid

    def wait_ready(
        self, log: LogFn, pid: int, cancelled: Callable[[], object] = lambda: False
    ) -> ServiceResult:
        return self._wait_for(
            log,
            url=f"http://127.0.0.1:{self.port}",
            pid=pid,
            cancelled=cancelled,
        )


class CaffeinateService(ManagedService):
    name = "caffeinate"

    @property
    def available(self) -> bool:
        return (
            platform.system() == "Darwin"
            and self.config.caffeinate
            and shutil.which("caffeinate") is not None
        )

    def status(self) -> ServiceStatus:
        if platform.system() != "Darwin":
            return ServiceStatus(name=self.name, state="stopped")
        pid = running_pid(self.pid_path)
        if pid is None:
            return ServiceStatus(name=self.name, state="stopped")
        return ServiceStatus(name=self.name, state="running", pid=pid)

    def start(self, log: LogFn) -> ServiceResult:
        if not self.available:
            return ServiceResult(ok=True)
        if running_pid(self.pid_path):
            return ServiceResult(ok=True)

        _ensure_state_dirs()
        log(
            "stdout",
            "engaging caffeinate to keep the system awake while the stack runs",
        )
        pid = spawn_detached(
            ["caffeinate", "-i", "-s"],
            cwd=self.config.home,
            env=dict(self.config.child_env),
            log_path=self.log_path,
        )
        write_pid_file(self.pid_path, pid)
        return ServiceResult(ok=True)


def reinstall_refusal(sibling: str) -> str:
    """Why packages are not replaced under a frontend that keeps running."""
    return (
        f"frontend dependencies changed while {sibling} is running; "
        "run `waypointctl restart frontend` to reinstall"
    )


def _read_variant(path: Path) -> FrontendVariant | None:
    try:
        return as_variant(path.read_text(encoding="utf-8"))
    except OSError:
        return None


def _http_service_status(
    name: str, pid_path: Path, *, port: int, health_url: str
) -> ServiceStatus:
    pid = running_pid(pid_path)
    if pid is None:
        if port_in_use(port):
            return ServiceStatus(name=name, state="unmanaged", port=port)
        return ServiceStatus(name=name, state="stopped")
    health: HealthState = "healthy" if http_ok(health_url) else "unhealthy"
    return ServiceStatus(name=name, state="running", pid=pid, port=port, health=health)


def emit_recent_log(log_path: Path, log: LogFn, lines: int = 40) -> None:
    if not log_path.exists():
        return
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return
    tail = text.splitlines()[-lines:]
    log("stderr", f"--- {log_path.name} ---")
    for line in tail:
        log("stderr", line)


def _keep_log_from(path: Path, offset: int | None) -> None:
    kept = b""
    if offset is not None and path.exists():
        with path.open("rb") as handle:
            handle.seek(offset)
            kept = handle.read()
    path.write_bytes(kept)


def _ensure_state_dirs() -> None:
    state_run_dir().mkdir(parents=True, exist_ok=True)
    state_log_dir().mkdir(parents=True, exist_ok=True)
