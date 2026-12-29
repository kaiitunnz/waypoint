import contextlib
import signal
import threading
from collections.abc import Callable, Iterable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import IO

from waypointctl import operation, staging
from waypointctl.config import StackConfig
from waypointctl.operation import Operation, OperationBusy
from waypointctl.paths import log_file_for
from waypointctl.services import (
    BackendService,
    CaffeinateService,
    FrontendService,
    LogFn,
    ManagedService,
    ServiceResult,
    ServiceStatus,
    reinstall_refusal,
)
from waypointctl.workspace import other_variant


class WaypointStack:
    def __init__(self, config: StackConfig) -> None:
        self.config = config
        self.backend = BackendService(config)
        self.frontend = FrontendService(
            config,
            name="frontend",
            variant=config.frontend_variant,
            port=config.frontend_port,
        )
        self.frontend_preview = FrontendService(
            config,
            name="frontend-preview",
            variant=other_variant(config.frontend_variant),
            port=config.frontend_preview_port,
        )
        self.caffeinate = CaffeinateService(config)
        # Set when this process is shutting down, to end a preparation.
        self.cancel = threading.Event()
        # Held while this process runs a start or restart.
        self.busy = threading.Lock()

    @property
    def frontends(self) -> tuple[FrontendService, ...]:
        # An unconfigured preview that still runs stays listed so stop and
        # restart can reach it.
        preview = self.frontend_preview
        if preview.configured or preview.running:
            return (self.frontend, preview)
        return (self.frontend,)

    @property
    def services(self) -> tuple[ManagedService, ...]:
        return (self.backend, *self.frontends)

    def begin(self, action: str, target: str) -> Operation:
        """Take the operation lock, raising `OperationBusy` while another holds it."""
        return Operation.begin(action, target or "all", self.cancel)

    def start(
        self, log: LogFn, target: str = "all", held: Operation | None = None
    ) -> ServiceResult:
        return self._operate(log, target, restart=False, held=held)

    def restart(
        self, target: str, log: LogFn, held: Operation | None = None
    ) -> ServiceResult:
        return self._operate(log, target, restart=True, held=held)

    def stop(
        self, log: LogFn, target: str = "all", claim: IO[str] | None = None
    ) -> ServiceResult:
        if message := self.check_target(target, "stop"):
            return ServiceResult(ok=False, message=message)
        services = self.select(target) or ()
        # Caffeinate spans the whole stack — only stop it on `stop all`.
        targets: tuple[ManagedService, ...] = (
            (self.caffeinate, *services) if target in {"all", ""} else services
        )
        with claim or self.claim_stop(target):
            return _aggregate(self._parallel([s.stop for s in targets], log))

    def claim_stop(self, target: str) -> IO[str]:
        """Take the services lock for a `stop`, cancelling an operation it cuts into.

        Closing the returned handle releases the lock.
        """
        claim = operation.hold_services()
        record = operation.running_record()
        if record is not None and self._names(record.target) & self._names(target):
            operation.request_cancel(f"stop {target or 'all'}")
        if target in {"all", ""}:
            operation.clear_ended()
        return claim

    def check_target(self, target: str, action: str) -> str | None:
        if self.select(target) is None:
            return f"unknown service: {target}"
        # A preview left running after its port was removed can still be stopped.
        if action == "stop" or target != "frontend-preview":
            return None
        preview = self.frontend_preview
        if not preview.configured:
            return (
                "frontend-preview is not configured; "
                "set WAYPOINT_STACK_FRONTEND_PREVIEW_PORT"
            )
        # Checked before `restart` stops the preview; starting a running one is
        # a no-op, so it has nothing to conflict with.
        if action == "start" and preview.running:
            return None
        return preview.conflict()

    def select(self, target: str) -> tuple[ManagedService, ...] | None:
        match target:
            case "backend":
                return (self.backend,)
            case "frontend":
                return self.frontends
            case "frontend-preview":
                return (self.frontend_preview,)
            case "all" | "":
                return self.services
        return None

    def status(self, log: LogFn) -> ServiceResult:
        self._emit_status(log)
        if (record := operation.current_record()) and not record.succeeded:
            log("stdout", f"operation: {record.describe()}")
        return ServiceResult(ok=True)

    def logs_argv(self, target: str) -> list[str]:
        services = self.select(target)
        if services is None:
            raise ValueError(f"unknown service: {target}")
        return [
            "tail",
            "-n",
            "50",
            "-f",
            *(str(log_file_for(svc.name)) for svc in services),
        ]

    def _operate(
        self, log: LogFn, target: str, *, restart: bool, held: Operation | None
    ) -> ServiceResult:
        action = "restart" if restart else "start"
        if held is None:
            if message := self.check_target(target, action):
                return ServiceResult(ok=False, message=message)
            try:
                held = self.begin(action, target)
            except OperationBusy as exc:
                return ServiceResult(ok=False, message=str(exc))
        failure: str | None = "interrupted"
        try:
            with self.busy:
                result = self._run(held, target, log, restart=restart)
            failure = None if result.ok else result.message
            return result
        except Exception as exc:
            failure = str(exc) or type(exc).__name__
            raise
        finally:
            # A full stop asked for nothing to be left, this included.
            if held.cancelled_by() == "stop all":
                held.forget()
            else:
                held.finish(failure)

    def _run(
        self, held: Operation, target: str, log: LogFn, *, restart: bool
    ) -> ServiceResult:
        stage = staging.Stage(self.config)
        leftovers = staging.leftovers(self.config)
        try:
            return self._prepare_and_start(held, stage, target, log, restart=restart)
        finally:
            # After the services are up, so that nothing competes with their start
            # or the preparation for the disk.
            staging.discard([*leftovers, *stage.folders()])

    def _prepare_and_start(
        self,
        held: Operation,
        stage: staging.Stage,
        target: str,
        log: LogFn,
        *,
        restart: bool,
    ) -> ServiceResult:
        services = self.select(target) or ()
        failures: dict[str, str] = {}
        to_start = [s for s in services if restart or not s.running]
        # A start leaves what runs running; a restart stops all of its target.
        stopping = services if restart else ()
        for svc in to_start:
            if problem := self._preflight(svc, stopping):
                log("stderr", problem)
                failures[svc.name] = problem
        needs = self._artifacts(stage, [s for s in to_start if s.name not in failures])
        artifacts = list(dict.fromkeys(a for wanted in needs.values() for a in wanted))
        log_sizes = {s.name: _size(s.log_path) for s in services}
        runner = staging.Runner(held.cancelled_by)
        results: list[ServiceResult] = []

        try:
            unmade = staging.prepare(artifacts, runner, held.phase, log)
            if conflict := self._live_sibling(artifacts, stopping):
                # What was built with the new packages goes unused with them.
                unmade.update(
                    (a.key, conflict)
                    for a in artifacts
                    if isinstance(a, staging.FrontendPackages | staging.AppBuild)
                )
            for message in dict.fromkeys(unmade.values()):
                log("stderr", message)
            if restart and unmade:
                return self._nothing_restarted(unmade, services)
            for name, wanted in needs.items():
                for artifact in wanted:
                    if artifact.key in unmade:
                        failures.setdefault(name, unmade[artifact.key])

            # From here on, output that cannot be written must not end the switch.
            log = _tolerant(log)
            with operation.hold_services(), _signals_deferred():
                runner.check()
                if restart:
                    held.phase("stopping services")
                    stops = [s.stop for s in services]
                    if target in {"all", ""}:
                        stops.append(self.caffeinate.stop)
                    self._parallel(stops, log)
                held.phase("starting services")
                usable = [a for a in artifacts if a.key not in unmade]
                if error := staging.swap(usable):
                    log("stderr", error)
                    results.append(ServiceResult(ok=False, message=error))
                launches = {
                    svc: self._launch(svc, log, log_sizes[svc.name])
                    for svc in services
                    if svc.name not in failures
                }
                if any(
                    not isinstance(outcome, ServiceResult) or outcome.ok
                    for outcome in launches.values()
                ):
                    self.caffeinate.start(log)
        except staging.Cancelled:
            # The caller reports the result's message.
            return ServiceResult(
                ok=False, message=f"cancelled by {held.cancelled_by()}"
            )

        waits: list[Callable[[LogFn], ServiceResult]] = []
        starting: list[str] = []
        for svc, outcome in launches.items():
            if isinstance(outcome, ServiceResult):
                results.append(outcome)
            else:
                starting.append(svc.name)
                waits.append(_wait(svc, outcome, held.cancelled_by))
        if waits:
            what = starting[0] if len(starting) == 1 else "the services"
            held.phase(f"waiting for {what} to be healthy")
            results.extend(self._parallel(waits, log))
        self._emit_status(log)

        failed = [ServiceResult(ok=False, message=m) for m in failures.values()]
        outcome = _aggregate([*dict.fromkeys(failed), *results])
        if not outcome.ok and (reason := held.cancelled_by()):
            return ServiceResult(ok=False, message=f"cancelled by {reason}")
        return outcome

    def _preflight(
        self, svc: ManagedService, stopping: Sequence[ManagedService]
    ) -> str | None:
        """Why ``svc`` cannot start at all, before anything is prepared for it."""
        if message := svc.port_taken():
            return message
        if isinstance(svc, FrontendService) and svc.port is not None:
            sibling = self.frontend_preview if svc is self.frontend else self.frontend
            if sibling not in stopping:
                return svc.conflict()
        return None

    def _artifacts(
        self, stage: staging.Stage, services: Sequence[ManagedService]
    ) -> dict[str, list[staging.Artifact]]:
        """What each of ``services`` needs prepared, by service name."""
        needs: dict[str, list[staging.Artifact]] = {}
        for svc in services:
            if isinstance(svc, BackendService):
                needs[svc.name] = [
                    staging.BackendPackages(self.config, stage, svc.log_path)
                ]
        frontends = [
            svc
            for svc in services
            if isinstance(svc, FrontendService) and svc.port is not None
        ]
        if not frontends:
            return needs
        packages = staging.FrontendPackages(self.config, stage, frontends[0].log_path)
        for svc in frontends:
            assert svc.port is not None
            needs[svc.name] = [packages]
            if not self.config.frontend_dev:
                needs[svc.name].append(
                    staging.AppBuild(
                        self.config,
                        stage,
                        svc.log_path,
                        packages=packages,
                        name=svc.name,
                        variant=svc.variant,
                        port=svc.port,
                    )
                )
        return needs

    # Both frontends share one root node_modules, so it is never replaced under
    # one that stays running.
    def _live_sibling(
        self,
        artifacts: Sequence[staging.Artifact],
        stopping: Sequence[ManagedService],
    ) -> str | None:
        if not any(
            isinstance(a, staging.FrontendPackages) and a.installed_at is not None
            for a in artifacts
        ):
            return None
        for sibling in (self.frontend, self.frontend_preview):
            if sibling not in stopping and sibling.running:
                return reinstall_refusal(sibling.name)
        return None

    def _nothing_restarted(
        self, unmade: dict[str, str], services: Sequence[ManagedService]
    ) -> ServiceResult:
        reasons = "; ".join(dict.fromkeys(unmade.values()))
        message = f"{reasons}; nothing was restarted"
        if (
            self.backend in services
            and len(services) > 1
            and staging.BackendPackages.key not in unmade
        ):
            message += "; waypointctl restart backend deploys the backend alone"
        return ServiceResult(ok=False, message=message)

    def _launch(
        self, svc: ManagedService, log: LogFn, keep_log_from: int
    ) -> int | ServiceResult:
        try:
            return svc.launch(log, keep_log_from=keep_log_from)
        except OSError as exc:
            message = f"cannot start {svc.name}: {exc}"
            log("stderr", message)
            return ServiceResult(ok=False, message=message)

    def _emit_status(self, log: LogFn) -> None:
        for svc in self.services:
            log("stdout", _format_status(svc.status()))
        cf_status = self.caffeinate.status()
        if cf_status.state == "running":
            log("stdout", _format_status(cf_status))

    def _names(self, target: str) -> set[str]:
        return {svc.name for svc in self.select(target) or ()}

    def _parallel(
        self, calls: Sequence[Callable[[LogFn], ServiceResult]], log: LogFn
    ) -> tuple[ServiceResult, ...]:
        log_lock = threading.Lock()

        def synced_log(stream: str, line: str) -> None:
            with log_lock:
                log(stream, line)

        with ThreadPoolExecutor(max_workers=len(calls)) as pool:
            futures = [pool.submit(call, synced_log) for call in calls]
            return tuple(f.result() for f in futures)


