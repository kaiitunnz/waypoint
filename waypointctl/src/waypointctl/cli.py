import contextlib
import importlib.metadata
import json
import os
import signal
import subprocess
import time
from collections.abc import Iterator
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from typing import Annotated, Any, Protocol, cast, runtime_checkable

import click
import typer

from waypointctl import commands
from waypointctl.ancestry import is_descendant_of
from waypointctl.client import (
    DaemonClient,
    DaemonUnavailableError,
    daemon_available,
    daemon_instance,
    ensure_daemon,
    live_daemon_pid,
    require_password_for_session_start,
)
from waypointctl.config import StackConfig, apply_dotenv, load_stack_config
from waypointctl.health import http_ok
from waypointctl.paths import (
    pid_file_for,
    resolve_state_dir,
    resolve_waypoint_home,
    waypoint_log_path,
    waypoint_pid_path,
    waypoint_socket_path,
)
from waypointctl.process import remove_pid_file, running_pid
from waypointctl.protocol import DaemonResult
from waypointctl.session_env import inside_session
from waypointctl.skills import run_skills_helper
from waypointctl.stack import WaypointStack
from waypointctl.tailscale import preflight_tailscale_command, run_tailscale_helper
from waypointctl.uninstall import run as run_uninstall
from waypointctl.update import run as run_update

app = typer.Typer(
    add_completion=False, no_args_is_help=True, help="Waypoint control plane"
)

daemon_app = typer.Typer(
    add_completion=False, no_args_is_help=True, help="Manage the local waypointd daemon"
)
app.add_typer(daemon_app, name="daemon")

tailscale_app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Manage Docker-backed tailnet sidecars",
)
app.add_typer(tailscale_app, name="tailscale")

skills_app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Install coding-agent skills into global skill directories",
)
app.add_typer(skills_app, name="skills")


def _load_config(home: Path) -> StackConfig:
    try:
        return load_stack_config(home)
    except ValueError as exc:
        typer.echo(f"invalid stack configuration: {exc}", err=True)
        raise typer.Exit(code=2) from exc


def _ctx_home(ctx: typer.Context) -> Path:
    obj = ctx.obj or {}
    home = obj["home"]
    assert isinstance(home, Path)
    return home


def _version_callback(value: bool) -> None:
    if value:
        try:
            ver = importlib.metadata.version("waypointctl")
        except PackageNotFoundError:
            ver = "0.0.0"
        typer.echo(ver)
        raise typer.Exit()


@app.callback()
def bootstrap(
    ctx: typer.Context,
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            callback=_version_callback,
            is_eager=True,
            help="Show version and exit.",
        ),
    ] = False,
    home: Path | None = typer.Option(
        None,
        "--home",
        envvar="WAYPOINT_HOME",
        help="Waypoint repository root.",
    ),
) -> None:
    try:
        home_path = resolve_waypoint_home(home)
    except RuntimeError:
        # Fall back to the default install location only when it already exists
        # and looks like a real repo; otherwise re-raise so the user sees the
        # actionable "set WAYPOINT_HOME" error.
        cand = Path.home() / ".waypoint" / "app"
        if (cand / "backend").exists() and (cand / "frontend").exists():
            home_path = cand
        else:
            raise
    apply_dotenv(home_path)
    ctx.obj = {"home": home_path}


@app.command("help")
def help_(
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emit the command tree as structured JSON."),
    ] = False,
) -> None:
    """Dump the entire CLI surface (all nested commands) in one call."""
    root = cast(click.Group, typer.main.get_command(app))
    commands = _walk_commands(root, "waypointctl")
    if json_output:
        typer.echo(json.dumps(commands, indent=2))
    else:
        typer.echo(_render_help_text(commands))


