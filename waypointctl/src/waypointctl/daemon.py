import argparse
import json
import os
import signal
import socket as socket_mod
import socketserver
import sys
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import cast

from waypointctl import commands
from waypointctl.config import apply_dotenv, load_stack_config
from waypointctl.control import ControlServer
from waypointctl.operation import OperationBusy
from waypointctl.paths import (
    pid_file_for,
    resolve_waypoint_home,
    state_log_dir,
    state_run_dir,
    waypoint_pid_path,
    waypoint_socket_path,
)
from waypointctl.process import (
    group_has_running_member,
    is_pid_running,
    remove_pid_file,
    running_pid,
    write_pid_file,
)
from waypointctl.protocol import DaemonLog, DaemonRequest, DaemonResult
from waypointctl.session_env import without_session_variables
from waypointctl.stack import WaypointStack

DEFERRED_COMMANDS: frozenset[str] = frozenset({"stop", "restart"})
WORKER_SHUTDOWN_GRACE_SECONDS = 30.0
_SIGNAL_POLL_SECONDS = 0.1


class WaypointDaemonServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, socket_path: Path, home: Path) -> None:
        self.home = home
        self.stack = WaypointStack(load_stack_config(home))
        self.instance = uuid.uuid4().hex
        self.reexec_requested = False
        self._workers: list[threading.Thread] = []
        self._workers_lock = threading.Lock()
        socket_path.parent.mkdir(parents=True, exist_ok=True)
        socket_path.unlink(missing_ok=True)
        super().__init__(str(socket_path), WaypointDaemonHandler)

    def schedule_worker(self, target: Callable[[], None], name: str) -> None:
        # daemon=True: a stuck worker can't pin the interpreter past the
        # join_workers grace period in serve().
        thread = threading.Thread(
            target=self._run_worker, args=(target,), name=name, daemon=True
        )
        thread.start()
        with self._workers_lock:
            self._workers.append(thread)

    def _run_worker(self, target: Callable[[], None]) -> None:
        try:
            target()
        except Exception as exc:  # noqa: BLE001
            print(f"worker error: {exc}", file=sys.stderr, flush=True)

    def join_workers(self, timeout: float) -> None:
        with self._workers_lock:
            threads = list(self._workers)
        for thread in threads:
            thread.join(timeout=timeout)


class WaypointDaemonHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        raw = self.rfile.readline().decode("utf-8").strip()
        if not raw:
            return
        try:
            payload = json.loads(raw)
            home_value = payload.get("home")
            request = DaemonRequest(
                command=str(payload["command"]),
                args=[str(item) for item in payload.get("args", [])],
                home=str(home_value) if home_value is not None else None,
                wait=bool(payload.get("wait", False)),
            )
        except Exception as exc:  # noqa: BLE001
            self._send_result(DaemonResult(ok=False, returncode=1, error=str(exc)))
            return

        try:
            self._dispatch(request)
        except Exception as exc:  # noqa: BLE001
            self._send_result(DaemonResult(ok=False, returncode=1, error=str(exc)))

    def _dispatch(self, request: DaemonRequest) -> None:
        server = cast(WaypointDaemonServer, self.server)
        if request.home is not None and request.home != str(server.home):
            self._send_result(
                DaemonResult(
                    ok=False,
                    returncode=1,
                    error=(
                        f"daemon serves home {server.home}, "
                        f"refusing request for home {request.home}"
                    ),
                )
            )
            return

        if request.command == "ping":
            self._send_result(DaemonResult(ok=True, instance=server.instance))
            return

        if request.command == "reexec":
            self._send_result(DaemonResult(ok=True))
            self._finish_response()
            server.reexec_requested = True
            return

        stack = server.stack

        if request.command in DEFERRED_COMMANDS and not request.wait:
            self._dispatch_deferred(server, stack, request)
            return

        write_lock = threading.Lock()

        def log(stream: str, line: str) -> None:
            with write_lock:
                self._send_log(DaemonLog(stream=stream, line=line))

        if request.command in commands.ACTIONS:
            target = request.args[0] if request.args else "all"
            result = commands.run_action(stack, request.command, target, log)
        elif request.command == "status":
            result = stack.status(log)
        else:
            self._send_result(
                DaemonResult(
                    ok=False,
                    returncode=2,
                    error=f"unknown command: {request.command}",
                )
            )
            return

        self._send_result(
            DaemonResult(
                ok=result.ok,
                returncode=0 if result.ok else 1,
                error=result.message or None,
            )
        )

    def _dispatch_deferred(
        self,
        server: "WaypointDaemonServer",
        stack: WaypointStack,
        request: DaemonRequest,
    ) -> None:
        command = request.command
        target = request.args[0] if request.args else "all"

        def file_log(stream: str, line: str) -> None:
            tag = "stderr" if stream == "stderr" else "stdout"
            print(f"[{command}] {tag}: {line}", flush=True)

        # Rejections must precede the ack: afterwards the caller is gone.
        if message := stack.check_target(target, command):
            self._send_result(DaemonResult(ok=False, returncode=1, error=message))
            return
        # So must the lock or the claim, so that a later command sees this one.
        try:
            run = commands.claim_action(stack, command, target)
        except OperationBusy as exc:
            self._send_result(DaemonResult(ok=False, returncode=1, error=str(exc)))
            return

        def worker() -> None:
            result = run(file_log)
            if not result.ok:
                file_log("stderr", result.message)

        self._send_result(DaemonResult(ok=True, returncode=0))
        # This is what lets a CLI invocation inside the target's own process tree
        # return to its caller before the group is signalled.
        self._finish_response()
        server.schedule_worker(worker, name=f"waypointd-{command}")

    def _finish_response(self) -> None:
        """Flush and close the response side, so the caller's connection is
        fully released before we touch the stack or this process."""
        try:
            self.wfile.flush()
            self.connection.shutdown(socket_mod.SHUT_WR)
        except OSError:
            pass

    def _send_log(self, frame: DaemonLog) -> None:
        self._write_frame(frame.to_payload())

    def _send_result(self, frame: DaemonResult) -> None:
        self._write_frame(frame.to_payload())

    def _write_frame(self, payload: dict[str, object]) -> None:
        try:
            self.wfile.write((json.dumps(payload) + "\n").encode("utf-8"))
            self.wfile.flush()
        except BrokenPipeError:
            pass