def _wait(
    svc: ManagedService, pid: int, cancelled: Callable[[], object]
) -> Callable[[LogFn], ServiceResult]:
    return lambda log: svc.wait_ready(log, pid, cancelled)


@contextlib.contextmanager
def _signals_deferred() -> Iterator[None]:
    """Hold termination signals back until the block is done.

    Only the main thread receives them; in any other there is nothing to hold.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    received: list[int] = []
    replaced = {
        signum: signal.signal(signum, lambda number, _frame: received.append(number))
        for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
        if signal.getsignal(signum) not in (signal.SIG_IGN, None)
    }
    try:
        yield
    finally:
        for signum, handler in replaced.items():
            signal.signal(signum, handler)
        if received:
            signal.raise_signal(received[0])


def _tolerant(log: LogFn) -> LogFn:
    """``log`` for work that goes on when the terminal or pipe it writes to is gone."""

    def write(stream: str, line: str) -> None:
        with contextlib.suppress(OSError):
            log(stream, line)

    return write


def _size(path: Path) -> int:
    return path.stat().st_size if path.exists() else 0


def _aggregate(results: Iterable[ServiceResult]) -> ServiceResult:
    failures = [r for r in results if not r.ok]
    if not failures:
        return ServiceResult(ok=True)
    message = "; ".join(r.message or "failed" for r in failures)
    return ServiceResult(ok=False, message=message)


def _format_status(status: ServiceStatus) -> str:
    if status.state == "running":
        parts = [f"{status.name}: running"]
        if status.pid is not None:
            parts.append(f"pid={status.pid}")
        if status.port is not None:
            parts.append(f"port={status.port}")
        if status.health is not None:
            parts.append(f"health={status.health}")
        if status.variant is not None:
            parts.append(f"variant={status.variant}")
        return " ".join(parts)
    if status.state == "unmanaged" and status.port is not None:
        return f"{status.name}: unmanaged port={status.port} in-use"
    return f"{status.name}: stopped"