def _walk_commands(group: click.Group, prefix: str) -> list[dict[str, Any]]:
    """Recursively flatten a Click command tree into serializable descriptors.

    Sub-groups are descended into; non-group commands are leaves. Hidden
    commands/params and the auto-added ``--help`` option are skipped. Output is
    sorted by command path for stable text/JSON dumps.
    """
    out: list[dict[str, Any]] = []
    for name, cmd in group.commands.items():
        if cmd.hidden:
            continue
        path = f"{prefix} {name}"
        # Typer vendors its own Click, so a sub-app is not an ``isinstance`` of
        # the top-level ``click.Group``; detect groups by the ``commands`` map.
        if isinstance(getattr(cmd, "commands", None), dict):
            # A group that runs without a subcommand is a usable command in its
            # own right, so describe it alongside its children rather than only
            # recursing.
            if getattr(cmd, "invoke_without_command", False):
                out.append(_describe_command(cmd, path))
            out.extend(_walk_commands(cast(click.Group, cmd), path))
            continue
        out.append(_describe_command(cmd, path))
    out.sort(key=lambda entry: entry["command"])
    return out


def _json_safe(value: Any) -> Any:
    """Coerce an option default to a JSON-serializable form.

    Defaults are usually primitives, but some (enums, paths, frozensets) are
    not; fall back to ``str`` so the dump never fails to serialize.
    """
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


@runtime_checkable
class _TypeLabelled(Protocol):
    def bare_type(self) -> str: ...


def _option_type(param: click.Parameter) -> str:
    # typer >= 0.29 vendors click; its parameters label their type instead of
    # carrying a click ParamType.
    if isinstance(param, _TypeLabelled):
        return param.bare_type()
    return param.type.name


def _describe_command(cmd: click.Command, path: str) -> dict[str, Any]:
    arguments: list[dict[str, Any]] = []
    options: list[dict[str, Any]] = []
    with click.Context(cmd, info_name=path) as ctx:
        for param in cmd.get_params(ctx):
            if getattr(param, "hidden", False) or param.name == "help":
                continue
            if param.param_type_name == "option":
                options.append(
                    {
                        "flags": list(param.opts),
                        "type": _option_type(param),
                        "required": param.required,
                        "default": _json_safe(param.default),
                        "help": getattr(param, "help", None),
                    }
                )
            else:
                arguments.append(
                    {"name": param.name, "required": param.required, "help": None}
                )
    command = path.split(" ", 1)[1] if " " in path else path
    return {
        "command": command,
        "help": cmd.get_short_help_str() or None,
        "arguments": arguments,
        "options": options,
    }