def serve(home: Path) -> None:
    # What a re-exec starts from, so that it reads `.env` afresh.
    launch_env = os.environ.copy()
    apply_dotenv(home)
    state_run_dir().mkdir(parents=True, exist_ok=True)
    state_log_dir().mkdir(parents=True, exist_ok=True)
    pid_path = waypoint_pid_path()
    socket_path = waypoint_socket_path()

    server = WaypointDaemonServer(socket_path, home)
    write_pid_file(pid_path, os.getpid())

    control_server, control_thread = _start_control_server(server)

    stop_requested = False

    def _shutdown(_signum: int, _frame: object) -> None:
        # A handler interrupts whatever the main thread is doing, so it takes no
        # lock: ``Event.set`` deadlocks on one that ``Event.wait`` is holding.
        nonlocal stop_requested
        stop_requested = True

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    server_thread = threading.Thread(
        target=server.serve_forever, args=(0.5,), daemon=True
    )
    server_thread.start()
    # Services started before a re-exec are still this process's children.
    inherited = [
        pid
        for name in ("backend", "frontend", "frontend-preview")
        if (pid := running_pid(pid_file_for(name)))
    ]
    try:
        while not (stop_requested or server.reexec_requested):
            inherited = [pid for pid in inherited if _is_unreaped_child(pid)]
            time.sleep(_SIGNAL_POLL_SECONDS)
    finally:
        # Ends a preparation or health wait; running services are left alone.
        server.stack.cancel.set()
        if control_server is not None:
            control_server.shutdown()
        server.shutdown()
        server_thread.join(timeout=2.0)
        if control_thread is not None:
            control_thread.join(timeout=2.0)
        if control_server is not None:
            control_server.server_close()
        server.join_workers(timeout=WORKER_SHUTDOWN_GRACE_SECONDS)
        # A start or `--wait` restart runs on its connection's thread instead.
        if server.stack.busy.acquire(timeout=WORKER_SHUTDOWN_GRACE_SECONDS):
            server.stack.busy.release()
        server.server_close()
        socket_path.unlink(missing_ok=True)
        # A re-exec keeps the pid, and so the file that says a daemon runs.
        reexec = server.reexec_requested and not stop_requested
        if not reexec:
            remove_pid_file(pid_path)
    if reexec:
        _reexec(home, launch_env)


def _is_unreaped_child(pid: int) -> bool:
    """Reap ``pid`` if it is a child whose service has stopped. False once there
    is nothing left to wait for."""
    # A group's leader reaped while a member runs makes the service read as
    # stopped, though it may still hold its port. Without /proc an exited child
    # reads as running, and is reaped here.
    if not is_pid_running(pid) and group_has_running_member(pid):
        return True
    try:
        reaped, _ = os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        return False
    return reaped == 0


def _reexec(home: Path, launch_env: dict[str, str]) -> None:
    """Replace this process with the installed daemon, in the environment this
    one was started with, less any session's variables."""
    argv = [sys.executable, "-m", "waypointctl.daemon", "--home", str(home)]
    try:
        os.execve(sys.executable, argv, without_session_variables(launch_env))
    except OSError:
        remove_pid_file(waypoint_pid_path())
        raise


def _start_control_server(
    server: WaypointDaemonServer,
) -> tuple[ControlServer | None, threading.Thread | None]:
    config = server.stack.config
    if not config.control_port:
        return None, None
    password = config.child_env.get("WAYPOINT_PASSWORD")
    try:
        # Share the daemon's WaypointStack so restarts hit the same managed
        # process group the socket commands do.
        control_server = ControlServer(
            (config.control_host, config.control_port), server.stack, password
        )
    except OSError as exc:
        # A control-port conflict must not take down the supervisor; the
        # socket commands still work without the HTTP switch.
        print(
            f"control plane disabled: cannot bind "
            f"{config.control_host}:{config.control_port} ({exc})",
            file=sys.stderr,
            flush=True,
        )
        return None, None
    thread = threading.Thread(
        target=control_server.serve_forever,
        args=(0.5,),
        daemon=True,
        name="waypointd-control",
    )
    thread.start()
    print(
        f"control plane on http://{config.control_host}:{config.control_port}",
        flush=True,
    )
    return control_server, thread


def main() -> None:
    parser = argparse.ArgumentParser(prog="waypointd")
    parser.add_argument("--home", default=None)
    args = parser.parse_args()
    home = resolve_waypoint_home(args.home)
    serve(home)


if __name__ == "__main__":
    main()