def _render_help_text(commands: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for entry in commands:
        lines.append(entry["command"])
        if entry["help"]:
            lines.append(f"  {entry['help']}")
        if entry["arguments"]:
            lines.append("  ARGUMENTS:")
            for arg in entry["arguments"]:
                req = "required" if arg["required"] else "optional"
                lines.append(f"    {arg['name']} ({req})")
        if entry["options"]:
            lines.append("  OPTIONS:")
            for opt in entry["options"]:
                flags = ", ".join(opt["flags"])
                bits = [opt["type"], "required" if opt["required"] else "optional"]
                if opt["default"] is not None:
                    bits.append(f"default={opt['default']}")
                detail = ", ".join(bits)
                line = f"    {flags} [{detail}]"
                if opt["help"]:
                    line += f" — {opt['help']}"
                lines.append(line)
        lines.append("")
    return "\n".join(lines).rstrip()


@app.command()
def start(ctx: typer.Context, service: str = typer.Argument("all")) -> None:
    _run_control_command(ctx, "start", [service])


@app.command()
def stop(
    ctx: typer.Context,
    service: str = typer.Argument("all"),
    wait: bool = typer.Option(
        False,
        "-w",
        "--wait",
        help="Block until the daemon finishes stopping (streams logs).",
    ),
) -> None:
    _check_agent_restart_safety(ctx, [service], wait=wait)
    _run_control_command(ctx, "stop", [service], wait=wait)


@app.command()
def restart(
    ctx: typer.Context,
    service: str = typer.Argument("all"),
    wait: bool = typer.Option(
        False,
        "-w",
        "--wait",
        help="Block until the daemon finishes restarting (streams logs).",
    ),
) -> None:
    _check_agent_restart_safety(ctx, [service], wait=wait)
    _run_control_command(ctx, "restart", [service], wait=wait)


@app.command()
def status(ctx: typer.Context) -> None:
    _run_control_command(ctx, "status", [])


@app.command()
def logs(ctx: typer.Context, service: str = typer.Argument("all")) -> None:
    home = _ctx_home(ctx)
    stack = WaypointStack(_load_config(home))
    try:
        argv = stack.logs_argv(service)
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    completed = subprocess.run(argv, check=False)
    raise typer.Exit(code=completed.returncode)


@app.command()
def doctor(ctx: typer.Context) -> None:
    home = _ctx_home(ctx)
    typer.echo(f"WAYPOINT_HOME={home}")
    typer.echo(f"WAYPOINTCTL_STATE_DIR={resolve_state_dir()}")
    typer.echo(f"daemon socket={waypoint_socket_path()}")
    typer.echo(f"daemon for this home={'yes' if daemon_available(home) else 'no'}")

    config = _load_config(home)
    if config.control_port:
        reachable = http_ok(f"http://127.0.0.1:{config.control_port}/health")
        typer.echo(
            f"control plane=http://{config.control_host}:{config.control_port}/ "
            f"reachable={'yes' if reachable else 'no'}"
        )
    else:
        typer.echo("control plane=disabled (WAYPOINT_STACK_CONTROL_PORT=0)")


@app.command("update")
def update(
    ctx: typer.Context,
    ref: Annotated[
        str | None,
        typer.Option(
            "--ref", help="Tag or ref to update to. Defaults to the latest release tag."
        ),
    ] = None,
    nightly: Annotated[
        bool,
        typer.Option(
            "--nightly", help="Update to the tip of main instead of a release."
        ),
    ] = False,
    check: Annotated[
        bool,
        typer.Option(
            "--check",
            help="Report whether an update is available without applying it.",
        ),
    ] = False,
) -> None:
    """Update Waypoint to the latest release; run `waypointctl restart` to apply."""
    run_update(_ctx_home(ctx), ref=ref, nightly=nightly, check=check)


@app.command("uninstall")
def uninstall(
    ctx: typer.Context,
    purge: Annotated[
        bool,
        typer.Option(
            "--purge", help="Also remove the state and backend data directories."
        ),
    ] = False,
    force: Annotated[
        bool,
        typer.Option(
            "--force", help="Remove the checkout even if it is not installer-managed."
        ),
    ] = False,
    yes: Annotated[
        bool,
        typer.Option("--yes", "-y", help="Skip the confirmation prompt."),
    ] = False,
) -> None:
    """Stop the stack, remove the managed checkout, and uninstall waypointctl."""
    home = _ctx_home(ctx)
    if not yes:
        extra = " and wipe the state and data directories" if purge else ""
        typer.confirm(
            f"This stops the stack, removes {home}{extra}, and uninstalls "
            "waypointctl. Continue?",
            abort=True,
        )
    run_uninstall(home, purge=purge, force=force)


@tailscale_app.command("up")
def tailscale_up(
    ctx: typer.Context,
    profile: str = typer.Argument(..., help="Tailnet profile name."),
) -> None:
    _run_tailscale_command(ctx, "up", profile)


@tailscale_app.command("down")
def tailscale_down(
    ctx: typer.Context,
    profile: str = typer.Argument(..., help="Tailnet profile name."),
) -> None:
    _run_tailscale_command(ctx, "down", profile)


@tailscale_app.command("status")
def tailscale_status(
    ctx: typer.Context,
    profile: str = typer.Argument(..., help="Tailnet profile name."),
) -> None:
    _run_tailscale_command(ctx, "status", profile)


@tailscale_app.command("logs")
def tailscale_logs(
    ctx: typer.Context,
    profile: str = typer.Argument(..., help="Tailnet profile name."),
) -> None:
    _run_tailscale_command(ctx, "logs", profile)


@daemon_app.command("start")
def daemon_start(ctx: typer.Context) -> None:
    home = _ctx_home(ctx)
    if daemon_available(home):
        typer.echo("waypointd already running")
        return
    _load_config(home)
    _ensure_daemon_or_exit(home)
    typer.echo("waypointd started")


# Shutdown cancels a running operation, then waits for the workers before
# unlinking its socket/pid, so allow more than WORKER_SHUTDOWN_GRACE_SECONDS.
_DAEMON_STOP_TIMEOUT_SECONDS = 35.0


def _daemon_gone(home: Path) -> bool:
    # The exact condition a fresh `start` needs: the socket no longer answers
    # and the pid file points at nothing live. Both are cleared together at the
    # end of shutdown, so this flips true only once a restart can safely proceed.
    return not daemon_available(home) and live_daemon_pid() is None


def _wait_for_daemon_stop(
    home: Path, timeout: float = _DAEMON_STOP_TIMEOUT_SECONDS
) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _daemon_gone(home):
            return True
        time.sleep(0.1)
    return _daemon_gone(home)


@daemon_app.command("stop")
def daemon_stop(
    ctx: typer.Context,
    wait: bool = typer.Option(
        True,
        "--wait/--no-wait",
        help="Block until the daemon has fully exited (default).",
    ),
) -> None:
    home = _ctx_home(ctx)
    if (pid := live_daemon_pid()) is None:
        typer.echo("waypointd not running")
        remove_pid_file(waypoint_pid_path())
        waypoint_socket_path().unlink(missing_ok=True)
        _warn_if_services_running()
        return
    os.kill(pid, signal.SIGTERM)
    if wait and not _wait_for_daemon_stop(home):
        typer.echo(
            f"waypointd (pid {pid}) did not exit within "
            f"{int(_DAEMON_STOP_TIMEOUT_SECONDS)}s; check `waypointctl daemon status`",
            err=True,
        )
        raise typer.Exit(code=1)
    typer.echo(f"waypointd stopped (pid {pid})")
    _warn_if_services_running()


def _reexec_daemon(home: Path) -> bool:
    """Have the running daemon replace itself, in its own environment. ``False``
    where no daemon can."""
    if (old := daemon_instance(home)) is None:
        return False
    result = DaemonClient(home).request("reexec", [])
    if not result.ok:
        typer.echo(f"failed to restart waypointd: {result.error}", err=True)
        raise typer.Exit(code=1)
    deadline = time.monotonic() + _DAEMON_STOP_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if (instance := daemon_instance(home)) is not None and instance != old:
            return True
        time.sleep(0.1)
    typer.echo(
        f"waypointd did not come back within "
        f"{int(_DAEMON_STOP_TIMEOUT_SECONDS)}s; see {waypoint_log_path()}",
        err=True,
    )
    raise typer.Exit(code=1)


@daemon_app.command("restart")
def daemon_restart(ctx: typer.Context) -> None:
    """Stop the daemon (waiting for full exit) and start a fresh one.

    From inside an agent session the running daemon re-executes itself, so the
    stack keeps the daemon's environment and gets nothing of the session's.
    """
    home = _ctx_home(ctx)
    _load_config(home)
    if (pid := live_daemon_pid()) is not None:
        if inside_session(os.environ):
            if _reexec_daemon(home):
                typer.echo("waypointd restarted")
                typer.echo(
                    "note: it kept the environment it was started with, not this "
                    "session's; put settings in .env",
                    err=True,
                )
                return
            # Checked before the old one stops, so a refusal leaves it running.
            try:
                require_password_for_session_start(home, os.environ)
            except DaemonUnavailableError as exc:
                typer.echo(f"not restarting waypointd: {exc}", err=True)
                raise typer.Exit(code=1) from exc
        os.kill(pid, signal.SIGTERM)
        if not _wait_for_daemon_stop(home):
            typer.echo(
                f"waypointd (pid {pid}) did not exit within "
                f"{int(_DAEMON_STOP_TIMEOUT_SECONDS)}s; not restarting",
                err=True,
            )
            raise typer.Exit(code=1)
    _ensure_daemon_or_exit(home)
    typer.echo("waypointd restarted")


def _warn_if_services_running() -> None:
    survivors = [
        name
        for name in ("backend", "frontend", "frontend-preview")
        if running_pid(pid_file_for(name))
    ]
    if not survivors:
        return
    typer.echo(
        f"note: {', '.join(survivors)} still running; "
        "use `waypointctl stop` to shut them down.",
        err=True,
    )


@daemon_app.command("status")
def daemon_status(ctx: typer.Context) -> None:
    home = _ctx_home(ctx)
    if pid := live_daemon_pid():
        responsive = daemon_available()
        for_this_home = daemon_available(home)
        typer.echo(
            f"waypointd: running pid={pid} "
            f"responsive={'yes' if responsive else 'no'} "
            f"for_this_home={'yes' if for_this_home else 'no'}"
        )
        return
    typer.echo("waypointd: stopped")


@daemon_app.command("serve", hidden=True)
def daemon_serve(ctx: typer.Context) -> None:
    from waypointctl.daemon import serve

    serve(_ctx_home(ctx))


def _run_control_command(
    ctx: typer.Context, command: str, args: list[str], wait: bool = False
) -> None:
    home = _ctx_home(ctx)
    if _should_use_daemon(home):
        client = _daemon_client(home)
        if client is not None:
            _run_via_daemon(client, command, args, wait=wait)
            return

    _run_in_process(home, command, args)


def _run_via_daemon(
    client: DaemonClient, command: str, args: list[str], wait: bool = False
) -> None:
    def log(stream: str, line: str) -> None:
        typer.echo(line, err=(stream == "stderr"))

    try:
        result = client.request(command, args, log=log, wait=wait)
    except DaemonUnavailableError as exc:
        typer.echo(f"waypointd unavailable: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    _exit_with_result(result)


def _exit_with_result(result: DaemonResult) -> None:
    if not result.ok and result.error:
        typer.echo(result.error, err=True)
    raise typer.Exit(code=result.returncode)


def _run_in_process(home: Path, command: str, args: list[str]) -> None:
    stack = WaypointStack(_load_config(home))
    spawns = stack.select(args[0] if args else "all") or ()
    begins_backend = stack.backend in spawns and (
        command == "restart"
        or (command == "start" and running_pid(stack.backend.pid_path) is None)
    )
    # Checked before a restart stops anything.
    if begins_backend:
        if inside_session(os.environ):
            try:
                require_password_for_session_start(home, os.environ)
            except DaemonUnavailableError as exc:
                typer.echo(f"not running {command}: {exc}", err=True)
                raise typer.Exit(code=1) from exc

    def log(stream: str, line: str) -> None:
        typer.echo(line, err=(stream == "stderr"))

    if command in commands.ACTIONS:
        target = args[0] if args else "all"
        with _interruptible():
            result = commands.run_action(stack, command, target, log)
    elif command == "status":
        result = stack.status(log)
    else:
        typer.echo(f"unknown command: {command}", err=True)
        raise typer.Exit(code=2)

    if not result.ok:
        if result.message:
            typer.echo(result.message, err=True)
        raise typer.Exit(code=1)


@contextlib.contextmanager
def _interruptible() -> Iterator[None]:
    """Make a termination unwind like Ctrl+C, so what is being prepared ends too."""

    def interrupt(_signum: int, _frame: object) -> None:
        raise KeyboardInterrupt

    # Only over the default action: `nohup` has SIGHUP ignored.
    replaced = [
        signum
        for signum in (signal.SIGTERM, signal.SIGHUP)
        if signal.getsignal(signum) == signal.SIG_DFL
    ]
    for signum in replaced:
        signal.signal(signum, interrupt)
    try:
        yield
    finally:
        for signum in replaced:
            signal.signal(signum, signal.SIG_DFL)


def _run_tailscale_command(ctx: typer.Context, command: str, profile: str) -> None:
    home = _ctx_home(ctx)
    preflight_tailscale_command(command)
    run_tailscale_helper(home, command, profile)


def _skills_extra_args(
    skill_dir: list[str] | None,
    skill: list[str] | None,
    *,
    all_skills: bool = False,
    copy: bool = False,
) -> list[str]:
    extra: list[str] = []
    for path in skill_dir or []:
        extra += ["--skill-dir", path]
    for name in skill or []:
        extra += ["--skill", name]
    if all_skills:
        extra.append("--all")
    if copy:
        extra.append("--copy")
    return extra


SkillDirOption = Annotated[
    list[str] | None,
    typer.Option("--skill-dir", help="Destination skill root. Repeatable."),
]
SkillOption = Annotated[
    list[str] | None,
    typer.Option("--skill", help="Skill to act on. Repeatable."),
]
AllSkillsOption = Annotated[
    bool, typer.Option("--all", help="Act on every skill under .agents/skills.")
]


@skills_app.command("install")
def skills_install(
    ctx: typer.Context,
    skill_dir: SkillDirOption = None,
    skill: SkillOption = None,
    all_skills: AllSkillsOption = False,
    copy: Annotated[
        bool, typer.Option("--copy", help="Copy skills instead of symlinking.")
    ] = False,
) -> None:
    run_skills_helper(
        _ctx_home(ctx),
        "install",
        _skills_extra_args(skill_dir, skill, all_skills=all_skills, copy=copy),
    )


@skills_app.command("uninstall")
def skills_uninstall(
    ctx: typer.Context,
    skill_dir: SkillDirOption = None,
    skill: SkillOption = None,
    all_skills: AllSkillsOption = False,
) -> None:
    run_skills_helper(
        _ctx_home(ctx),
        "uninstall",
        _skills_extra_args(skill_dir, skill, all_skills=all_skills),
    )


@skills_app.command("status")
def skills_status(
    ctx: typer.Context,
    skill_dir: SkillDirOption = None,
    skill: SkillOption = None,
    all_skills: AllSkillsOption = False,
) -> None:
    run_skills_helper(
        _ctx_home(ctx),
        "status",
        _skills_extra_args(skill_dir, skill, all_skills=all_skills),
    )


def _should_use_daemon(home: Path) -> bool:
    if _env_flag("WAYPOINTCTL_DAEMON"):
        return True
    return daemon_available(home)


def _daemon_client(home: Path) -> DaemonClient | None:
    if daemon_available(home):
        return DaemonClient(home)
    if not _env_flag("WAYPOINTCTL_DAEMON"):
        return None
    # A daemon that can't load its configuration only surfaces as a startup
    # timeout, so reject a bad configuration before spawning one.
    _load_config(home)
    return _ensure_daemon_or_exit(home)


def _ensure_daemon_or_exit(home: Path) -> DaemonClient:
    try:
        return ensure_daemon(home)
    except DaemonUnavailableError as exc:
        typer.echo(f"failed to start waypointd: {exc}", err=True)
        raise typer.Exit(code=1) from exc


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").lower() in {"1", "true", "yes", "on"}


def _check_agent_restart_safety(
    ctx: typer.Context, args: list[str], wait: bool = False
) -> None:
    home = _ctx_home(ctx)
    # In deferred daemon mode the CLI returns before the kill, so being
    # inside the target's tree is fine. --wait puts us back on the kill
    # path; the check is unconditional in that case.
    if _should_use_daemon(home) and not wait:
        return
    stack = WaypointStack(_load_config(home))

    target = (args[0] if args else "all").lower()
    self_pid = os.getpid()

    for service in stack.select(target) or ():
        pid = running_pid(service.pid_path)
        if pid is None:
            continue
        if is_descendant_of(self_pid, pid):
            typer.echo(
                f"refusing to restart {service.name} from inside its own process "
                f"tree (pid {self_pid} descends from {service.name} pid {pid}); "
                "run `waypointctl daemon start` or set WAYPOINTCTL_DAEMON=1",
                err=True,
            )
            raise typer.Exit(code=1)


def main() -> None:
    app()
