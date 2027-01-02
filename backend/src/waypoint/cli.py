import asyncio
import fnmatch
import importlib.metadata
import json
import math
import os
import posixpath
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid
from collections.abc import AsyncIterator, Callable, Collection, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from typing import Annotated, Any, NamedTuple, Protocol, cast, runtime_checkable

import click
import httpx
import typer
import uvicorn
import yaml
from websockets.exceptions import WebSocketException

from waypoint.api import create_app, session_matches_tag_filters
from waypoint.attachments import AttachmentStore
from waypoint.auth import renew_cli_token
from waypoint.backends.account_profiles import (
    account_profile_static_checks,
    backend_hosts_account_profiles,
    resolve_account_profiles,
)
from waypoint.backends.registry import get_registry
from waypoint.cli_token import cli_environment
from waypoint.client import (
    _UNSET,
    LINK_REFUSAL,
    WaypointClient,
    WaypointError,
    WorktreeRequest,
    base_url,
    is_event_envelope,
    session_status_from_envelope,
    split_address,
)
from waypoint.context_watch.contracts import DEFAULT_FIRST, DEFAULT_SECOND, WatchConfig
from waypoint.context_watch.texts import PROMPTS
from waypoint.events import FORK_FAILED_METHOD, FORK_SUMMARY_METHOD
from waypoint.fork_summaries import SUMMARY_DEADLINE_SECONDS
from waypoint.history_cleanup import (
    CleanupReport,
    SessionCleanup,
    clean_history,
)
from waypoint.item_streams import (
    MERGE_LOCK_BUDGET,
    MERGES_ITEMS_HEALTH_KEY,
    merge_stored_items,
)
from waypoint.launch_env import validate_launch_env
from waypoint.log_redaction import redacted_log_config
from waypoint.schemas import (
    BETWEEN_TURNS,
    ContextWatchGrounding,
    ContextWatchParkLevel,
    ContextWatchPhase,
    LaunchMode,
    PlanDecision,
    SessionSource,
    SessionStatus,
)
from waypoint.settings import Settings, load_settings
from waypoint.storage import MergeStats, Storage
from waypoint.telemetry.ingest import TelemetryIngester
from waypoint.tool_pictures import (
    KEEPS_TOOL_PICTURES_HEALTH_KEY,
    PictureSkip,
    ToolPictures,
)
from waypoint.transports.base import RESTART_REQUIRED_DETAIL

# Statuses that, by default, end a `sessions wait`: the session is idle,
# blocked on the user, or finished. `starting`/`running`/`interrupted` are
# transient and keep the wait blocked.
WAIT_DEFAULT_STATUSES: frozenset[str] = frozenset(
    {
        SessionStatus.IDLE,
        SessionStatus.WAITING_INPUT,
        SessionStatus.EXITED,
        SessionStatus.ERROR,
    }
)
# `sessions wait --until` token matching `waiting_input` only when
# `awaiting_answer` is set.
WAIT_AWAITING_ANSWER = "awaiting_answer"
# Lifecycle-terminal statuses that stop `sessions events --follow` — the
# process is gone, so no further events will arrive.
FOLLOW_TERMINAL_STATUSES: frozenset[str] = frozenset(
    {SessionStatus.EXITED, SessionStatus.ERROR}
)
# Conventional "timeout" exit code (matches GNU coreutils `timeout`).
WAIT_TIMEOUT_EXIT_CODE = 124
WAIT_POLL_INTERVAL_SECONDS = 2.0
# ``inbox wait`` outcomes. ``resolved``/``update`` exit 0; timeout reuses 124;
# ``gone`` (the item was deleted while waiting) gets its own code — 3, chosen to
# avoid Typer/Click's usage-error code 2 and the timeout code 124 — so a waiting
# lead can branch on a withdrawn ask.
INBOX_WAIT_UNTIL_CHOICES: frozenset[str] = frozenset({"resolved", "update"})
INBOX_GONE_EXIT_CODE = 3


def _backend_choices() -> list[str]:
    """Backend ids the CLI accepts wherever it takes a backend.

    Excludes only the managed-launch fallback wrapper (``tmux``, flagged
    ``is_fallback_for_managed_launch``): it is routed to via the registry, not
    selected directly. ``claude_tty`` stays selectable as a legacy alias that
    bundles the Claude agent with its tty-tail transport under one id; the
    preferred way to reach that transport is ``--backend claude_code
    --transport claude_tty`` (or omitting ``--transport``, since ``claude_code``
    defaults to the Emulated transport).
    """
    return [
        plugin.id
        for plugin in get_registry().all()
        if not plugin.capabilities.is_fallback_for_managed_launch
    ]


def _validate_backend(value: str | None) -> str | None:
    if value is None:
        return None
    choices = _backend_choices()
    if value not in choices:
        raise typer.BadParameter(
            f"unknown backend: {value!r} (choose from {', '.join(choices)})"
        )
    return value


def _complete_backend(incomplete: str) -> list[str]:
    return [choice for choice in _backend_choices() if choice.startswith(incomplete)]


app = typer.Typer(
    help="Waypoint backend control CLI.",
    no_args_is_help=True,
    add_completion=True,
)
backends_app = typer.Typer(
    help="Inspect backend capabilities and importable threads on a running server.",
    invoke_without_command=True,
)
sessions_app = typer.Typer(
    help="Manage sessions on a running Waypoint server over HTTP.",
    no_args_is_help=True,
)
watch_app = typer.Typer(
    help="Watch a session's context usage: alert its lead at two thresholds and "
    "deliver the compaction the lead asks for (see the waypoint-context skill).",
    no_args_is_help=True,
)
attachments_app = typer.Typer(
    help="Manage a session's file attachments on a running Waypoint server.",
    no_args_is_help=True,
)
held_app = typer.Typer(
    help="List, release, or cancel messages a session is holding.",
    no_args_is_help=True,
)
board_app = typer.Typer(
    help="Blackboard messaging shared across sessions.",
    no_args_is_help=True,
)
inbox_app = typer.Typer(
    help="Durable human-facing inbox for lead-initiated checkpoints.",
    no_args_is_help=True,
)
_CRON_HELP = (
    "Recurring five-field cron expression (minute hour day-of-month month "
    "day-of-week), e.g. '0 9 * * 1-5' for 09:00 on weekdays. Requires "
    "--timezone and cannot be combined with --delay-seconds/--scheduled-at. "
    "Aliases like '@daily' and second-level fields are not supported."
)
_TIMEZONE_HELP = (
    "IANA timezone for --cron, e.g. 'Asia/Singapore' or 'America/New_York'. "
    "Required with --cron; the next run is computed in this zone (DST-aware)."
)
_START_AT_HELP = (
    "Wall-clock start for a recurrence in --timezone (e.g. '2026-07-25T09:00'). "
    "The first run is the first cron occurrence at or after it; a past start is "
    "not backfilled. Only valid with --cron."
)

servers_app = typer.Typer(
    help="The other servers this one is linked with.",
    no_args_is_help=True,
)
schedule_app = typer.Typer(
    help=(
        "Manage scheduled launches and messages on a running Waypoint server, and "
        "hold automatic delivery."
    ),
    no_args_is_help=True,
)
schedule_message_app = typer.Typer(
    help="Manage scheduled messages on a running Waypoint server.",
    no_args_is_help=True,
)
maintenance_app = typer.Typer(
    help="Maintenance commands for the Waypoint server data.",
    no_args_is_help=True,
)
presets_app = typer.Typer(
    help="Manage reusable session-launch presets on a running Waypoint server.",
    no_args_is_help=True,
)
accounts_app = typer.Typer(
    help="Inspect configured account/config-profile switching options.",
    no_args_is_help=True,
)
manager_app = typer.Typer(
    help="Drive the Waypoint Manager per-project ticket state machine.",
    no_args_is_help=True,
)
manager_ticket_app = typer.Typer(
    help="Add, inspect, update, and transition manager tickets.",
    no_args_is_help=True,
)
notifications_app = typer.Typer(
    help="Inspect the notification center (channel health, delivery counts).",
    no_args_is_help=True,
)
ManagerIdOption = Annotated[
    str | None,
    typer.Option(
        "--manager",
        help="Target manager id (default: the manager for the current repo).",
    ),
]
app.add_typer(backends_app, name="backends")
app.add_typer(sessions_app, name="sessions")
app.add_typer(servers_app, name="servers")
sessions_app.add_typer(attachments_app, name="attachments")
sessions_app.add_typer(held_app, name="held")
sessions_app.add_typer(watch_app, name="watch")
app.add_typer(board_app, name="board")
app.add_typer(inbox_app, name="inbox")
app.add_typer(schedule_app, name="schedule")
schedule_app.add_typer(schedule_message_app, name="message")
app.add_typer(maintenance_app, name="maintenance")
app.add_typer(presets_app, name="presets")
app.add_typer(accounts_app, name="accounts")
app.add_typer(manager_app, name="manager")
manager_app.add_typer(manager_ticket_app, name="ticket")
app.add_typer(notifications_app, name="notifications")


def _version_callback(value: bool) -> None:
    if value:
        try:
            ver = importlib.metadata.version("waypoint")
        except PackageNotFoundError:
            ver = "0.0.0"
        typer.echo(ver)
        raise typer.Exit()


@app.callback()
def _root(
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
    config: Annotated[
        str | None,
        typer.Option("--config", help="Path to waypoint.yaml.", metavar="PATH"),
    ] = None,
) -> None:
    # Stash the raw config path; commands resolve Settings lazily so `--help`
    # and shell completion don't read the config file.
    ctx.obj = {"config": config}


def _settings_from_arg(raw: str | None) -> Settings:
    return load_settings(Path(raw).expanduser() if raw else None)


def _settings_from_ctx(ctx: typer.Context) -> Settings:
    config = ctx.obj.get("config") if ctx.obj else None
    return _settings_from_arg(config)


@app.command()
def serve(
    ctx: typer.Context,
    host: Annotated[str | None, typer.Option(help="Bind host override.")] = None,
    port: Annotated[int | None, typer.Option(help="Bind port override.")] = None,
) -> None:
    """Run the API server."""
    settings = _settings_from_ctx(ctx)
    os.environ.update(cli_environment(settings))
    fastapi_app = create_app(settings)
    context = fastapi_app.state.context
    # Issue a local token the same-host `waypoint sessions` CLI (and the
    # personal assistant shelling out to it) can read without the password.
    # 0600 in the data dir; treat it as a secret.
    token_path = renew_cli_token(context.settings, context.tokens)
    typer.echo(f"wrote CLI token to {token_path}")
    bind_host = host or context.settings.host
    bind_port = port or context.settings.port
    # Cap graceful-shutdown so a stuck websocket can never hold uvicorn past
    # Ctrl+C. The first SIGINT triggers shutdown; any in-flight ws connection
    # that doesn't close on cancel within this window gets force-closed.
    uvicorn.run(
        fastapi_app,
        host=bind_host,
        port=bind_port,
        timeout_graceful_shutdown=5,
        log_config=redacted_log_config(),
    )


@app.command()
def doctor(ctx: typer.Context) -> None:
    """Report the resolved config path and discovered CLI binaries."""
    run_doctor(_settings_from_ctx(ctx))


@backends_app.callback()
def backends(ctx: typer.Context) -> None:
    """List backends and their capabilities (permission modes, approval decisions)."""
    if ctx.invoked_subcommand is not None:
        return
    _emit(_settings_from_ctx(ctx), lambda c: {"backends": c.list_backends()})


@backends_app.command("threads")
def backends_threads(
    ctx: typer.Context,
    backend: Annotated[str, typer.Argument()],
    launch_target_id: Annotated[
        str | None,
        typer.Option(
            help="Resolve importable threads for a specific launch target "
            "(e.g. a remote host or worktree)."
        ),
    ] = None,
    account_profile: Annotated[
        str | None,
        typer.Option(
            "--account-profile",
            help="Resolve importable threads for this account/config profile "
            "(agent backends that host profiles only; see `accounts list`).",
        ),
    ] = None,
) -> None:
    """List a backend's importable threads."""
    _emit(
        _settings_from_ctx(ctx),
        lambda c: {
            "threads": c.list_threads(
                backend,
                launch_target_id=launch_target_id,
                account_profile_id=account_profile,
            )
        },
    )


@app.command()
def models(
    ctx: typer.Context,
    backend: Annotated[
        str | None,
        typer.Argument(callback=_validate_backend, autocompletion=_complete_backend),
    ] = None,
    launch_target_id: Annotated[
        str | None,
        typer.Option(
            help="Resolve models for a specific launch target (e.g. a remote "
            "host or worktree) rather than the backend's default context."
        ),
    ] = None,
    include_hidden: Annotated[
        bool,
        typer.Option("--include-hidden", help="Include models the backend hides."),
    ] = False,
    account_profile: Annotated[
        str | None,
        typer.Option(
            "--account-profile",
            help="Resolve models for this account/config profile (agent "
            "backends that host profiles only; see `accounts list`).",
        ),
    ] = None,
) -> None:
    """List the models a backend offers (its ids, labels, and reasoning efforts).

    With no BACKEND, queries every selectable backend; a backend whose live
    model discovery is unavailable is reported with an ``error`` entry rather
    than failing the whole listing.
    """

    def run(c: WaypointClient) -> Any:
        if backend is not None:
            return c.list_models(
                backend,
                launch_target_id=launch_target_id,
                include_hidden=include_hidden,
                account_profile_id=account_profile,
            )
        catalogues: list[dict[str, Any]] = []
        for descriptor in c.list_backends():
            if descriptor["capabilities"].get("is_fallback_for_managed_launch"):
                continue
            backend_id = descriptor["id"]
            try:
                catalogues.append(
                    c.list_models(
                        backend_id,
                        launch_target_id=launch_target_id,
                        include_hidden=include_hidden,
                        account_profile_id=account_profile,
                    )
                )
            except WaypointError as exc:
                catalogues.append({"backend": backend_id, "error": str(exc)})
        return {"backends": catalogues}

    _emit(_settings_from_ctx(ctx), run)


@app.command()
def reset(
    ctx: typer.Context,
    yes: Annotated[
        bool,
        typer.Option(
            "--yes",
            help="Confirm destruction. Without this flag the command is a dry run.",
        ),
    ] = False,
) -> None:
    """Wipe runtime data (sessions, events, tokens, schedules, logs). Config is untouched."""
    run_reset(_settings_from_ctx(ctx), confirmed=yes)


@app.command()
def usage(
    ctx: typer.Context,
    refresh: Annotated[
        bool,
        typer.Option(
            "--refresh",
            help="POST /api/usage/refresh to pull fresh rate-limit data before "
            "returning the dashboard.",
        ),
    ] = False,
) -> None:
    """Show the usage dashboard (token usage, rate limits, cost per session)."""

    def run(c: WaypointClient) -> Any:
        if refresh:
            return c.refresh_usage()
        return c.get_usage()

    _emit(_settings_from_ctx(ctx), run)


@app.command()
def telemetry(
    ctx: typer.Context,
    preset: Annotated[
        str | None,
        typer.Option(help="Range preset: today|7d|30d|custom (default: 7d)."),
    ] = None,
    start: Annotated[
        str | None,
        typer.Option(help="Custom range start (YYYY-MM-DD or ISO datetime)."),
    ] = None,
    end: Annotated[
        str | None,
        typer.Option(help="Custom range end (YYYY-MM-DD or ISO datetime)."),
    ] = None,
    backend: Annotated[
        list[str] | None,
        typer.Option("--backend", help="Filter to this backend (repeatable)."),
    ] = None,
) -> None:
    """Show the telemetry overview (tokens, sessions, turns, alerts) for a range."""

    def run(c: WaypointClient) -> Any:
        return c.get_telemetry_overview(
            preset=preset, start=start, end=end, backends=backend
        )

    _emit(_settings_from_ctx(ctx), run)


@app.command("help")
def help_(
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emit the command tree as structured JSON."),
    ] = False,
) -> None:
    """Dump the entire CLI surface (all nested commands) in one call."""
    root = cast(click.Group, typer.main.get_command(app))
    commands = _walk_commands(root, "waypoint")
    if json_output:
        typer.echo(json.dumps(commands, indent=2))
    else:
        typer.echo(_render_help_text(commands))


def _run_client(settings: Settings, run: Callable[[WaypointClient], Any]) -> Any:
    """Run a call against the live server, mapping transport errors to exit 1."""
    try:
        with WaypointClient(settings) as client:
            return run(client)
    except WaypointError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1) from exc


def _emit(settings: Settings, run: Callable[[WaypointClient], Any]) -> None:
    """Run a client call against the live server and print the JSON result."""
    typer.echo(json.dumps(_run_client(settings, run), indent=2))


def _calling_session(client: WaypointClient) -> str | None:
    """The session whose shell this command runs in, or ``None`` outside one:
    ``$WAYPOINT_SESSION_ID``, else the one the agent's own shell variable names,
    for an agent whose sessions share one process."""
    if own := os.environ.get("WAYPOINT_SESSION_ID"):
        return own
    for plugin in get_registry().all():
        name = plugin.capabilities.shell_session_env_var
        if name and (native_id := os.environ.get(name)):
            if session_id := client.shell_session(plugin.id, native_id):
                return session_id
    return None


def _resolve_caller(ctx: typer.Context) -> str | None:
    return _run_client(_settings_from_ctx(ctx), _calling_session)


def _mine_session(ctx: typer.Context) -> str:
    """The session ``--mine`` stands for."""
    if session_id := _resolve_caller(ctx):
        return session_id
    raise typer.BadParameter(
        "--mine needs a Waypoint session; pass --spawned-by instead",
        param_hint="--mine",
    )


def _or_calling_session(ctx: typer.Context, value: str | None) -> str | None:
    """A session option left unset takes the caller's own session."""
    if value is not None or ctx.resilient_parsing:
        return value
    return _resolve_caller(ctx)


def _caller_option(*flags: str, help: str | None = None) -> Any:
    """An option that defaults to the session whose shell runs the command."""
    return typer.Option(
        *flags,
        envvar="WAYPOINT_SESSION_ID",
        callback=_or_calling_session,
        help=help,
    )


def _parse_answers(raw: str | None) -> list[dict[str, Any]] | None:
    if raw is None:
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise typer.BadParameter(f"--answers-json is not valid JSON: {exc}") from exc
    if not isinstance(parsed, list) or not all(
        isinstance(item, dict) for item in parsed
    ):
        raise typer.BadParameter("--answers-json must be a JSON array of objects")
    return parsed


def _parse_json_object(source: str) -> dict[str, Any]:
    try:
        raw = sys.stdin.read() if source == "-" else Path(source).read_text("utf-8")
    except OSError as exc:
        raise typer.BadParameter(f"--json could not read {source}: {exc}") from exc
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise typer.BadParameter(f"--json is not valid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise typer.BadParameter("--json must be a JSON object")
    return parsed


def _splice_inbox_attachment_blocks(
    blocks: list[Any], attachment_blocks: list[dict[str, Any]]
) -> list[Any]:
    """Insert ``--attach`` blocks immediately before the first interactive
    (question/approval) block, or append them when the item is non-interactive.
    JSON-authored blocks keep their explicit order; the uploaded blocks keep the
    given ``--attach`` order among themselves."""
    if not attachment_blocks:
        return blocks
    interactive = {"question", "approval"}
    idx = next(
        (
            i
            for i, block in enumerate(blocks)
            if isinstance(block, dict) and block.get("type") in interactive
        ),
        len(blocks),
    )
    return [*blocks[:idx], *attachment_blocks, *blocks[idx:]]


def _parse_meta(items: list[str] | None) -> dict[str, str]:
    metadata: dict[str, str] = {}
    for item in items or []:
        key, sep, value = item.partition("=")
        if not sep:
            raise typer.BadParameter(f"--meta expects key=value, got: {item}")
        metadata[key] = value
    return metadata


def _parse_launch_env(items: list[str] | None) -> dict[str, str]:
    env: dict[str, str] = {}
    for item in items or []:
        key, sep, value = item.partition("=")
        if not sep:
            raise typer.BadParameter(f"--launch-env expects KEY=VALUE, got: {item}")
        env[key] = value
    try:
        return validate_launch_env(env)
    except (TypeError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from exc


def _parse_tags(items: list[str] | None) -> dict[str, str]:
    """Parse ``--tag`` values into a dict. ``key=value`` sets a value; a bare
    ``key`` stores an empty value (matched by presence)."""
    tags: dict[str, str] = {}
    for item in items or []:
        key, _, value = item.partition("=")
        if not key:
            raise typer.BadParameter(f"--tag expects a key, got: {item}")
        tags[key] = value
    return tags


def _resolve_usage_selection(
    source: str | None, provider: str | None, account: str | None
) -> tuple[str | None, str | None, str | None]:
    """Validate the usage-limit-source flag combination for launch/schedule.

    Returns the (source, provider_id, account_key) to send, omitting them
    (``None``) when unset so a preset/server default still applies. Incomplete
    combinations fail with an actionable error rather than a silent drop."""
    if source is None:
        if provider is not None or account is not None:
            raise typer.BadParameter(
                "--usage-provider/--usage-provider-account require "
                "--usage-limit-source usage_provider",
                param_hint="--usage-limit-source",
            )
        return None, None, None
    if source == "plugin":
        if provider is not None or account is not None:
            raise typer.BadParameter(
                "--usage-limit-source plugin does not take a provider/account",
                param_hint="--usage-limit-source",
            )
        return "plugin", None, None
    if source == "usage_provider":
        if not provider or not account:
            raise typer.BadParameter(
                "--usage-limit-source usage_provider requires both "
                "--usage-provider and --usage-provider-account",
                param_hint="--usage-provider",
            )
        return "usage_provider", provider, account
    raise typer.BadParameter(
        f"invalid --usage-limit-source: {source!r} (use plugin or usage_provider)",
        param_hint="--usage-limit-source",
    )


_UsageProviderOption = Annotated[
    str | None,
    typer.Option("--usage-provider", help="Usage provider id (with 'usage_provider')."),
]
_UsageProviderAccountOption = Annotated[
    str | None,
    typer.Option(
        "--usage-provider-account",
        help="Opaque usage-provider account key (with 'usage_provider').",
    ),
]


_DURATION_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def _parse_duration(value: str) -> float:
    """Parse a duration like ``90s``/``5m``/``2h``/``1d`` (a bare number is
    seconds) into seconds."""
    text = value.strip().lower()
    if not text:
        raise typer.BadParameter("duration is empty")
    unit = _DURATION_UNITS.get(text[-1])
    number = text[:-1] if unit is not None else text
    try:
        seconds = float(number) * (unit if unit is not None else 1)
    except ValueError as exc:
        raise typer.BadParameter(f"invalid duration: {value}") from exc
    if seconds < 0:
        raise typer.BadParameter(f"duration must be non-negative: {value}")
    return seconds


def _last_activity(session: dict[str, Any]) -> datetime | None:
    """A session's last-activity timestamp, parsed from ``last_event_at``.

    Coerces a naive timestamp (e.g. a tz-less value from imported thread
    history) to UTC so it can be compared against an aware ``now``."""
    raw = session.get("last_event_at")
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _filter_idle(
    sessions: list[dict[str, Any]], idle_seconds: float
) -> list[dict[str, Any]]:
    """Keep sessions whose last activity is at least ``idle_seconds`` ago.
    Sessions with no parsable timestamp are treated as active (dropped)."""
    cutoff = datetime.now(UTC) - timedelta(seconds=idle_seconds)
    kept: list[dict[str, Any]] = []
    for session in sessions:
        last = _last_activity(session)
        if last is not None and last <= cutoff:
            kept.append(session)
    return kept


def _build_session_tree(sessions: list[dict[str, Any]], root_id: str) -> dict[str, Any]:
    """Nested spawn tree of ``sessions`` rooted at ``root_id``, one of their ids.

    Cycle-safe via a visited set so a self-referential or looped
    ``spawner_session_id`` can't recurse forever.
    """
    by_id = {s["id"]: s for s in sessions}
    children_map: dict[str, list[dict[str, Any]]] = {}
    for session in sessions:
        parent = session.get("spawner_session_id")
        if parent is not None:
            children_map.setdefault(parent, []).append(session)

    def node(session: dict[str, Any], seen: set[str]) -> dict[str, Any]:
        sid = session["id"]
        entry: dict[str, Any] = {
            "id": sid,
            "title": session.get("title"),
            "status": session.get("status"),
            "last_event_at": session.get("last_event_at"),
        }
        # Forward-compatible: surface tags when the server reports them.
        if "tags" in session:
            entry["tags"] = session["tags"]
        children: list[dict[str, Any]] = []
        for child in children_map.get(sid, []):
            if child["id"] in seen:
                continue
            seen.add(child["id"])
            children.append(node(child, seen))
        entry["children"] = children
        return entry

    return node(by_id[root_id], {root_id})


def compute_ready_tasks(cells: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Read-only view over the workqueue/crew ``task:``/``status:`` convention:
    the tasks that are pending and whose every dep is done.

    Follows the documented layout — ``deps=`` on the immutable ``task:<n>`` cell,
    ``state=`` on the mutable ``status:<n>`` cell — but tolerates both keys living
    on either cell (a one-cell layout after a metadata patch). A task is *ready*
    when its own state is ``todo``/unset and every id in its ``deps`` has state
    ``done``; a missing dep cell counts as not-done. Channels that don't follow
    the convention yield an empty list rather than an error.
    """
    meta_by_key = {
        cell["key"]: (cell.get("metadata") or {})
        for cell in cells
        if cell.get("key") is not None
    }
    text_by_key = {
        cell["key"]: cell.get("text", "")
        for cell in cells
        if cell.get("key") is not None
    }

    def meta_for(n: str) -> dict[str, Any]:
        # Merge task/status metadata so a key on either cell is seen.
        return {
            **meta_by_key.get(f"task:{n}", {}),
            **meta_by_key.get(f"status:{n}", {}),
        }

    def state_of(n: str) -> str:
        return str(meta_for(n).get("state", "") or "")

    task_numbers = sorted(
        (key.split(":", 1)[1] for key in meta_by_key if key.startswith("task:")),
        key=lambda n: (0, int(n)) if n.isdigit() else (1, 0),
    )
    ready: list[dict[str, Any]] = []
    for n in task_numbers:
        own_state = state_of(n)
        if own_state not in ("", "todo"):
            continue
        deps_raw = str(meta_for(n).get("deps", "") or "")
        deps = [d.strip() for d in deps_raw.split(",") if d.strip()]
        if all(state_of(dep) == "done" for dep in deps):
            ready.append(
                {"task": n, "text": text_by_key.get(f"task:{n}", ""), "deps": deps}
            )
    return ready


def parse_wait_until(raw: str | None) -> frozenset[str]:
    """Parse a comma-separated ``--until`` list into a set of valid statuses,
    plus ``awaiting_answer``.

    ``None`` yields the default terminal/idle set; unknown statuses are an
    error so a typo never blocks forever.
    """
    if raw is None:
        return WAIT_DEFAULT_STATUSES
    requested = {item.strip() for item in raw.split(",") if item.strip()}
    if not requested:
        raise typer.BadParameter("--until needs at least one status")
    unknown = sorted(
        requested - {str(status) for status in SessionStatus} - {WAIT_AWAITING_ANSWER}
    )
    if unknown:
        raise typer.BadParameter(
            f"--until has unknown status(es): {', '.join(unknown)}"
        )
    return frozenset(requested)


def reached_wait_status(
    session: Mapping[str, Any], until: frozenset[str]
) -> str | None:
    """The session's status when it satisfies ``until``, else ``None``."""
    status = session.get("status")
    if not isinstance(status, str):
        return None
    if status in until:
        return status
    if (
        WAIT_AWAITING_ANSWER in until
        and status == SessionStatus.WAITING_INPUT
        and session.get("awaiting_answer")
    ):
        return status
    return None


def exit_code_for_wait(status: str | None) -> int:
    """Map a ``sessions wait`` outcome to a process exit code.

    ``None`` means the timeout elapsed (124); ``error`` is a failure (1);
    every other reached status is success (0), so shell ``&&`` chains compose.
    """
    if status is None:
        return WAIT_TIMEOUT_EXIT_CODE
    if status == SessionStatus.ERROR:
        return 1
    return 0


def _emit_ndjson(payload: Any) -> None:
    """Write one compact JSON object per line and flush.

    The streaming counterpart to ``_emit``'s single pretty-printed blob; used
    by ``sessions events --follow`` so each event is consumable as it arrives.
    """
    print(json.dumps(payload, separators=(",", ":")), flush=True)


def parse_inbox_wait_until(raw: str | None) -> frozenset[str]:
    """Parse the inbox ``--until`` list into ``{resolved, update}``.

    Distinct from ``parse_wait_until`` (which validates session statuses);
    ``None`` defaults to ``resolved`` — the final gate.
    """
    if raw is None:
        return frozenset({"resolved"})
    requested = {item.strip() for item in raw.split(",") if item.strip()}
    if not requested:
        raise typer.BadParameter("--until needs one of: resolved, update")
    unknown = sorted(requested - INBOX_WAIT_UNTIL_CHOICES)
    if unknown:
        raise typer.BadParameter(f"--until has unknown value(s): {', '.join(unknown)}")
    return frozenset(requested)


class _InboxWaitClient(Protocol):
    """The slice of ``WaypointClient`` the wait engine needs (so tests can
    substitute a fake without depending on the whole client)."""

    def stream_inbox_envelopes(self, item_id: str) -> AsyncIterator[dict[str, Any]]: ...

    def get_inbox(self, item_id: str) -> dict[str, Any]: ...


class _InboxWaitResult(NamedTuple):
    outcome: str  # resolved | update | gone | timeout
    item: dict[str, Any] | None


def inbox_wait_exit_code(outcome: str) -> int:
    if outcome == "timeout":
        return WAIT_TIMEOUT_EXIT_CODE
    if outcome == "gone":
        return INBOX_GONE_EXIT_CODE
    return 0


def _inbox_condition_met(
    item: dict[str, Any], until: frozenset[str], baseline: int
) -> str | None:
    """Return the satisfied outcome (``resolved``/``update``) or ``None``.

    Evaluated against a snapshot — including the hydration frame — so an
    already-satisfied wait returns immediately instead of hanging.
    """
    if "resolved" in until and item.get("status") == "resolved":
        return "resolved"
    if "update" in until and int(item.get("version", 0)) > baseline:
        return "update"
    return None


def _resolve_baseline(baseline: list[int | None], item: dict[str, Any]) -> int:
    # First observed frame (WS hydration or first poll) fixes the ``update``
    # baseline so it never self-triggers, and — because the holder is shared —
    # a change seen by the WS path survives a WS→poll handoff instead of being
    # re-baselined off a fresh fetch.
    current = baseline[0]
    if current is None:
        current = int(item.get("version", 0))
        baseline[0] = current
    return current


async def _await_inbox_via_ws(
    client: _InboxWaitClient,
    item_id: str,
    until: frozenset[str],
    baseline: list[int | None],
) -> _InboxWaitResult | None:
    """Block on the per-item WS stream until the condition is met or the item
    is deleted. Returns ``None`` if the stream cannot connect (caller polls)."""
    try:
        async for envelope in client.stream_inbox_envelopes(item_id):
            if envelope.get("type") != "inbox_update":
                continue
            payload = envelope.get("payload", {})
            if payload.get("deleted"):
                return _InboxWaitResult("gone", None)
            item = payload.get("item")
            if not isinstance(item, dict):
                continue
            outcome = _inbox_condition_met(
                item, until, _resolve_baseline(baseline, item)
            )
            if outcome is not None:
                return _InboxWaitResult(outcome, item)
    except (OSError, WebSocketException):
        return None
    return None


async def _await_inbox_via_poll(
    client: _InboxWaitClient,
    item_id: str,
    until: frozenset[str],
    baseline: list[int | None],
) -> _InboxWaitResult:
    while True:
        try:
            # Off the loop: get_inbox is sync httpx, so an inline call would
            # block asyncio.timeout from firing.
            item = await asyncio.to_thread(client.get_inbox, item_id)
        except WaypointError as exc:
            if exc.status_code == 404:
                return _InboxWaitResult("gone", None)
            if exc.status_code is not None and 400 <= exc.status_code < 500:
                raise  # a genuine client error (e.g. 401) — don't spin on it
            # Transient (connection refused → status_code None, or a 5xx while
            # the backend restarts): a checkpoint is a durable gate, so keep
            # polling within the --timeout budget instead of aborting the wait.
            await asyncio.sleep(WAIT_POLL_INTERVAL_SECONDS)
            continue
        outcome = _inbox_condition_met(item, until, _resolve_baseline(baseline, item))
        if outcome is not None:
            return _InboxWaitResult(outcome, item)
        await asyncio.sleep(WAIT_POLL_INTERVAL_SECONDS)


async def _wait_for_inbox(
    client: _InboxWaitClient,
    item_id: str,
    until: frozenset[str],
    since: int | None,
    timeout: float | None,
) -> _InboxWaitResult:
    """Block until the item meets ``until``, is deleted (``gone``), or times out.

    Prefers the WS stream, falling back to polling if it cannot connect. The
    ``update`` baseline is shared across both paths so a version bump seen just
    before a WS drop is still reported after the poll takeover.
    """
    baseline: list[int | None] = [since]
    try:
        async with asyncio.timeout(timeout):
            streamed = await _await_inbox_via_ws(client, item_id, until, baseline)
            if streamed is not None:
                return streamed
            return await _await_inbox_via_poll(client, item_id, until, baseline)
    except TimeoutError:
        try:
            item: dict[str, Any] | None = await asyncio.to_thread(
                client.get_inbox, item_id
            )
        except WaypointError:
            item = None
        return _InboxWaitResult("timeout", item)


class _BoardWaitClient(Protocol):
    """The slice of ``WaypointClient`` the board-wait engine needs."""

    def stream_global_envelopes(self) -> AsyncIterator[dict[str, Any]]: ...

    def list_board_channels(self) -> list[dict[str, Any]]: ...

    def read_board(
        self, channel: str, *, since: int | None = ..., key: str | None = ...
    ) -> list[dict[str, Any]]: ...


class _BoardWaitResult(NamedTuple):
    outcome: str  # changed | timeout
    channel: str | None
    entries: list[dict[str, Any]]


def _board_channel_matches(channel: str, globs: list[str]) -> bool:
    return any(fnmatch.fnmatch(channel, glob) for glob in globs)


async def _resolve_board_since(
    client: _BoardWaitClient, globs: list[str], since: int | None
) -> int:
    # Fix the baseline at the highest current entry id across watched channels
    # so an already-present post never self-triggers the wait (board ids are
    # globally monotonic, so one cursor spans channels).
    if since is not None:
        return since
    channels = await asyncio.to_thread(client.list_board_channels)
    highest = 0
    for channel in channels:
        name = channel.get("channel")
        if not isinstance(name, str) or not _board_channel_matches(name, globs):
            continue
        for entry in await asyncio.to_thread(client.read_board, name):
            eid = entry.get("id")
            if isinstance(eid, int) and eid > highest:
                highest = eid
    return highest


async def _board_scan(
    client: _BoardWaitClient, globs: list[str], since: int
) -> _BoardWaitResult | None:
    """Return the first watched channel with an entry past ``since``, else None."""
    channels = await asyncio.to_thread(client.list_board_channels)
    for channel in channels:
        name = channel.get("channel")
        if not isinstance(name, str) or not _board_channel_matches(name, globs):
            continue
        entries = await asyncio.to_thread(client.read_board, name, since=since)
        if entries:
            return _BoardWaitResult("changed", name, entries)
    return None


async def _await_board_via_ws(
    client: _BoardWaitClient, globs: list[str], since: int
) -> _BoardWaitResult | None:
    """Block on the global stream until a matching change confirms via re-read.

    Returns ``None`` if the stream cannot connect (caller polls). The frame is
    content-free, so every candidate is confirmed by an explicit re-read."""
    try:
        async for envelope in client.stream_global_envelopes():
            if envelope.get("type") != "board_update":
                continue
            channel = envelope.get("payload", {}).get("channel")
            # A concrete channel must match a glob; a broad change (``None``)
            # always triggers a re-scan.
            if isinstance(channel, str) and not _board_channel_matches(channel, globs):
                continue
            result = await _board_scan(client, globs, since)
            if result is not None:
                return result
    except (OSError, WebSocketException):
        return None
    return None


async def _await_board_via_poll(
    client: _BoardWaitClient, globs: list[str], since: int
) -> _BoardWaitResult:
    while True:
        try:
            result = await _board_scan(client, globs, since)
        except WaypointError as exc:
            if exc.status_code is not None and 400 <= exc.status_code < 500:
                raise  # a genuine client error (e.g. 401) — don't spin on it
            result = None  # transient (server restarting) — keep polling
        if result is not None:
            return result
        await asyncio.sleep(WAIT_POLL_INTERVAL_SECONDS)


async def _wait_for_board(
    client: _BoardWaitClient,
    globs: list[str],
    since: int | None,
    timeout: float | None,
) -> _BoardWaitResult:
    """Block until a watched channel gets a new entry, or ``timeout`` elapses.

    Prefers the global WS stream, falling back to polling. An already-present
    change (relative to an explicit ``--since``) returns immediately.
    """
    try:
        async with asyncio.timeout(timeout):
            effective_since = await _resolve_board_since(client, globs, since)
            initial = await _board_scan(client, globs, effective_since)
            if initial is not None:
                return initial
            streamed = await _await_board_via_ws(client, globs, effective_since)
            if streamed is not None:
                return streamed
            return await _await_board_via_poll(client, globs, effective_since)
    except TimeoutError:
        return _BoardWaitResult("timeout", None, [])


async def _await_status_via_ws(
    client: WaypointClient, session_id: str, until: frozenset[str]
) -> tuple[dict[str, Any], str] | None:
    """Block on the WS stream until a status in ``until`` is seen.

    Returns the final session and its status, or ``None`` if the stream cannot
    connect or closes first, so the caller can fall back to polling.
    """
    try:
        async for envelope in client.stream_session_envelopes(session_id):
            if session_status_from_envelope(envelope) is None:
                continue
            session = envelope["payload"]["session"]
            if (status := reached_wait_status(session, until)) is not None:
                return session, status
    except (OSError, WebSocketException):
        return None
    return None


async def _await_status_via_poll(
    client: WaypointClient, session_id: str, until: frozenset[str]
) -> tuple[dict[str, Any], str]:
    while True:
        # Off the event loop: get_session is sync httpx, so running it inline
        # would block asyncio.timeout from firing until the request returned.
        session = await asyncio.to_thread(client.get_session, session_id)
        if (status := reached_wait_status(session, until)) is not None:
            return session, status
        await asyncio.sleep(WAIT_POLL_INTERVAL_SECONDS)


async def _wait_for_session(
    client: WaypointClient,
    session_id: str,
    until: frozenset[str],
    timeout: float | None,
) -> tuple[dict[str, Any], str | None]:
    """Block until the session reaches ``until`` or ``timeout`` elapses.

    Prefers the WS stream and falls back to polling if it cannot connect.
    Returns the final session plus the reached status, or a ``None`` status on
    timeout (the caller maps that to exit code 124).
    """
    try:
        async with asyncio.timeout(timeout):
            streamed = await _await_status_via_ws(client, session_id, until)
            if streamed is not None:
                return streamed
            return await _await_status_via_poll(client, session_id, until)
    except TimeoutError:
        session = await asyncio.to_thread(client.get_session, session_id)
        return session, None


async def _follow_events_fleet(
    settings: Settings,
    session_ids: list[str],
    *,
    spawned_by: str | None,
    mine: bool,
    filter_type: str | None,
) -> None:
    """Stream event envelopes as NDJSON across one or more sessions.

    Each output line is a compact JSON envelope; multi-session output adds a
    ``session_id`` key to disambiguate. Stops when all tracked sessions reach
    a terminal status or SIGINT fires.
    """
    try:
        with WaypointClient(settings) as client:
            extra_ids: list[str] = []
            my_id = await asyncio.to_thread(_calling_session, client) if mine else None
            for parent in filter(None, (spawned_by, my_id)):
                children = await asyncio.to_thread(
                    client.list_sessions, spawned_by=parent
                )
                extra_ids += [s["id"] for s in children]

            # Deduplicate while preserving order.
            seen: set[str] = set()
            all_ids: list[str] = []
            for sid in session_ids + extra_ids:
                if sid not in seen:
                    seen.add(sid)
                    all_ids.append(sid)

            if not all_ids:
                typer.echo("error: no sessions to follow", err=True)
                raise typer.Exit(code=1)

            if len(all_ids) == 1:
                sid = all_ids[0]
                async for envelope in client.stream_session_envelopes(sid):
                    if is_event_envelope(envelope):
                        kind = envelope.get("payload", {}).get("event", {}).get("kind")
                        if filter_type is None or kind == filter_type:
                            _emit_ndjson(envelope)
                    if (
                        session_status_from_envelope(envelope)
                        in FOLLOW_TERMINAL_STATUSES
                    ):
                        break
                return

            # Multiple sessions: merge streams, prefix each line with session_id.
            queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

            async def _stream_one(sid: str) -> None:
                try:
                    async for envelope in client.stream_session_envelopes(sid):
                        if is_event_envelope(envelope):
                            await queue.put({"session_id": sid, **envelope})
                        if (
                            session_status_from_envelope(envelope)
                            in FOLLOW_TERMINAL_STATUSES
                        ):
                            break
                except (WaypointError, OSError, WebSocketException):
                    pass
                finally:
                    await queue.put(None)

            tasks = [asyncio.create_task(_stream_one(sid)) for sid in all_ids]
            remaining = len(all_ids)
            try:
                while remaining > 0:
                    item = await queue.get()
                    if item is None:
                        remaining -= 1
                    else:
                        kind = item.get("payload", {}).get("event", {}).get("kind")
                        if filter_type is None or kind == filter_type:
                            _emit_ndjson(item)
            finally:
                for task in tasks:
                    task.cancel()

    except (WaypointError, OSError, WebSocketException) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1) from exc


async def _wait_sessions_concurrent(
    client: WaypointClient,
    session_ids: list[str],
    until: frozenset[str],
    timeout: float | None,
    *,
    first_wins: bool,
) -> list[tuple[dict[str, Any], str | None]]:
    """Wait for all sessions (or the first one) to reach ``until`` or timeout.

    Returns a list of ``(session, status)`` pairs.  ``status`` is ``None`` when
    the session's slot timed out before reaching the target set.
    """
    tasks = [
        asyncio.create_task(_wait_for_session(client, sid, until, None))
        for sid in session_ids
    ]
    try:
        async with asyncio.timeout(timeout):
            if first_wins:
                done, pending = await asyncio.wait(
                    tasks, return_when=asyncio.FIRST_COMPLETED
                )
                for t in pending:
                    t.cancel()
                first = next(iter(done))
                try:
                    return [first.result()]
                except Exception:
                    session = await asyncio.to_thread(
                        client.get_session, session_ids[0]
                    )
                    return [(session, None)]
            else:
                pairs = await asyncio.gather(*tasks, return_exceptions=True)
                results: list[tuple[dict[str, Any], str | None]] = []
                for i, pair in enumerate(pairs):
                    if isinstance(pair, BaseException):
                        try:
                            session = await asyncio.to_thread(
                                client.get_session, session_ids[i]
                            )
                        except Exception:
                            session = {"id": session_ids[i]}
                        results.append((session, None))
                    else:
                        results.append(pair)
                return results
    except TimeoutError:
        for t in tasks:
            t.cancel()
        results = []
        for sid in session_ids:
            try:
                session = await asyncio.to_thread(client.get_session, sid)
            except Exception:
                session = {"id": sid}
            results.append((session, None))
        return results


@sessions_app.command("list")
def sessions_list(
    ctx: typer.Context,
    spawned_by: Annotated[
        str | None,
        typer.Option(
            "--spawned-by", help="Return only sessions spawned by this session id."
        ),
    ] = None,
    mine: Annotated[
        bool,
        typer.Option(
            "--mine",
            help="Return only sessions spawned by this session.",
        ),
    ] = False,
    tag: Annotated[
        list[str] | None,
        typer.Option(
            "--tag",
            help="Keep only sessions matching key=value (exact) or a bare key "
            "(present). Repeatable; all must match.",
        ),
    ] = None,
    recursive: Annotated[
        bool,
        typer.Option(
            "--recursive",
            "-r",
            help="With --spawned-by/--mine, include the whole spawn subtree "
            "(transitive descendants), not just direct children.",
        ),
    ] = False,
    idle_for: Annotated[
        str | None,
        typer.Option(
            "--idle-for",
            help="Keep only sessions idle at least this long (e.g. 30m, 2h, 1d), "
            "measured from last activity.",
        ),
    ] = None,
    server: Annotated[
        str | None,
        typer.Option(
            "--server",
            help="List the sessions of a linked server (name or id) instead, each "
            "with the id@server address the other commands take.",
        ),
    ] = None,
) -> None:
    """List all sessions."""
    if server is not None:
        if mine or spawned_by is not None or recursive:
            raise typer.BadParameter(
                "a link does not list by who spawned a session", param_hint="--server"
            )
        _list_linked(ctx, server, tag, idle_for)
        return
    if mine:
        spawned_by = _mine_session(ctx)
    if recursive and spawned_by is None:
        raise typer.BadParameter(
            "--recursive requires --spawned-by or --mine",
            param_hint="--recursive",
        )
    idle_seconds = _parse_duration(idle_for) if idle_for is not None else None

    def _run(c: WaypointClient) -> dict[str, Any]:
        sessions = c.list_sessions(spawned_by=spawned_by, tags=tag, recursive=recursive)
        if idle_seconds is not None:
            sessions = _filter_idle(sessions, idle_seconds)
        return {"sessions": sessions}

    _emit(_settings_from_ctx(ctx), _run)


@servers_app.command("list")
def servers_list(ctx: typer.Context) -> None:
    """List the linked servers: which way each link goes, and what it allows.

    ``outgoing`` is this server reaching that one, ``incoming`` that one reaching
    this one. Of each, ``read`` is whether it may read conversations and
    ``reopen`` whether its message reopens an ended session. Links are made,
    changed and removed in the app.
    """
    _emit(_settings_from_ctx(ctx), lambda c: c.list_links())


@sessions_app.command("show")
def sessions_show(
    ctx: typer.Context, session_id: Annotated[str, typer.Argument()]
) -> None:
    """Show one session, given by id, or by id@server for a linked server's."""
    local_id, server = split_address(session_id)

    def _run(c: WaypointClient) -> dict[str, Any]:
        if server is None:
            return {"session": c.get_session(session_id)}
        return {"session": _addressed(c.linked_session(server, local_id), server)}

    _emit(_settings_from_ctx(ctx), _run)


@sessions_app.command("tag")
def sessions_tag(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
    set_: Annotated[
        list[str] | None,
        typer.Option(
            "--set",
            help="Set a tag as key=value (or a bare key). Repeatable.",
        ),
    ] = None,
    unset: Annotated[
        list[str] | None,
        typer.Option("--unset", help="Remove a tag key. Repeatable."),
    ] = None,
) -> None:
    """Add or remove tags on an existing session."""
    if not set_ and not unset:
        raise typer.BadParameter("provide --set and/or --unset.")
    set_tags = _parse_tags(set_)

    def _run(c: WaypointClient) -> dict[str, Any]:
        return {
            "session": c.set_session_tags(
                session_id, set_tags=set_tags, unset=list(unset or [])
            )
        }

    _emit(_settings_from_ctx(ctx), _run)


@sessions_app.command("tree")
def sessions_tree(
    ctx: typer.Context, session_id: Annotated[str, typer.Argument()]
) -> None:
    """Show the spawn subtree rooted at a session (reconstructed from the server)."""
    _require_local(session_id)

    def _run(c: WaypointClient) -> dict[str, Any]:
        root = c.find_session(session_id)
        if root is None:
            typer.echo(f"error: no session with id '{session_id}'", err=True)
            raise typer.Exit(code=1)
        spawned = c.list_sessions(spawned_by=session_id, recursive=True)
        return {"tree": _build_session_tree([root, *spawned], session_id)}

    _emit(_settings_from_ctx(ctx), _run)


@sessions_app.command("events")
def sessions_events(
    ctx: typer.Context,
    session_ids: Annotated[list[str] | None, typer.Argument()] = None,
    messages: Annotated[int | None, typer.Option()] = None,
    before_sequence: Annotated[int | None, typer.Option()] = None,
    follow: Annotated[
        bool,
        typer.Option(
            "--follow",
            "-f",
            help="Stream new event envelopes as NDJSON (one per line) until a "
            "terminal status or Ctrl+C, instead of printing the transcript.",
        ),
    ] = False,
    spawned_by: Annotated[
        str | None,
        typer.Option(
            "--spawned-by",
            help="(--follow only) Also follow sessions whose spawner_session_id "
            "matches this id.",
        ),
    ] = None,
    mine: Annotated[
        bool,
        typer.Option(
            "--mine",
            help="(--follow only) Also follow sessions spawned by this session.",
        ),
    ] = False,
    filter_type: Annotated[
        str | None,
        typer.Option(
            "--filter",
            help="(--follow only) Print only events whose kind matches this value "
            "(e.g. approval_request, agent_output).",
        ),
    ] = None,
    coalesce: Annotated[
        bool,
        typer.Option(
            "--coalesce",
            "-c",
            help="(--no-follow only) Coalesce streaming deltas into logical events.",
        ),
    ] = False,
    compact: Annotated[
        bool,
        typer.Option(
            "--compact",
            help=(
                "Print a compact agent-readable event view without raw backend "
                "metadata. Implies --coalesce and cannot be combined with --follow."
            ),
        ),
    ] = False,
) -> None:
    """Show a session's transcript, or stream live events with --follow.

    Pass one or more SESSION_IDs, or use --spawned-by / --mine with --follow
    to resolve the set dynamically from the running server.
    """
    if compact and follow:
        typer.echo("error: --compact is not supported with --follow yet", err=True)
        raise typer.Exit(code=1)

    if follow:
        _require_local(*session_ids or [])
        try:
            asyncio.run(
                _follow_events_fleet(
                    _settings_from_ctx(ctx),
                    list(session_ids or []),
                    spawned_by=spawned_by,
                    mine=mine,
                    filter_type=filter_type,
                )
            )
        except KeyboardInterrupt:
            pass
        return

    # Non-follow: exactly one session id required.
    if not session_ids or len(session_ids) != 1:
        typer.echo(
            "error: exactly one SESSION_ID is required without --follow", err=True
        )
        raise typer.Exit(code=1)
    session_id = session_ids[0]

    def _get_and_process(c: WaypointClient) -> dict[str, Any]:
        page = _events_page(c, session_id, messages, before_sequence)
        if coalesce or compact:
            from waypoint.events import coalesce_events

            page["events"] = coalesce_events(page["events"])
        if compact:
            return _compact_events_page(page)
        return page

    _emit(
        _settings_from_ctx(ctx),
        _get_and_process,
    )


def _require_local(*session_ids: str) -> None:
    """Refuse a command that a link does not allow, given a linked address."""
    if any(split_address(each)[1] is not None for each in session_ids):
        typer.echo(f"error: {LINK_REFUSAL}", err=True)
        raise typer.Exit(code=1)


def _events_page(
    client: WaypointClient,
    session_id: str,
    messages: int | None,
    before_sequence: int | None = None,
) -> dict[str, Any]:
    """A page of a session's events, here or, for ``id@server``, over a link."""
    local_id, server = split_address(session_id)
    if server is None:
        return client.get_events(
            session_id, messages=messages, before_sequence=before_sequence
        )
    return client.linked_events(
        server, local_id, messages=messages, before_sequence=before_sequence
    )


def _addressed(session: dict[str, Any], server: str) -> dict[str, Any]:
    """A linked server's session with the ids written as addresses."""
    addressed = {**session, "id": f"{session['id']}@{server}"}
    if parent := session.get("spawner_session_id"):
        addressed["spawner_session_id"] = f"{parent}@{server}"
    return addressed


def _list_linked(
    ctx: typer.Context, server: str, tags: list[str] | None, idle_for: str | None
) -> None:
    idle_seconds = _parse_duration(idle_for) if idle_for is not None else None

    def _run(c: WaypointClient) -> dict[str, Any]:
        sessions = c.linked_sessions(server)
        if tags:
            sessions = [
                session
                for session in sessions
                if session_matches_tag_filters(session.get("tags") or {}, tags)
            ]
        if idle_seconds is not None:
            sessions = _filter_idle(sessions, idle_seconds)
        return {"sessions": [_addressed(session, server) for session in sessions]}

    _emit(_settings_from_ctx(ctx), _run)


def _send_over_link(
    ctx: typer.Context,
    server: str,
    session_id: str,
    text: str,
    sender_session_id: str | None,
    message_id: str,
    reply: bool | None,
) -> None:
    outcome = _run_client(
        _settings_from_ctx(ctx),
        lambda c: c.linked_send(
            server,
            session_id,
            text,
            message_id=message_id,
            sender_session_id=sender_session_id,
            reply=reply,
        ),
    )
    result = {
        "id": f"{session_id}@{server}",
        "message_id": message_id,
        **{key: value for key, value in outcome.items() if value is not None},
    }
    typer.echo(json.dumps({"session": result}, indent=2))
    match outcome["send"]:
        case "failed":
            raise typer.Exit(code=1)
        case "unknown":
            typer.echo(
                "The message may have arrived. Repeat it only with "
                f"--message-id {message_id}, so it is not delivered twice.",
                err=True,
            )
            raise typer.Exit(code=3)


def _conversation_events(events_page: dict[str, Any]) -> list[dict[str, Any]]:
    visible = {"user_input", "agent_output"}
    return [event for event in events_page["events"] if event.get("kind") in visible]


_COMPACT_METADATA_KEYS: dict[str, str] = {
    "item_id": "item_id",
    "item_type": "item_type",
    "tool_name": "tool",
    "status": "status",
    "approval_id": "approval_id",
    "question_id": "question_id",
    "plan_item_id": "plan_item_id",
    "plan_decision": "plan_decision",
}


def _lift_compact_metadata(event: dict[str, Any], target: dict[str, Any]) -> None:
    metadata = event.get("metadata")
    if not isinstance(metadata, dict):
        return
    for source, dest in _COMPACT_METADATA_KEYS.items():
        value = metadata.get(source)
        if value not in (None, ""):
            target[dest] = value


def _compact_event(event: dict[str, Any]) -> dict[str, Any]:
    compact: dict[str, Any] = {
        "seq": event.get("sequence"),
        "kind": event.get("kind"),
        "text": event.get("text", ""),
    }
    _lift_compact_metadata(event, compact)
    return {key: value for key, value in compact.items() if value is not None}


def _compact_message(event: dict[str, Any]) -> dict[str, Any]:
    role = "user" if event.get("kind") == "user_input" else "assistant"
    compact: dict[str, Any] = {
        "seq": event.get("sequence"),
        "role": role,
        "text": event.get("text", ""),
    }
    metadata = event.get("metadata")
    if event.get("kind") == "agent_output" and isinstance(metadata, dict):
        item_id = metadata.get("item_id")
        if item_id not in (None, ""):
            compact["item_id"] = item_id
    return {key: value for key, value in compact.items() if value is not None}


def _compact_events_page(events_page: dict[str, Any]) -> dict[str, Any]:
    compact: dict[str, Any] = {
        "events": [_compact_event(event) for event in events_page["events"]]
    }
    if "has_more" in events_page:
        compact["has_more"] = events_page["has_more"]
    return compact


def _compact_transcript_page(events_page: dict[str, Any]) -> dict[str, Any]:
    compact: dict[str, Any] = {
        "messages": [
            _compact_message(event) for event in _conversation_events(events_page)
        ]
    }
    if "has_more" in events_page:
        compact["has_more"] = events_page["has_more"]
    return compact


@sessions_app.command("wait")
def sessions_wait(
    ctx: typer.Context,
    session_ids: Annotated[list[str], typer.Argument()],
    until: Annotated[
        str | None,
        typer.Option(
            "--until",
            help="Comma-separated statuses to wait for. Defaults to "
            "idle,waiting_input,exited,error. awaiting_answer matches "
            "waiting_input only when the session's turn ended on its own "
            "open question.",
        ),
    ] = None,
    timeout: Annotated[
        float | None,
        typer.Option("--timeout", help="Give up after this many seconds (exit 124)."),
    ] = None,
    any_: Annotated[
        bool,
        typer.Option(
            "--any",
            help="Return as soon as the first session reaches the until-set "
            "(default: wait for ALL).",
        ),
    ] = False,
) -> None:
    """Block until one or more sessions reach a terminal/idle status.

    With a single id emits ``{"session": {...}}``; with multiple ids emits
    ``{"sessions": [...]}``.  Exits with a status-mapped code (error=1,
    timeout=124, otherwise 0) so it composes in shell ``&&`` chains.  Prefers
    the WS stream, falling back to polling if it cannot connect.
    """
    if not session_ids:
        typer.echo("error: provide at least one SESSION_ID", err=True)
        raise typer.Exit(code=1)
    _require_local(*session_ids)

    until_set = parse_wait_until(until)
    outcome_statuses: list[str | None] = []

    def run(c: WaypointClient) -> dict[str, Any]:
        pairs = asyncio.run(
            _wait_sessions_concurrent(
                c, session_ids, until_set, timeout, first_wins=any_
            )
        )
        outcome_statuses.extend(status for _, status in pairs)
        if len(session_ids) == 1:
            session, _ = pairs[0]
            return {"session": session}
        return {"sessions": [session for session, _ in pairs]}

    _emit(_settings_from_ctx(ctx), run)

    if any(s is None for s in outcome_statuses):
        raise typer.Exit(code=WAIT_TIMEOUT_EXIT_CODE)
    if any(s == SessionStatus.ERROR for s in outcome_statuses):
        raise typer.Exit(code=1)


def _worktree_request(branch: str, base: str | None, cwd: str) -> WorktreeRequest:
    """The worktree to ask the server for, in the repository ``cwd`` names."""
    if not branch:
        raise typer.BadParameter("a branch name is required", param_hint="--worktree")
    # The server would resolve a relative path against its own directory.
    if not cwd.startswith(("/", "~")):
        cwd = str(Path(cwd).resolve())
    return {"repo": cwd, "branch": branch, "base": base}


def _worktree_launch_error(exc: WaypointError) -> WaypointError:
    """A refused worktree launch, as one sentence."""
    # A server that predates worktrees ignores the field and asks for the
    # ``cwd`` that a worktree request leaves out.
    if exc.status_code in (400, 422) and all(
        word in str(exc) for word in ("cwd", "Field required")
    ):
        message = (
            "this server cannot make worktrees, so nothing was started: upgrade it, "
            "or make the worktree yourself and pass it as --cwd without --worktree"
        )
    else:
        message = exc.detail or str(exc)
    return WaypointError(message, status_code=exc.status_code)


def _warn_unknown_model(
    client: WaypointClient,
    backend: str,
    model: str,
    launch_target_id: str | None,
) -> None:
    """Warn (never block) when ``--model`` isn't in the backend's catalogue.

    A wrong id spawns fine and only dies on the first turn, so surfacing it
    here gives a fast hint. Backends accept free-text ids, so this only warns;
    if discovery is unavailable the check is skipped rather than guessed.
    """
    try:
        catalog = client.list_models(backend, launch_target_id=launch_target_id)
    except WaypointError:
        return
    ids = {
        model_id
        for m in catalog.get("models", [])
        for model_id in (m.get("id"), *m.get("equivalent_ids", []))
        if model_id
    }
    if not ids or model in ids:
        return
    if catalog.get("supports_free_text"):
        tail = (
            "the backend accepts free-text ids, but confirm the worker survives "
            "its first turn"
        )
    else:
        tail = "it will likely be rejected on the first turn"
    typer.echo(
        f"warning: model {model!r} is not among {backend}'s advertised models "
        f"({', '.join(sorted(ids))}); {tail}.",
        err=True,
    )


def _validate_launch_permission_mode(
    client: WaypointClient, backend: str, mode: str
) -> None:
    """Validate a launch-time ``--permission-mode`` against the chosen backend.

    Mirrors ``_validate_permission_mode`` but for session creation: the mode is
    a launch flag, not an in-place change, so it checks the agent's advertised
    ``permission_modes`` vocabulary without requiring inline-set support. A
    backend that advertises no modes is left to the server to reject.
    """
    descriptor = next(
        (b for b in client.list_backends() if b.get("id") == backend), None
    )
    if descriptor is None:
        return
    caps = descriptor.get("capabilities", {})
    valid = [spec["id"] for spec in caps.get("permission_modes", [])]
    if valid and mode not in valid:
        raise typer.BadParameter(
            f"unknown permission mode {mode!r} for backend {backend!r}; "
            f"choose one of: {', '.join(valid)}",
            param_hint="--permission-mode",
        )


def _preset_spec_for_warnings(
    client: WaypointClient, preset_ref: str | None, use_default: bool
) -> dict[str, Any]:
    """Fetch the applicable preset's redacted spec, for computing the effective
    launch values the model/permission warnings run against.

    Best-effort only: any discovery failure yields ``{}`` so warnings degrade to
    the explicit-flag behavior instead of erroring."""
    try:
        if preset_ref is not None:
            preset = client.get_session_preset(preset_ref)
        elif use_default:
            listing = client.list_session_presets()
            default_id = listing.get("default_preset_id")
            if not default_id:
                return {}
            preset = client.get_session_preset(default_id)
        else:
            return {}
    except WaypointError:
        return {}
    spec = preset.get("spec")
    return spec if isinstance(spec, dict) else {}


@sessions_app.command("start")
def sessions_start(
    ctx: typer.Context,
    backend: Annotated[
        str | None,
        typer.Option(callback=_validate_backend, autocompletion=_complete_backend),
    ] = None,
    cwd: Annotated[
        str | None, typer.Option(help="Working directory for the session.")
    ] = None,
    preset: Annotated[
        str | None,
        typer.Option(
            "--preset",
            help="Apply a session preset (by id or name) before launch. Explicit "
            "flags override preset values.",
        ),
    ] = None,
    no_preset: Annotated[
        bool,
        typer.Option(
            "--no-preset",
            help="Do not apply the default preset when --preset is unset.",
        ),
    ] = False,
    launch_target_id: Annotated[str | None, typer.Option()] = None,
    launch_mode: Annotated[
        LaunchMode | None,
        typer.Option(
            help="Transport to drive the agent: 'auto' (default), 'direct' "
            "(native structured adapter), or 'tmux_wrapper' (generic tmux pane).",
        ),
    ] = None,
    transport: Annotated[
        str | None,
        typer.Option(
            help="Pin the transport (interface) the agent is driven over: "
            "'claude_cli' (Chat), 'claude_tty' (Emulated), or 'tmux' (Terminal). "
            "Must be one of the agent's supported transports; takes precedence "
            "over --launch-mode. Omit to use the agent's default transport "
            "(claude_code defaults to Emulated).",
        ),
    ] = None,
    title: Annotated[str | None, typer.Option()] = None,
    model: Annotated[str | None, typer.Option()] = None,
    effort: Annotated[str | None, typer.Option()] = None,
    permission_mode: Annotated[str | None, typer.Option()] = None,
    spawner_session_id: Annotated[
        str | None,
        _caller_option(
            help="Spawner session; the child inherits its permission mode and "
            "usage limit source. Defaults to this session's id when run inside "
            "one."
        ),
    ] = None,
    worktree: Annotated[
        str | None,
        typer.Option(
            "--worktree",
            help="Create a git worktree on this new branch and use it as the session cwd.",
        ),
    ] = None,
    worktree_base: Annotated[
        str | None,
        typer.Option(
            "--worktree-base",
            help="Base ref for the new worktree branch (default: current HEAD, else main).",
        ),
    ] = None,
    tag: Annotated[
        list[str] | None,
        typer.Option(
            "--tag",
            help="Tag the session as key=value (or a bare key). Repeatable. "
            "Filter later with `sessions list --tag` / `reap --tag`.",
        ),
    ] = None,
    launch_env: Annotated[
        list[str] | None,
        typer.Option(
            "--launch-env",
            help=(
                "Environment variable for the agent process as KEY=VALUE. "
                "Repeatable; values may contain '='."
            ),
        ),
    ] = None,
    account_profile: Annotated[
        str | None,
        typer.Option(
            "--account-profile",
            help="Launch under this account/config profile (agent backends that "
            "host profiles only; see `accounts list`).",
        ),
    ] = None,
    usage_limit_source: Annotated[
        str | None,
        typer.Option(
            "--usage-limit-source",
            help="Rate-limit readout source: 'plugin' (the agent resolver) or "
            "'usage_provider' (a configured provider account). Defaults to the "
            "preset's provider, else the spawner's source on the same backend, "
            "launch target, and account profile, else the account profile's "
            "default, else 'plugin'. 'usage_provider' requires --usage-provider "
            "and --usage-provider-account.",
        ),
    ] = None,
    usage_provider: _UsageProviderOption = None,
    usage_provider_account: _UsageProviderAccountOption = None,
    watch_context: Annotated[
        bool,
        typer.Option(
            "--watch-context",
            help="Start a context watch on the new session with the spawner as "
            "its lead (this session, or --spawner-session-id). If the watch cannot be "
            "started the session still runs: its id is printed and the exit "
            "code is non-zero.",
        ),
    ] = False,
    watch_first: Annotated[
        float | None,
        typer.Option("--watch-first", help="First threshold of --watch-context."),
    ] = None,
    watch_second: Annotated[
        float | None,
        typer.Option("--watch-second", help="Second threshold of --watch-context."),
    ] = None,
    watch_handoff: Annotated[
        str | None,
        typer.Option(
            "--watch-handoff",
            help="The new session's notes for --watch-context; a relative path "
            "resolves against its working directory.",
        ),
    ] = None,
    args: Annotated[list[str] | None, typer.Argument()] = None,
) -> None:
    """Launch a new session on the running server."""
    if watch_context and spawner_session_id is None:
        raise typer.BadParameter(
            "--watch-context needs the spawner as the lead: run it in a session "
            "or pass --spawner-session-id",
            param_hint="--watch-context",
        )
    if not watch_context and any(
        v is not None for v in (watch_first, watch_second, watch_handoff)
    ):
        raise typer.BadParameter(
            "--watch-first, --watch-second and --watch-handoff need --watch-context"
        )
    if watch_context:
        # Checked before the session starts: an invalid pair would leave it unwatched.
        try:
            WatchConfig(
                lead_id=spawner_session_id,
                first=DEFAULT_FIRST if watch_first is None else watch_first,
                second=DEFAULT_SECOND if watch_second is None else watch_second,
            )
        except ValueError as exc:
            raise typer.BadParameter(
                str(exc), param_hint="--watch-first/--watch-second"
            ) from exc
    usage_source, usage_provider_id, usage_account_key = _resolve_usage_selection(
        usage_limit_source, usage_provider, usage_provider_account
    )
    use_default = preset is None and not no_preset
    worktree_request: WorktreeRequest | None = None
    if worktree is not None:
        if not cwd:
            raise typer.BadParameter(
                "--cwd is required with --worktree", param_hint="--cwd"
            )
        worktree_request = _worktree_request(worktree, worktree_base, cwd)
    tags = _parse_tags(tag)
    launch_env_map = _parse_launch_env(launch_env) if launch_env is not None else None

    def _run(c: WaypointClient) -> dict[str, Any]:
        # Compute the effective backend/model/permission after the preset would
        # apply (explicit flag wins) so the warnings still fire for stale preset
        # values even when the user passes only --preset.
        spec = _preset_spec_for_warnings(c, preset, use_default)
        eff_backend = backend or spec.get("backend")
        eff_model = model or spec.get("model")
        eff_permission = permission_mode or spec.get("permission_mode")
        if eff_backend:
            if eff_permission is not None:
                _validate_launch_permission_mode(c, eff_backend, eff_permission)
            if eff_model is not None:
                _warn_unknown_model(c, eff_backend, eff_model, launch_target_id)
        try:
            created = c.create_session(
                backend=backend,
                cwd=cwd if worktree_request is None else None,
                launch_target_id=launch_target_id,
                launch_mode=launch_mode.value if launch_mode is not None else None,
                transport=transport,
                title=title,
                model=model,
                effort=effort,
                permission_mode=permission_mode,
                spawner_session_id=spawner_session_id,
                worktree=worktree_request,
                args=list(args or []),
                tags=tags,
                launch_env=launch_env_map,
                account_profile_id=account_profile,
                usage_limit_source=usage_source,
                usage_provider_id=usage_provider_id,
                usage_provider_account_key=usage_account_key,
                preset_id=preset,
                use_default_preset=use_default,
            )
        except WaypointError as exc:
            if worktree_request is None:
                raise
            raise _worktree_launch_error(exc) from exc
        if not watch_context:
            return {"session": created}
        # The new session's working directory is known only now (a worktree is
        # created for it), so a relative notes path resolves against it here.
        handoff = watch_handoff
        if handoff is not None and not posixpath.isabs(handoff):
            handoff = posixpath.join(created["cwd"], handoff)
        try:
            watch = c.start_context_watch(
                created["id"],
                {
                    "lead_id": spawner_session_id,
                    "first": watch_first,
                    "second": watch_second,
                    "handoff": handoff,
                },
            )
        except WaypointError as exc:
            return {"session": created, "watch_error": str(exc)}
        return {"session": created, "context_watch": watch}

    result = _run_client(_settings_from_ctx(ctx), _run)
    typer.echo(json.dumps(result, indent=2))
    if "watch_error" in result:
        typer.echo(
            f"error: session {result['session']['id']} started without its "
            f"context watch: {result['watch_error']}",
            err=True,
        )
        raise typer.Exit(code=1)


@sessions_app.command("attach-tmux")
def sessions_attach_tmux(
    ctx: typer.Context,
    tmux: Annotated[
        str,
        typer.Option(
            help="tmux target to attach: a pane id (%3), session, or "
            "session:window.pane."
        ),
    ],
    backend_hint: Annotated[
        str | None,
        typer.Option(
            callback=_validate_backend,
            autocompletion=_complete_backend,
            help="Agent running in the pane; inferred from the --tmux target "
            "when omitted, else the server's default backend.",
        ),
    ] = None,
    title: Annotated[str | None, typer.Option()] = None,
    spawner_session_id: Annotated[
        str | None,
        _caller_option(
            help="Owning session; defaults to this session's id when run inside one."
        ),
    ] = None,
) -> None:
    """Attach an existing tmux pane as a session on the running server.

    Terminating or deleting the session leaves the pane running.
    """
    _emit(
        _settings_from_ctx(ctx),
        lambda c: {
            "session": c.attach_tmux(
                tmux,
                backend_hint=backend_hint,
                title=title,
                spawner_session_id=spawner_session_id,
            )
        },
    )


@sessions_app.command("send")
def sessions_send(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
    text: Annotated[str, typer.Argument()],
    attach: Annotated[
        list[Path] | None,
        typer.Option(
            "--attach",
            "-a",
            exists=True,
            dir_okay=False,
            readable=True,
            help="Attach a file to the message (repeatable). Images ride "
            "natively where the backend supports it; other files are delivered "
            "by host path or inline depending on the backend.",
        ),
    ] = None,
    attachment_id: Annotated[
        list[str] | None,
        typer.Option(
            "--attachment-id",
            help="ID of an already-uploaded attachment to include (repeatable). "
            "Use `sessions upload` to obtain IDs. Files from --attach are "
            "uploaded first; --attachment-id values follow in order.",
        ),
    ] = None,
    sender_session_id: Annotated[
        str | None,
        _caller_option(
            help="Sending session id; defaults to this session. A target "
            "in Focus holds messages that carry one."
        ),
    ] = None,
    message_id: Annotated[
        str | None,
        typer.Option(
            "--message-id",
            help="(id@server only) The id of a send to repeat after it came back "
            "unknown, so it is not delivered twice.",
        ),
    ] = None,
    reply: Annotated[
        bool | None,
        typer.Option(
            "--reply/--no-reply",
            help="(id@server only) Whether the message asks to be answered. By "
            "default a first message does and an answer does not.",
        ),
    ] = None,
) -> None:
    """Send a message to a session.

    Exits 0 on confirmed delivery or when the server accepted the input.
    Reports ``{"session": {..., "send": "held", "held_message_id": ...}}`` when
    the message is queued: the target is in Focus, on a dialog or being restored,
    or has earlier messages queued for a dialog or restore. While the scheduler is
    held, a queued message waits for `waypoint schedule resume` or a release.
    On transport timeout, reports ``"send": "delivered"`` when the session
    advanced to running, or ``"send": "unknown"`` when delivery cannot be
    confirmed, and exits 1 in the unknown case.

    A session of a linked server is ``<id>@<server>``. Its outcomes are
    ``delivered`` and ``held`` (exit 0), ``failed`` or a refusal (exit 1: it did
    not arrive) and ``unknown`` (exit 3: it may have, so repeat it only with
    ``--message-id``). ``can_reply`` says whether that server has a way back.
    """
    local_id, server = split_address(session_id)
    if server is not None:
        if attach or attachment_id:
            raise typer.BadParameter("a link carries no files", param_hint="--attach")
        _send_over_link(
            ctx,
            server,
            local_id,
            text,
            sender_session_id,
            message_id or uuid.uuid4().hex,
            reply,
        )
        return
    if message_id is not None or reply is not None:
        raise typer.BadParameter(
            "--message-id and --reply are for a session of a linked server",
            param_hint="--message-id/--reply",
        )

    def _run(c: WaypointClient) -> dict[str, Any]:
        uploaded = [
            c.upload_attachment(session_id, path)["id"] for path in attach or []
        ]
        combined = uploaded + list(attachment_id or [])
        return {
            "session": c.send_input(
                session_id,
                text,
                attachments=combined or None,
                sender_session_id=sender_session_id,
            )
        }

    result = _run_client(_settings_from_ctx(ctx), _run)
    typer.echo(json.dumps(result, indent=2))
    if result.get("session", {}).get("send") == "unknown":
        raise typer.Exit(code=1)


@sessions_app.command("shell")
def sessions_shell(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
    command: Annotated[str, typer.Argument()],
    sender_session_id: Annotated[
        str | None,
        _caller_option(
            help="Sending session id; defaults to this session. A target "
            "in Focus holds a command that carries one, as it holds a message."
        ),
    ] = None,
) -> None:
    """Run a shell command in a session, as the agent's own ``!`` does.

    The command runs in the session's folder, as the human's when sent with no
    sender and as the sending session's otherwise. A command with a sender goes
    the way its messages do: a target in Focus, on a dialog or being restored
    holds it, and reports ``{"session": {..., "send": "held",
    "held_message_id": ...}}``. Read the output from the transcript (`sessions
    events`). Refused with 409 for a session that does not run shell commands
    (headless Claude, tmux) and for one that cannot take it now (unsent text in a
    Claude terminal, a dialog when there is no sender, or Codex waiting on an
    approval or compacting). A ``Command sent`` note in the transcript means the
    agent took the command but its output may not appear: do not send it again.
    """
    result = _run_client(
        _settings_from_ctx(ctx),
        lambda c: {
            "session": c.run_shell(
                session_id, command, sender_session_id=sender_session_id
            )
        },
    )
    typer.echo(json.dumps(result, indent=2))


@sessions_app.command("post-files")
def sessions_post_files(
    ctx: typer.Context,
    files: Annotated[
        list[Path],
        typer.Argument(
            exists=True,
            dir_okay=False,
            readable=True,
            help="File(s) to show, in this order.",
        ),
    ],
    caption: Annotated[
        str | None,
        typer.Option("--caption", "-c", help="Text shown with the files."),
    ] = None,
) -> None:
    """Show files to the human in this session's chat.

    Run it in a session's own shell. No agent is sent a message.
    """
    for path in files:
        if not path.is_file():
            raise typer.BadParameter(f"{path} is not a regular file")

    def _run(c: WaypointClient) -> dict[str, Any]:
        if (session_id := _calling_session(c)) is None:
            raise WaypointError(
                "no Waypoint session found for this shell: post-files runs inside "
                "a session's own shell"
            )
        result = c.post_files(session_id, files, caption)
        if not result["shown_in_chat"]:
            result["note"] = (
                "This session shows a terminal and no chat: the files are in its "
                "Session files panel."
            )
        return result

    _emit(_settings_from_ctx(ctx), _run)


@sessions_app.command("upload")
def sessions_upload(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
    files: Annotated[
        list[Path],
        typer.Argument(
            exists=True,
            dir_okay=False,
            readable=True,
            help="File(s) to upload.",
        ),
    ],
    pin: Annotated[
        bool,
        typer.Option(
            "--pin",
            help="Exempt the upload(s) from the orphan sweep so they persist "
            "without being sent in a message.",
        ),
    ] = False,
) -> None:
    """Upload file attachment(s) to a session without sending a message."""

    def _run(c: WaypointClient) -> dict[str, Any]:
        specs = [c.upload_attachment(session_id, path, pin=pin) for path in files]
        return {"attachments": specs}

    _emit(_settings_from_ctx(ctx), _run)


@attachments_app.command("list")
def attachments_list(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
) -> None:
    """List a session's attachments (newest first)."""

    def _run(c: WaypointClient) -> dict[str, Any]:
        return {"attachments": c.list_attachments(session_id)}

    _emit(_settings_from_ctx(ctx), _run)


@attachments_app.command("get")
def attachments_get(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
    attachment_id: Annotated[str, typer.Argument()],
    out: Annotated[
        Path | None,
        typer.Option(
            "--out",
            "-o",
            dir_okay=True,
            help="Write to this path (a directory uses the original filename); "
            "defaults to the original filename in the current directory.",
        ),
    ] = None,
) -> None:
    """Download an attachment to a local file."""

    def _run(c: WaypointClient) -> dict[str, Any]:
        content, filename = c.download_attachment(session_id, attachment_id)
        destination = out if out is not None else Path(filename)
        if destination.is_dir():
            destination = destination / filename
        destination.write_bytes(content)
        return {"attachment_id": attachment_id, "path": str(destination.resolve())}

    _emit(_settings_from_ctx(ctx), _run)


@attachments_app.command("delete")
def attachments_delete(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
    attachment_id: Annotated[str, typer.Argument()],
) -> None:
    """Delete a single attachment."""

    def _run(c: WaypointClient) -> dict[str, Any]:
        c.delete_attachment(session_id, attachment_id)
        return {"attachment_id": attachment_id, "deleted": True}

    _emit(_settings_from_ctx(ctx), _run)


@attachments_app.command("delete-all")
def attachments_delete_all(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
    yes: Annotated[
        bool,
        typer.Option("--yes", "-y", help="Skip the confirmation prompt."),
    ] = False,
) -> None:
    """Delete every attachment on a session."""
    if not yes:
        typer.confirm(f"Delete all attachments on {session_id}?", abort=True)

    def _run(c: WaypointClient) -> dict[str, Any]:
        c.delete_all_attachments(session_id)
        return {"session_id": session_id, "deleted_all": True}

    _emit(_settings_from_ctx(ctx), _run)


@attachments_app.command("pin")
def attachments_pin(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
    attachment_id: Annotated[str, typer.Argument()],
) -> None:
    """Pin an existing attachment so the orphan sweep never reaps it."""

    def _run(c: WaypointClient) -> dict[str, Any]:
        c.pin_attachment(session_id, attachment_id)
        return {"attachment_id": attachment_id, "pinned": True}

    _emit(_settings_from_ctx(ctx), _run)


@attachments_app.command("unpin")
def attachments_unpin(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
    attachment_id: Annotated[str, typer.Argument()],
) -> None:
    """Unpin an attachment, re-exposing it to the orphan sweep."""

    def _run(c: WaypointClient) -> dict[str, Any]:
        c.unpin_attachment(session_id, attachment_id)
        return {"attachment_id": attachment_id, "pinned": False}

    _emit(_settings_from_ctx(ctx), _run)


def _validate_permission_mode(
    client: WaypointClient, session: dict[str, Any], mode: str
) -> None:
    """Validate ``mode`` against the session's backend before the round trip.

    Keeps the error local and lists the accepted ids rather than relaying a
    bare server 400. A backend that doesn't advertise its modes (or that the
    catalogue can't resolve) is left to the server to reject.
    """
    backend = session.get("backend")
    descriptor = next(
        (b for b in client.list_backends() if b.get("id") == backend), None
    )
    if descriptor is None:
        return
    caps = descriptor.get("capabilities", {})
    if not caps.get("supports_set_permission_mode_inline"):
        raise typer.BadParameter(
            f"backend {backend!r} does not support setting the permission mode",
            param_hint="MODE",
        )
    valid = [spec["id"] for spec in caps.get("permission_modes", [])]
    if valid and mode not in valid:
        raise typer.BadParameter(
            f"unknown permission mode {mode!r} for backend {backend!r}; "
            f"choose one of: {', '.join(valid)}",
            param_hint="MODE",
        )


# `sessions settings` mirrors the frontend editor
# (packages/web-core/src/hooks/useSessionSettings.ts): the restart count,
# turn-interruption, and execution order are computed the same way. The runtime
# stays authoritative; the CLI plan is conservative validation only.

# Exit code for a restart-required plan run without --restart, distinct from a
# usage error (2) and a runtime failure (1).
_SETTINGS_CONFIRM_EXIT = 4


@dataclass
class _SettingsOptions:
    """Parsed, validated mutation options for ``sessions settings``.

    ``_UNSET`` means "leave unchanged"; an explicit ``None`` on ``model`` /
    ``effort`` / ``account_profile_id`` means "clear back to the launch default".
    ``args`` / ``config_overrides`` use ``None`` for unchanged and ``[]`` for an
    explicit clear (they can't be nulled).
    """

    title: str | None = None
    permission_mode: str | None = None
    model: Any = _UNSET
    effort: Any = _UNSET
    transport: str | None = None
    account_profile_id: Any = _UNSET
    args: list[str] | None = None
    config_overrides: list[str] | None = None
    env_set: dict[str, str] = field(default_factory=dict)
    env_unset: list[str] = field(default_factory=list)
    usage_source: str | None = None
    usage_provider_id: str | None = None
    usage_provider_account_key: str | None = None

    def any_mutation(self) -> bool:
        return any(
            (
                self.title is not None,
                self.permission_mode is not None,
                self.model is not _UNSET,
                self.effort is not _UNSET,
                self.transport is not None,
                self.account_profile_id is not _UNSET,
                self.args is not None,
                self.config_overrides is not None,
                bool(self.env_set),
                bool(self.env_unset),
                self.usage_source is not None,
            )
        )


@dataclass
class _SettingsPlan:
    """The capability-aware plan for a ``sessions settings`` invocation."""

    restart_count: int
    will_interrupt_turn: bool
    warnings: list[str]
    requires_restart: bool
    # Op names in execution order; also the successful-apply ``applied`` list.
    applied_order: list[str]
    title: str | None = None
    launch_update: dict[str, Any] | None = None
    permission_mode: str | None = None
    model: Any = _UNSET
    effort: Any = _UNSET
    usage: tuple[str, str | None, str | None] | None = None
    # The model op switches back without a restart where the server can.
    switches_back_in_place: bool = False
    # The restart in the plan that switches back too, so the model needs no op.
    model_covered_by: str | None = None

    def to_public(self) -> dict[str, Any]:
        return {
            "restart_count": self.restart_count,
            "will_interrupt_turn": self.will_interrupt_turn,
            "warnings": self.warnings,
        }


def _tri_state(name: str, value: str | None, clear: bool) -> Any:
    """Resolve a ``--x``/``--clear-x`` pair to ``_UNSET`` / ``None`` / value."""
    if clear and value is not None:
        raise typer.BadParameter(f"pass only one of {name}")
    if clear:
        return None
    if value is not None:
        return value
    return _UNSET


def _list_or_clear(
    name: str, values: list[str] | None, clear: bool
) -> list[str] | None:
    """Resolve a repeatable ``--x``/``--clear-x`` pair to unchanged/[]/list."""
    if clear and values:
        raise typer.BadParameter(f"pass only one of {name}")
    if clear:
        return []
    if values:
        return list(values)
    return None


def _parse_env_pairs(pairs: list[str] | None) -> dict[str, str]:
    """Parse repeatable ``KEY=VALUE`` ``--env`` flags (split on first ``=``)."""
    out: dict[str, str] = {}
    for item in pairs or []:
        if "=" not in item:
            raise typer.BadParameter(
                f"--env expects KEY=VALUE, got: {item}", param_hint="--env"
            )
        key, value = item.split("=", 1)
        key = key.strip()
        if not key:
            raise typer.BadParameter(
                f"--env expects a non-empty key, got: {item}", param_hint="--env"
            )
        if key in out:
            raise typer.BadParameter(
                f"--env sets duplicate key {key!r}", param_hint="--env"
            )
        out[key] = value
    return out


def _compose_caps(
    backends: list[dict[str, Any]], backend: str | None, transport: str | None
) -> dict[str, Any]:
    """Merge the agent and transport capabilities for a session's pair.

    Transport caps (keyed by ``transport_id``) win over agent caps, mirroring the
    frontend catalog's ``capsFor``. A transport not found falls back to the agent
    descriptor's own transport caps.
    """
    by_id = {b.get("id"): b for b in backends}
    by_transport = {b.get("transport_id"): b for b in backends}
    agent_desc = by_id.get(backend)
    agent = dict(agent_desc.get("agent_capabilities", {})) if agent_desc else {}
    transport_desc = by_transport.get(transport) or agent_desc
    transport_caps = (
        dict(transport_desc.get("transport_capabilities", {})) if transport_desc else {}
    )
    return {**agent, **transport_caps}


def _current_usage_selection(
    session: dict[str, Any],
) -> tuple[str, str | None, str | None]:
    if session.get("usage_limit_source") == "usage_provider":
        return (
            "usage_provider",
            session.get("usage_provider_id"),
            session.get("usage_provider_account_key"),
        )
    return ("plugin", None, None)


def _build_settings_plan(
    session: dict[str, Any],
    backends: list[dict[str, Any]],
    launch: dict[str, Any] | None,
    opts: _SettingsOptions,
) -> _SettingsPlan:
    """Build the capability-aware plan, rejecting unsupported edits locally.

    Every local preflight failure raises ``typer.BadParameter`` (exit 2); the
    runtime remains authoritative for races, profile eligibility, and lifecycle
    locks.
    """
    source = session.get("source")
    if source == SessionSource.ASSISTANT:
        raise typer.BadParameter(
            "the personal assistant is edited through its own controls, not "
            "`sessions settings`"
        )
    backend = session.get("backend")
    current_transport = session.get("transport")
    status = session.get("status")

    transport_changing = (
        opts.transport is not None and opts.transport != current_transport
    )
    target_transport = opts.transport if transport_changing else current_transport

    # An interface switch can't share a command with live tuning: the target
    # pair may not support it, and it can't apply in the same restart.
    tuning_requested = (
        opts.permission_mode is not None
        or opts.model is not _UNSET
        or opts.effort is not _UNSET
    )
    if transport_changing and tuning_requested:
        raise typer.BadParameter(
            "cannot combine --transport with --permission-mode/--model/--effort; "
            "switch the interface first, then tune in a second command"
        )

    caps = _compose_caps(backends, backend, target_transport)
    transport_options = (launch or {}).get("transport_options", [])
    option_by_id = {o.get("id"): o for o in transport_options}

    if transport_changing and opts.transport not in option_by_id:
        raise typer.BadParameter(
            f"cannot switch to interface {opts.transport!r}: not an offered "
            "switch target for this session"
        )

    # ── tuning capability gates ─────────────────────────────────────────────
    if opts.permission_mode is not None:
        if not (
            caps.get("supports_set_permission_mode_inline")
            or caps.get("supports_set_permission_mode_with_restart")
        ):
            raise typer.BadParameter(
                f"backend {backend!r} does not support setting the permission mode"
            )
        valid = [spec.get("id") for spec in caps.get("permission_modes", [])]
        if valid and opts.permission_mode not in valid:
            raise typer.BadParameter(
                f"unknown permission mode {opts.permission_mode!r} for backend "
                f"{backend!r}; choose one of: {', '.join(valid)}"
            )
    if opts.model is not _UNSET and not (
        caps.get("supports_set_model_inline")
        or caps.get("supports_set_model_with_restart")
    ):
        raise typer.BadParameter(f"{backend} does not support changing the model")
    if opts.effort is not _UNSET and not (
        caps.get("supports_set_effort_inline")
        or caps.get("supports_set_effort_with_restart")
    ):
        raise typer.BadParameter(
            f"{backend} does not support changing the reasoning effort"
        )

    # ── launch-scoped edits ─────────────────────────────────────────────────
    launch_requested = (
        opts.account_profile_id is not _UNSET
        or opts.args is not None
        or opts.config_overrides is not None
        or bool(opts.env_set)
        or bool(opts.env_unset)
    )
    if transport_changing:
        target_option = option_by_id[opts.transport]
        launch_available = bool(
            target_option.get("supports_launch_settings_with_restart")
        )
        profile_cap = bool(target_option.get("supports_account_profile_with_restart"))
    else:
        launch_available = bool(
            (launch or {}).get("supports_launch_settings_with_restart")
        )
        profile_cap = bool((launch or {}).get("supports_account_profile_with_restart"))

    if launch_requested:
        if launch is None:
            raise typer.BadParameter("launch settings are unavailable for this session")
        if not launch_available:
            if source == SessionSource.ATTACHED_TMUX:
                raise typer.BadParameter(
                    "cannot change launch settings for an attached tmux session"
                )
            raise typer.BadParameter(
                f"{backend} does not support restart-applied launch settings"
            )
        protected = set((launch or {}).get("protected_launch_env_keys", []))
        touched = set(opts.env_set) | set(opts.env_unset)
        clashing = protected & touched
        if clashing:
            raise typer.BadParameter(
                "these env keys are runtime/profile-owned and can't be edited: "
                f"{', '.join(sorted(clashing))}"
            )

    profile_field_changed = (
        opts.account_profile_id is not _UNSET
        and opts.account_profile_id != session.get("account_profile_id")
    )
    if (
        profile_field_changed
        and opts.account_profile_id is not None
        and not profile_cap
    ):
        raise typer.BadParameter(
            f"{backend} does not support account-profile switching"
        )
    args_changed = opts.args is not None and opts.args != (launch or {}).get("args", [])
    config_changed = opts.config_overrides is not None and opts.config_overrides != (
        launch or {}
    ).get("config_overrides", [])
    env_changed = bool(opts.env_set) or bool(opts.env_unset)
    launch_changed = launch_available and (
        profile_field_changed or args_changed or config_changed or env_changed
    )
    restart_launch_changed = launch_changed or transport_changing

    # ── inline tuning change detection ──────────────────────────────────────
    perm_changed = (
        opts.permission_mode is not None
        and opts.permission_mode != session.get("permission_mode")
    )
    # Naming the chosen model again switches back from the one the agent fell to.
    model_changed = opts.model is not _UNSET and (
        opts.model != session.get("model") or bool(session.get("fallback_model"))
    )
    effort_changed = opts.effort is not _UNSET and opts.effort != session.get("effort")

    # ── switching back without a restart ────────────────────────────────────
    in_place = (
        model_changed
        and bool(session.get("fallback_model"))
        and opts.model == session.get("model")
        and bool(caps.get("supports_switch_back_in_place"))
    )
    # Any other restart relaunches with the chosen model, which switches back.
    model_covered_by: str | None = None
    if in_place:
        if restart_launch_changed:
            model_covered_by = "launch_settings"
        elif perm_changed and caps.get("supports_set_permission_mode_with_restart"):
            model_covered_by = "permission_mode"
        elif effort_changed and caps.get("supports_set_effort_with_restart"):
            model_covered_by = "effort"
    keeps_process = in_place and status in BETWEEN_TURNS

    # ── restart-count formula ───────────────────────────────────────────────
    interrupts = bool(caps.get("settings_change_interrupts_turn"))
    if interrupts:
        tune_restarts = (
            (1 if model_changed and not (model_covered_by or keeps_process) else 0)
            + (1 if effort_changed else 0)
            + (1 if perm_changed else 0)
        )
    else:
        tune_restarts = 0
        if (
            effort_changed
            and caps.get("supports_set_effort_with_restart")
            and not caps.get("supports_set_effort_inline")
        ):
            tune_restarts += 1
    restart_count = (1 if restart_launch_changed else 0) + tune_restarts
    running = status in (SessionStatus.RUNNING, SessionStatus.WAITING_INPUT)
    will_interrupt = restart_count > 0 and running

    warnings: list[str] = []
    if transport_changing:
        warnings.append("The session will be restarted, keeping its conversation.")
    elif restart_count > 1:
        warnings.append(
            f"Applying these changes will restart the session {restart_count} "
            "times and resume it."
        )
    elif restart_count == 1:
        warnings.append("The session process will restart and resume.")
    if will_interrupt:
        warnings.append("The current turn will be interrupted.")
    if profile_field_changed:
        warning = (
            "Switching account profile restarts the session under the new "
            "profile. For Codex, a thread with no persisted transcript starts "
            "fresh."
        )
        if opts.usage_source is None:
            warning += (
                " The usage limit source can change with the profile; to choose "
                "it, pass --usage-limit-source to `sessions settings`."
            )
        warnings.append(warning)

    # ── usage-limit source ──────────────────────────────────────────────────
    usage: tuple[str, str | None, str | None] | None = None
    usage_changed = False
    # A profile switch settles the source, so a chosen one travels with it, even
    # one equal to the current: the server would otherwise apply the new
    # profile's default.
    usage_with_profile = profile_field_changed and opts.usage_source is not None
    if opts.usage_source is not None and not usage_with_profile:
        candidate = (
            opts.usage_source,
            opts.usage_provider_id,
            opts.usage_provider_account_key,
        )
        if candidate != _current_usage_selection(session):
            usage = candidate
            usage_changed = True

    # ── ordered op list + resolved payloads ─────────────────────────────────
    title = opts.title.strip() if opts.title is not None else None
    title_changed = bool(title) and title != session.get("title")

    launch_update: dict[str, Any] | None = None
    if restart_launch_changed:
        launch_update = {"restart": True}
        if transport_changing:
            launch_update["transport"] = opts.transport
        if profile_field_changed:
            launch_update["account_profile_id"] = opts.account_profile_id
        if usage_with_profile:
            launch_update["usage_limit_source"] = opts.usage_source
            launch_update["usage_provider_id"] = opts.usage_provider_id
            launch_update["usage_provider_account_key"] = (
                opts.usage_provider_account_key
            )
        if args_changed:
            launch_update["args"] = opts.args
        if config_changed:
            launch_update["config_overrides"] = opts.config_overrides
        if opts.env_set:
            launch_update["env_set"] = opts.env_set
        if opts.env_unset:
            launch_update["env_unset"] = opts.env_unset

    applied_order: list[str] = []
    if title_changed:
        applied_order.append("title")
    if restart_launch_changed:
        applied_order.append("launch_settings")
    if perm_changed:
        applied_order.append("permission_mode")
    if model_changed:
        applied_order.append("model")
    if effort_changed:
        applied_order.append("effort")
    if usage_changed:
        applied_order.append("usage_limit_source")

    return _SettingsPlan(
        restart_count=restart_count,
        will_interrupt_turn=will_interrupt,
        warnings=warnings,
        requires_restart=restart_count > 0,
        applied_order=applied_order,
        title=title if title_changed else None,
        launch_update=launch_update,
        permission_mode=opts.permission_mode if perm_changed else None,
        model=opts.model if model_changed else _UNSET,
        effort=opts.effort if effort_changed else _UNSET,
        usage=usage,
        switches_back_in_place=in_place,
        model_covered_by=model_covered_by,
    )


def _execute_settings_plan(
    client: WaypointClient,
    session_id: str,
    plan: _SettingsPlan,
    applied: list[str],
    state: dict[str, Any],
    *,
    restart: bool,
) -> None:
    """Run the plan in frontend order, recording progress into ``applied``.

    On a later failure the caller keeps the earlier successes (``applied`` and
    ``state['session']`` are mutated as it goes) and never rolls back.
    """
    for op in plan.applied_order:
        if op == "title" and plan.title is not None:
            state["session"] = client.set_title(session_id, plan.title)
        elif op == "launch_settings" and plan.launch_update is not None:
            state["session"] = client.update_launch_settings(
                session_id, **plan.launch_update
            )
        elif op == "permission_mode" and plan.permission_mode is not None:
            state["session"] = client.set_permission_mode(
                session_id, plan.permission_mode
            )
        elif op == "model":
            if plan.model_covered_by is not None:
                continue  # listed with the change that restarts
            state["session"] = client.set_model(
                session_id,
                plan.model,
                allow_restart=restart or not plan.switches_back_in_place,
            )
        elif op == "effort":
            state["session"] = client.set_effort(session_id, plan.effort)
        elif op == "usage_limit_source" and plan.usage is not None:
            source_value, provider_id, account_key = plan.usage
            state["session"] = client.set_usage_limit_source(
                session_id,
                usage_limit_source=source_value,
                usage_provider_id=provider_id,
                usage_provider_account_key=account_key,
            )
        applied.append(op)
        if op == plan.model_covered_by:
            applied.append("model")


def _refuse_for_consent(plan: dict[str, Any], **progress: Any) -> typer.Exit:
    """Print that ``plan`` needs ``--restart``, with any ``progress`` already
    made, and return the exit to raise."""
    typer.echo(
        json.dumps(
            {
                "plan": plan,
                "confirmation_required": True,
                "remediation": "rerun with --restart",
                **progress,
            },
            indent=2,
        )
    )
    return typer.Exit(code=_SETTINGS_CONFIRM_EXIT)


def _run_settings(
    settings: Settings,
    session_id: str,
    opts: _SettingsOptions,
    *,
    restart: bool,
    dry_run: bool,
    legacy_output: bool = False,
) -> None:
    """Fetch, plan, consent-gate, and (unless dry-run) execute a settings change.

    Emits one JSON object. ``legacy_output`` keeps the pre-existing
    ``{"session": …}`` shape for the ``mode`` / ``set-account`` compatibility
    commands on a successful apply; the plan/refusal JSON is uniform.
    """
    if not opts.any_mutation():
        raise typer.BadParameter(
            "no settings to change; pass at least one mutation option"
        )

    def _run(client: WaypointClient) -> dict[str, Any] | None:
        session = client.get_session(session_id)
        backends = client.list_backends()
        try:
            launch: dict[str, Any] | None = client.get_launch_settings(session_id)
        except WaypointError:
            launch = None
        plan = _build_settings_plan(session, backends, launch, opts)

        if dry_run:
            return {"plan": plan.to_public(), "dry_run": True}
        if plan.requires_restart and not restart:
            raise _refuse_for_consent(plan.to_public())

        applied: list[str] = []
        state: dict[str, Any] = {"session": session}
        try:
            _execute_settings_plan(
                client, session_id, plan, applied, state, restart=restart
            )
        except WaypointError as exc:
            if exc.status_code == 409 and RESTART_REQUIRED_DETAIL in str(exc):
                # The switch back could not keep the process, so it takes the
                # same consent as any restart.
                refused = {
                    **plan.to_public(),
                    "restart_count": plan.restart_count + 1,
                    "warnings": [
                        *plan.warnings,
                        "The session process will restart and resume.",
                    ],
                }
                raise _refuse_for_consent(
                    refused, session=state["session"], applied=applied
                ) from exc
            typer.echo(
                json.dumps(
                    {
                        "plan": plan.to_public(),
                        "session": state["session"],
                        "applied": applied,
                        "error": str(exc),
                    },
                    indent=2,
                )
            )
            raise typer.Exit(code=1) from exc

        if legacy_output:
            return {"session": state["session"]}
        return {
            "plan": plan.to_public(),
            "session": state["session"],
            "applied": applied,
        }

    result = _run_client(settings, _run)
    if result is not None:
        typer.echo(json.dumps(result, indent=2))


@sessions_app.command("settings")
def sessions_settings(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
    title: Annotated[
        str | None, typer.Option("--title", help="New session title.")
    ] = None,
    permission_mode: Annotated[
        str | None,
        typer.Option("--permission-mode", help="Set the permission mode."),
    ] = None,
    model: Annotated[str | None, typer.Option("--model", help="Set the model.")] = None,
    clear_model: Annotated[
        bool,
        typer.Option(
            "--clear-model", help="Clear the model back to the launch default."
        ),
    ] = False,
    effort: Annotated[
        str | None, typer.Option("--effort", help="Set the reasoning effort.")
    ] = None,
    clear_effort: Annotated[
        bool,
        typer.Option(
            "--clear-effort",
            help="Clear the reasoning effort back to the launch default.",
        ),
    ] = False,
    transport: Annotated[
        str | None,
        typer.Option("--transport", help="Switch the session's interface (restart)."),
    ] = None,
    account_profile: Annotated[
        str | None,
        typer.Option("--account-profile", help="Switch the account/config profile."),
    ] = None,
    clear_account_profile: Annotated[
        bool,
        typer.Option(
            "--clear-account-profile", help="Clear the account/config profile."
        ),
    ] = False,
    arg: Annotated[
        list[str] | None,
        typer.Option("--arg", help="Launch arg; repeat to set the full list."),
    ] = None,
    clear_args: Annotated[
        bool, typer.Option("--clear-args", help="Clear all launch args.")
    ] = False,
    config_override: Annotated[
        list[str] | None,
        typer.Option(
            "--config-override", help="Config override; repeat to set the full list."
        ),
    ] = None,
    clear_config_overrides: Annotated[
        bool,
        typer.Option("--clear-config-overrides", help="Clear all config overrides."),
    ] = False,
    env: Annotated[
        list[str] | None,
        typer.Option(
            "--env",
            help="Set a launch env var as KEY=VALUE (repeatable). Value is "
            "visible in shell history/process inspection.",
        ),
    ] = None,
    unset_env: Annotated[
        list[str] | None,
        typer.Option("--unset-env", help="Remove a launch env key (repeatable)."),
    ] = None,
    usage_limit_source: Annotated[
        str | None,
        typer.Option(
            "--usage-limit-source", help="Usage-limit source: plugin | usage_provider."
        ),
    ] = None,
    usage_provider: Annotated[
        str | None, typer.Option("--usage-provider", help="Usage provider id.")
    ] = None,
    usage_provider_account: Annotated[
        str | None,
        typer.Option("--usage-provider-account", help="Usage provider account key."),
    ] = None,
    restart: Annotated[
        bool,
        typer.Option(
            "--restart",
            help="Consent to a restart-required plan. Refused (exit 4) without it.",
        ),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Emit the plan without mutating (exit 0)."),
    ] = False,
) -> None:
    """Change a non-assistant session's settings, non-interactively.

    Builds the same capability-aware plan as the frontend editor. A plan that
    restarts or interrupts the session is refused unless ``--restart`` is given:
    the command prints ``confirmation_required`` and exits 4, so an agent can
    route the restart decision through its own approval flow. Nothing has
    restarted then; a switch back refused after earlier changes lists them in
    ``applied``.
    ``--dry-run`` prints the plan and never mutates. Env values are never echoed
    in the plan or applied output.
    """
    opts = _SettingsOptions(
        title=title,
        permission_mode=permission_mode,
        model=_tri_state("--model/--clear-model", model, clear_model),
        effort=_tri_state("--effort/--clear-effort", effort, clear_effort),
        transport=transport,
        account_profile_id=_tri_state(
            "--account-profile/--clear-account-profile",
            account_profile,
            clear_account_profile,
        ),
        args=_list_or_clear("--arg/--clear-args", arg, clear_args),
        config_overrides=_list_or_clear(
            "--config-override/--clear-config-overrides",
            config_override,
            clear_config_overrides,
        ),
        env_set=_parse_env_pairs(env),
        env_unset=list(unset_env or []),
    )
    clashing = set(opts.env_set) & set(opts.env_unset)
    if clashing:
        raise typer.BadParameter(
            f"--env and --unset-env target the same key(s): {', '.join(sorted(clashing))}"
        )
    source, provider_id, account_key = _resolve_usage_selection(
        usage_limit_source, usage_provider, usage_provider_account
    )
    opts.usage_source = source
    opts.usage_provider_id = provider_id
    opts.usage_provider_account_key = account_key

    _run_settings(
        _settings_from_ctx(ctx),
        session_id,
        opts,
        restart=restart,
        dry_run=dry_run,
    )


@sessions_app.command("set-permission-mode")
@sessions_app.command("mode")
def sessions_set_permission_mode(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
    mode: Annotated[str, typer.Argument()],
    restart: Annotated[
        bool,
        typer.Option(
            "--restart",
            help="Consent to a restart if the interface applies the mode by "
            "restarting (e.g. a Claude TTY session). Refused (exit 4) without it.",
        ),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Emit the plan without mutating (exit 0)."),
    ] = False,
) -> None:
    """Change a session's permission mode.

    Inline pairs (Claude structured, Codex, OpenCode, tmux) apply it live with no
    friction. A pair that applies the mode by restarting — a Claude TTY session
    interrupts and resumes — is refused without ``--restart`` (exit 4), matching
    the frontend's consent gate. Use ``sessions settings`` for batched edits.
    """
    _run_settings(
        _settings_from_ctx(ctx),
        session_id,
        _SettingsOptions(permission_mode=mode),
        restart=restart,
        dry_run=dry_run,
        legacy_output=True,
    )


@sessions_app.command("launch-settings")
def sessions_launch_settings(
    ctx: typer.Context, session_id: Annotated[str, typer.Argument()]
) -> None:
    """Show a session's restart-applied launch settings (redacted env)."""
    _emit(_settings_from_ctx(ctx), lambda c: c.get_launch_settings(session_id))


@sessions_app.command("set-account")
def sessions_set_account(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
    account_profile_id: Annotated[str, typer.Argument()],
    restart: Annotated[
        bool,
        typer.Option(
            "--restart",
            help="Consent to the restart the switch requires. Refused (exit 4) "
            "without it.",
        ),
    ] = False,
    no_restart: Annotated[
        bool,
        typer.Option(
            "--no-restart",
            hidden=True,
            help="Deprecated synonym for the safe default (refuse without "
            "--restart).",
        ),
    ] = False,
) -> None:
    """Switch a session's account/config profile via restart-and-resume.

    The switch always restarts the session, so it is refused without ``--restart``
    (exit 4) rather than blocking or sending a doomed request. ``--no-restart`` is
    a deprecated synonym for that safe default. Accepted when the agent maps a
    config-dir env var and its transport can restart-and-resume; an attached-tmux
    pane or a backend without a config-dir env var (OpenCode) is rejected. The
    usage limit source can change with the profile. Use ``sessions settings`` to
    choose it (``--usage-limit-source``), or for batched edits.
    """
    if no_restart:
        typer.echo(
            "warning: --no-restart is deprecated; omit it for the same safe "
            "default (refused without --restart)",
            err=True,
        )
    _run_settings(
        _settings_from_ctx(ctx),
        session_id,
        _SettingsOptions(account_profile_id=account_profile_id),
        restart=restart,
        dry_run=False,
        legacy_output=True,
    )


@sessions_app.command("interrupt")
def sessions_interrupt(
    ctx: typer.Context, session_id: Annotated[str, typer.Argument()]
) -> None:
    """Interrupt a session."""
    _emit(_settings_from_ctx(ctx), lambda c: {"session": c.interrupt(session_id)})


@sessions_app.command("terminate")
def sessions_terminate(
    ctx: typer.Context, session_id: Annotated[str, typer.Argument()]
) -> None:
    """Terminate a session."""
    _emit(_settings_from_ctx(ctx), lambda c: {"session": c.terminate(session_id)})


@sessions_app.command("delete")
def sessions_delete(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Drop the record even if graceful terminate fails (wedged adapter).",
        ),
    ] = False,
    prune_branches: Annotated[
        bool,
        typer.Option(
            "--prune-branches",
            help="Force-delete the worktree's branch even if unmerged. Without "
            "this, an unmerged branch is left in place (merged ones are always "
            "pruned).",
        ),
    ] = False,
    actor_session_id: Annotated[
        str | None,
        _caller_option(
            help="Deleting session; defaults to this session's id. A wake "
            "subscriber is not woken by its own board-prune on delete."
        ),
    ] = None,
) -> None:
    """Terminate (if needed) and remove a session record."""
    _emit(
        _settings_from_ctx(ctx),
        lambda c: c.delete(
            session_id,
            force=force,
            prune_branches=prune_branches,
            actor_session_id=actor_session_id,
        ),
    )


@sessions_app.command("wake-on-board")
def sessions_wake_on_board(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
    channels: Annotated[
        list[str] | None,
        typer.Option(
            "--channels",
            help="Channel glob to wake on (fnmatch, e.g. 'ticket-*'). Repeatable.",
        ),
    ] = None,
    kinds: Annotated[
        list[str] | None,
        typer.Option(
            "--kinds",
            help="Board post kinds to wake on. Repeatable. A non-empty list wakes "
            "only on a post whose kind= meta matches; empty wakes on all.",
        ),
    ] = None,
    wake_on_inbox: Annotated[
        bool,
        typer.Option(
            "--wake-on-inbox",
            help="Also wake on any non-self inbox mutation (a human answer to an "
            "owned item).",
        ),
    ] = False,
) -> None:
    """Register a board/inbox wake subscription for a session."""
    if not channels and not wake_on_inbox:
        raise typer.BadParameter("provide --channels and/or --wake-on-inbox")
    body = {
        "channel_globs": channels or [],
        "kinds": kinds or [],
        "wake_on_inbox": wake_on_inbox,
    }
    _emit(
        _settings_from_ctx(ctx),
        lambda c: {"subscription": c.register_wake(session_id, body)},
    )


@sessions_app.command("wake-off")
def sessions_wake_off(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
    sub_id: Annotated[
        str | None,
        typer.Option("--id", help="Subscription id to remove."),
    ] = None,
    all_subs: Annotated[
        bool,
        typer.Option("--all", help="Remove every subscription for the session."),
    ] = False,
) -> None:
    """Remove one or all wake subscriptions for a session."""
    if sub_id is None and not all_subs:
        raise typer.BadParameter("provide --id or --all")
    if sub_id is not None and all_subs:
        raise typer.BadParameter("--id and --all are mutually exclusive")

    def run(c: WaypointClient) -> dict[str, Any]:
        if all_subs:
            listed = c.list_wakes(session_id)
            removed = [
                sub["id"]
                for sub in listed.get("subscriptions", [])
                if c.unregister_wake(session_id, sub["id"]).get("deleted")
            ]
            return {"removed": removed}
        assert sub_id is not None
        return c.unregister_wake(session_id, sub_id)

    _emit(_settings_from_ctx(ctx), run)


# ── context watches ───────────────────────────────────────────────────────

_WATCH_PROMPT_NAMES = ", ".join(PROMPTS)
_SELF_COMPACT = "waypoint sessions watch self-compact"
_NO_USAGE = (
    "this session has reported no context usage yet. A first turn normally "
    "reports it, and without it this watch never alerts. Check `watch status` "
    "after its first turn."
)


def _parse_watch_prompts(raw: list[str] | None) -> dict[str, str]:
    """``NAME=TEXT`` entries; a TEXT of ``@path`` is read from that file."""
    prompts: dict[str, str] = {}
    for entry in raw or []:
        name, sep, text = entry.partition("=")
        if not sep or not name:
            raise typer.BadParameter(
                f"expected NAME=TEXT (names: {_WATCH_PROMPT_NAMES}), got {entry!r}",
                param_hint="--prompt",
            )
        if text.startswith("@"):
            try:
                text = Path(text[1:]).expanduser().read_text().rstrip("\n")
            except OSError as exc:
                raise typer.BadParameter(
                    f"cannot read {text[1:]}: {exc}", param_hint="--prompt"
                ) from exc
        prompts[name] = text
    return prompts


def _lead_scope(ctx: typer.Context, all_leads: bool) -> str | None:
    """The lead whose watches a command covers: the caller, or every lead with
    ``--all-leads``."""
    if all_leads:
        return None
    if (own := _resolve_caller(ctx)) is None:
        raise typer.BadParameter(
            "cannot tell which session this is; pass --all-leads to cover every watch",
            param_hint="--all-leads",
        )
    return own


def _watch_with_hints(watch: dict[str, Any], own: str | None) -> dict[str, Any]:
    """A watch's status; the watch on the caller's own session also carries the
    exact command it compacts itself with, and the rule that allows it when the
    agent has permission rules."""
    if watch.get("target_id") != own:
        return watch
    hints = {"self_compact_command": f"{_SELF_COMPACT} --grounding proceed"}
    if rule := (watch.get("compaction") or {}).get("self_compact_allow_rule"):
        hints["allow_rule"] = rule.replace("{command}", _SELF_COMPACT)
    return {**watch, **hints}


WatchGroundingOption = Annotated[
    ContextWatchGrounding,
    typer.Option(
        "--grounding",
        help="What the target does once compacted: proceed with its work, or "
        "park and wait.",
    ),
]


def _force_option(overrides: str) -> Any:
    return typer.Option(
        "--force",
        help=f"After inspecting the target: go ahead though {overrides}, replacing "
        "a pair in flight, and take this command's own unconfirmed send as sent.",
    )


CompactForceOption = Annotated[
    bool,
    _force_option(
        "it is interrupted, errored or waiting, or a pair went out in the last minute"
    ),
]
SelfCompactForceOption = Annotated[
    bool, _force_option("a pair went out in the last minute")
]
ParkForceOption = Annotated[bool, _force_option("it is interrupted or errored")]


@watch_app.command("start")
def watch_start(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument(help="The session to watch.")],
    lead: Annotated[
        str | None,
        _caller_option(
            "--lead",
            help="The session alerted at each threshold; defaults to this session.",
        ),
    ] = None,
    first: Annotated[
        float | None, typer.Option("--first", help="First threshold (default 0.6).")
    ] = None,
    second: Annotated[
        float | None, typer.Option("--second", help="Second threshold (default 0.7).")
    ] = None,
    handoff: Annotated[
        str | None,
        typer.Option(
            "--handoff", help="Where the target keeps the notes it resumes from."
        ),
    ] = None,
    prompt: Annotated[
        list[str] | None,
        typer.Option(
            "--prompt",
            help=f"Override a text as NAME=TEXT or NAME=@file (repeatable). Names: "
            f"{_WATCH_PROMPT_NAMES}.",
        ),
    ] = None,
) -> None:
    """Start watching a session's context usage."""
    if lead is None:
        raise typer.BadParameter("no --lead, and this is not a Waypoint session")
    body: dict[str, Any] = {
        "lead_id": lead,
        "first": first,
        "second": second,
        "handoff": handoff,
        "prompts": _parse_watch_prompts(prompt),
    }

    def _run(c: WaypointClient) -> dict[str, Any]:
        watch = c.start_context_watch(session_id, body)
        if watch.get("usage") is None:
            watch["warning"] = _NO_USAGE
        return _watch_with_hints(watch, _calling_session(c))

    _emit(_settings_from_ctx(ctx), _run)


@watch_app.command("status")
def watch_status(
    ctx: typer.Context,
    session_id: Annotated[
        str | None,
        typer.Argument(help="One watch; omit for the watches you lead."),
    ] = None,
    all_leads: Annotated[
        bool, typer.Option("--all-leads", help="List every watch, whoever leads it.")
    ] = False,
) -> None:
    """Print a watch (one JSON object) or the watches you lead (an array)."""
    lead = _lead_scope(ctx, all_leads) if session_id is None else None

    def _run(c: WaypointClient) -> Any:
        own = _calling_session(c)
        if session_id is not None:
            return _watch_with_hints(c.get_context_watch(session_id), own)
        return [_watch_with_hints(w, own) for w in c.list_context_watches(lead)]

    _emit(_settings_from_ctx(ctx), _run)


@watch_app.command("set")
def watch_set(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
    lead: Annotated[
        str | None, typer.Option("--lead", help="Re-point alerts to another session.")
    ] = None,
    first: Annotated[float | None, typer.Option("--first")] = None,
    second: Annotated[float | None, typer.Option("--second")] = None,
    handoff: Annotated[str | None, typer.Option("--handoff")] = None,
    no_handoff: Annotated[
        bool, typer.Option("--no-handoff", help="Forget the notes path.")
    ] = False,
    prompt: Annotated[
        list[str] | None,
        typer.Option("--prompt", help="Override a text as NAME=TEXT or NAME=@file."),
    ] = None,
    clear_prompt: Annotated[
        list[str] | None,
        typer.Option("--clear-prompt", help="Go back to the default text of NAME."),
    ] = None,
) -> None:
    """Change a watch's settings; only the flags given change."""
    if handoff is not None and no_handoff:
        raise typer.BadParameter("--handoff and --no-handoff are mutually exclusive")
    body: dict[str, Any] = {}
    if lead is not None:
        body["lead_id"] = lead
    if first is not None:
        body["first"] = first
    if second is not None:
        body["second"] = second
    if handoff is not None or no_handoff:
        body["handoff"] = handoff
    prompts: dict[str, str | None] = dict(_parse_watch_prompts(prompt))
    prompts.update({name: None for name in clear_prompt or []})
    if prompts:
        body["prompts"] = prompts
    if not body:
        raise typer.BadParameter("nothing to change")
    _emit(
        _settings_from_ctx(ctx),
        lambda c: _watch_with_hints(
            c.update_context_watch(session_id, body), _calling_session(c)
        ),
    )


@watch_app.command("phase")
def watch_phase(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
    phase: Annotated[ContextWatchPhase, typer.Argument(help="The decision to record.")],
    grounding: Annotated[
        ContextWatchGrounding | None, typer.Option("--grounding")
    ] = None,
) -> None:
    """Record what the lead decided about a watched session."""
    _emit(
        _settings_from_ctx(ctx),
        lambda c: _watch_with_hints(
            c.set_context_watch_phase(
                session_id, phase.value, grounding.value if grounding else None
            ),
            _calling_session(c),
        ),
    )


@watch_app.command("compact")
def watch_compact(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
    grounding: WatchGroundingOption,
    grounding_only: Annotated[
        bool,
        typer.Option(
            "--grounding-only",
            help="The target was already compacted: send only the grounding.",
        ),
    ] = False,
    force: CompactForceOption = False,
) -> None:
    """Compact a session: send its compact command, then the grounding message."""
    if session_id == _resolve_caller(ctx):
        raise typer.BadParameter("that is this session; use self-compact")
    _emit(
        _settings_from_ctx(ctx),
        lambda c: c.compact_context_watch(
            session_id, grounding.value, grounding_only=grounding_only, force=force
        ),
    )


@watch_app.command("self-compact")
def watch_self_compact(
    ctx: typer.Context,
    grounding: WatchGroundingOption,
    force: SelfCompactForceOption = False,
) -> None:
    """Compact this session once its turn ends. Run it as the last tool call of
    the turn."""
    own = _resolve_caller(ctx)
    if own is None:
        raise typer.BadParameter("this is not a Waypoint session")
    _emit(
        _settings_from_ctx(ctx),
        lambda c: c.compact_context_watch(
            own, grounding.value, own_turn=True, force=force
        ),
    )


@watch_app.command("park")
def watch_park(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
    level: Annotated[
        ContextWatchParkLevel,
        typer.Option(
            "--level",
            help="Which request: at the first threshold, at the second, or "
            "before follow-up work.",
        ),
    ],
    force: ParkForceOption = False,
) -> None:
    """Ask a watched session to park for compaction and record that."""
    _emit(
        _settings_from_ctx(ctx),
        lambda c: c.park_context_watch(session_id, level.value, force=force),
    )


@watch_app.command("stop")
def watch_stop(
    ctx: typer.Context,
    session_id: Annotated[str | None, typer.Argument()] = None,
    all_watches: Annotated[
        bool, typer.Option("--all", help="Stop every watch you lead.")
    ] = False,
    all_leads: Annotated[
        bool, typer.Option("--all-leads", help="With --all: whoever leads them.")
    ] = False,
) -> None:
    """Stop a watch."""
    if (session_id is None) == (not all_watches):
        raise typer.BadParameter("give a session id or --all, not both")
    lead = _lead_scope(ctx, all_leads) if all_watches else None

    def _run(c: WaypointClient) -> dict[str, Any]:
        if session_id is not None:
            targets = [session_id]
        else:
            targets = [w["target_id"] for w in c.list_context_watches(lead)]
        for target in targets:
            c.stop_context_watch(target)
        return {"stopped": targets}

    _emit(_settings_from_ctx(ctx), _run)


@sessions_app.command("reap")
def sessions_reap(
    ctx: typer.Context,
    spawned_by: Annotated[
        str | None,
        typer.Option(
            "--spawned-by", help="Reap only sessions spawned by this session id."
        ),
    ] = None,
    mine: Annotated[
        bool,
        typer.Option(
            "--mine",
            help="Reap only sessions spawned by this session.",
        ),
    ] = False,
    all_sessions: Annotated[
        bool,
        typer.Option(
            "--all",
            help="Reap all sessions regardless of spawner. Required when no scope is given.",
        ),
    ] = False,
    prune_branches: Annotated[
        bool,
        typer.Option(
            "--prune-branches",
            help="Force-delete each reaped worktree's branch even if unmerged. "
            "Use for crew teardown where worker branches are discarded; "
            "leftover branches otherwise collide with a respawn's --worktree.",
        ),
    ] = False,
    tag: Annotated[
        list[str] | None,
        typer.Option(
            "--tag",
            help="Reap only sessions matching key=value (exact) or a bare key "
            "(present). Repeatable; all must match.",
        ),
    ] = None,
    exclude: Annotated[
        list[str] | None,
        typer.Option(
            "--exclude",
            help="Session id(s) to spare from the reap. Repeatable. Use to keep "
            "the standing crew while tearing down overflow.",
        ),
    ] = None,
) -> None:
    """Terminate and delete sessions in bulk."""
    if mine:
        spawned_by = _mine_session(ctx)

    if spawned_by is None and not all_sessions and not tag:
        raise typer.BadParameter(
            "pass --spawned-by <id>, --mine, --all, or --tag to select a scope",
            param_hint="--spawned-by/--mine/--all/--tag",
        )

    excluded = set(exclude or [])

    def _run(client: WaypointClient) -> dict[str, Any]:
        sessions = client.list_sessions(spawned_by=spawned_by, tags=tag)
        reaped: list[str] = []
        failed: list[str] = []
        skipped: list[str] = []
        for session in sessions:
            sid = session["id"]
            if sid in excluded:
                skipped.append(sid)
                continue
            try:
                client.delete(sid, prune_branches=prune_branches)
                reaped.append(sid)
            except Exception:
                failed.append(sid)
        return {"reaped": reaped, "failed": failed, "skipped": skipped}

    _emit(_settings_from_ctx(ctx), _run)


@sessions_app.command("approve")
def sessions_approve(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
    decision: Annotated[str, typer.Argument()],
    text: Annotated[str | None, typer.Option()] = None,
    approval_id: Annotated[str | None, typer.Option()] = None,
) -> None:
    """Respond to an approval request."""
    _emit(
        _settings_from_ctx(ctx),
        lambda c: {
            "session": c.approve(
                session_id, decision, text=text, approval_id=approval_id
            )
        },
    )


@sessions_app.command("answer-question")
def sessions_answer_question(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
    answer: Annotated[
        str,
        typer.Option(
            "--answer",
            help="Answer to the session's pending question: an option's label, "
            "or text where the question takes it.",
        ),
    ],
    tool_use_id: Annotated[
        str | None,
        typer.Option(
            help="Target a specific question by tool-use id. Omit to answer the "
            "newest pending question.",
        ),
    ] = None,
    answers_json: Annotated[
        str | None,
        typer.Option(
            "--answers-json",
            help='Structured per-question answers as JSON, e.g. \'[{"question": '
            '"...", "answer": "...", "notes": "..."}]\'.',
        ),
    ] = None,
) -> None:
    """Answer a session's blocking question (not the same as send or approve)."""
    answers = _parse_answers(answers_json)
    _emit(
        _settings_from_ctx(ctx),
        lambda c: {
            "session": c.answer_question(
                session_id, answer, tool_use_id=tool_use_id, answers=answers
            )
        },
    )


_DeriveTitleOption = Annotated[
    str | None, typer.Option(help="Title for the new session.")
]
_DeriveTagOption = Annotated[
    list[str] | None,
    typer.Option(
        "--tag",
        help="Tag the new session as key=value (or a bare key). Repeatable.",
    ),
]
_DeriveSpawnerOption = Annotated[
    str | None,
    _caller_option(
        help="Owning session; defaults to this session's id when run inside one. "
        "Sets ownership only (the new session keeps the source's permission "
        "mode) and sends MESSAGE as this session."
    ),
]
_DeriveMessageArgument = Annotated[
    str | None,
    typer.Argument(help="Optional first message to send to the new session."),
]


# Past the server's own deadline for a new summary.
_SUMMARY_WAIT_SECONDS = SUMMARY_DEADLINE_SECONDS + 60
# For the summary's note, once the fork has stopped working.
_SUMMARY_NOTE_WAIT_SECONDS = 15.0
_SUMMARY_POLL_SECONDS = 1.0

_AT_COMPACTION = "compaction"
_FROM_SUMMARY = "summary"
_FROM_NOTHING = "nothing"


def _fork_points(
    client: WaypointClient,
    session_id: str,
    start: str | None,
    through: str | None,
    before: int | None,
    focus: str | None,
) -> dict[str, dict[str, Any]]:
    """The fork request's ``start`` and ``end``. The options are read first: a
    server without that route would take the points and fork everything."""
    if start is None and through is None and before is None:
        return {}
    try:
        options = client.get_fork_options(session_id)
    except WaypointError as exc:
        if exc.status_code == 404 and "Not Found" in str(exc):
            raise WaypointError(
                "this server cannot fork part of a session; upgrade it",
                status_code=404,
            ) from exc
        raise
    points: dict[str, dict[str, Any]] = {}
    if start == _FROM_NOTHING:
        points["start"] = {"kind": "nothing"}
    elif start == _AT_COMPACTION:
        points["start"] = {"kind": "compaction"}
    elif start == _FROM_SUMMARY:
        # The server drops a focus the agent does not take.
        summary = options.get("summary")
        if focus and summary is not None and not summary.get("focus"):
            raise WaypointError("this agent's summary takes no focus")
        points["start"] = {"kind": "summary", "focus": focus or ""}
    elif start is not None:
        points["start"] = {"kind": "message", "sequence": int(start)}
    if through == _AT_COMPACTION:
        points["end"] = {"kind": "compaction"}
    elif through is not None:
        points["end"] = {"kind": "through", "sequence": int(through)}
    elif before is not None:
        points["end"] = {"kind": "before", "sequence": before}
    return points


def _await_summary(client: WaypointClient, session_id: str) -> None:
    """Wait for a new fork's summary, as its page reports it. Raises when there
    is none."""
    deadline = time.monotonic() + _SUMMARY_WAIT_SECONDS
    rested_at: float | None = None
    while True:
        events = client.get_events(session_id, messages=4).get("events", [])
        for event in events:
            method = event.get("metadata", {}).get("method")
            if method == FORK_SUMMARY_METHOD:
                return
            if method == FORK_FAILED_METHOD:
                raise WaypointError(str(event.get("text")))
        now = time.monotonic()
        if client.get_session(session_id).get("status") in ("starting", "running"):
            rested_at = None
        elif rested_at is None:
            rested_at = now
        # A server restarted in the middle notes nothing.
        if now > deadline or (
            rested_at is not None and now - rested_at > _SUMMARY_NOTE_WAIT_SECONDS
        ):
            raise WaypointError("the server did not report the summary")
        time.sleep(_SUMMARY_POLL_SECONDS)


def _derive_session(
    ctx: typer.Context,
    derive: Callable[[WaypointClient], Callable[..., dict[str, Any]]],
    session_id: str,
    message: str | None,
    title: str | None,
    tag: list[str] | None,
    spawner_session_id: str | None,
    points_of: Callable[[WaypointClient], dict[str, dict[str, Any]]] | None = None,
) -> None:
    tags = _parse_tags(tag)

    def _run(c: WaypointClient) -> dict[str, Any]:
        points = points_of(c) if points_of is not None else {}
        created = derive(c)(
            session_id,
            spawner_session_id=spawner_session_id,
            title=title,
            tags=tags,
            **points,
        )
        if message is None:
            return {"session": created}
        try:
            if points.get("start", {}).get("kind") == "summary":
                _await_summary(c, created["id"])
            sent = c.send_input(
                created["id"], message, sender_session_id=spawner_session_id
            )
        except WaypointError as exc:
            return {"session": {**created, "send": "failed"}, "error": str(exc)}
        return {"session": sent}

    result = _run_client(_settings_from_ctx(ctx), _run)
    typer.echo(json.dumps(result, indent=2))
    if result["session"].get("send") in {"failed", "unknown"}:
        raise typer.Exit(code=1)


@sessions_app.command("fork")
def sessions_fork(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
    message: _DeriveMessageArgument = None,
    title: _DeriveTitleOption = None,
    tag: _DeriveTagOption = None,
    spawner_session_id: _DeriveSpawnerOption = None,
    start: Annotated[
        str | None,
        typer.Option(
            "--from",
            help="Where the fork's conversation starts: the last `compaction`, a "
            "new `summary`, `nothing`, or the turn holding this event sequence. "
            "The default is the beginning.",
            metavar="SEQUENCE|compaction|summary|nothing",
        ),
    ] = None,
    through: Annotated[
        str | None,
        typer.Option(
            help="End with the turn holding this event sequence, or `compaction` "
            "to end with the last compaction. The default is now.",
            metavar="SEQUENCE|compaction",
        ),
    ] = None,
    before: Annotated[
        int | None,
        typer.Option(
            help="End just before the turn holding this event sequence.",
            metavar="SEQUENCE",
        ),
    ] = None,
    focus: Annotated[
        str | None,
        typer.Option(help="What a new summary should keep, with --from summary."),
    ] = None,
) -> None:
    """Fork a session: a new session that continues a copy of its conversation.

    The web composer's ``/fork``; needs a fork-capable backend. A fork does not
    revert files. With MESSAGE, sends it to the new
    session, after its summary with ``--from summary``; if it can't be
    delivered, prints the new session with ``"send": "failed"`` (or
    ``"unknown"``) and exits 1.
    """
    if through is not None and before is not None:
        raise typer.BadParameter("--through and --before cannot be combined")
    if through not in (None, _AT_COMPACTION) and not str(through).isdigit():
        raise typer.BadParameter("--through takes an event sequence or `compaction`")
    named = (None, _AT_COMPACTION, _FROM_SUMMARY, _FROM_NOTHING)
    if start not in named and not str(start).isdigit():
        raise typer.BadParameter(
            "--from takes an event sequence, `compaction`, `summary` or `nothing`"
        )
    if start == _FROM_NOTHING:
        for option, value in (
            ("--through", through),
            ("--before", before),
            ("--focus", focus),
        ):
            if value is not None:
                raise typer.BadParameter(
                    f"--from nothing and {option} cannot be combined"
                )
    if focus is not None and start != _FROM_SUMMARY:
        raise typer.BadParameter("--focus needs --from summary")
    _derive_session(
        ctx,
        lambda c: c.fork_session,
        session_id,
        message,
        title,
        tag,
        spawner_session_id,
        points_of=lambda c: _fork_points(c, session_id, start, through, before, focus),
    )


@sessions_app.command("clone")
def sessions_clone(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
    message: _DeriveMessageArgument = None,
    title: _DeriveTitleOption = None,
    tag: _DeriveTagOption = None,
    spawner_session_id: _DeriveSpawnerOption = None,
) -> None:
    """Start a fresh session with another session's launch settings.

    The web composer's ``/new``: same backend, cwd, transport, model, effort,
    permission mode, account profile, args, and launch env; no conversation.
    MESSAGE behaves as in ``fork``.
    """
    _derive_session(
        ctx,
        lambda c: c.clone_session,
        session_id,
        message,
        title,
        tag,
        spawner_session_id,
    )


@sessions_app.command("reattach")
def sessions_reattach(
    ctx: typer.Context, session_id: Annotated[str, typer.Argument()]
) -> None:
    """Revive an exited or errored session without sending it a message.

    On a live session this restarts the agent process and ends any running turn.
    """
    _emit(_settings_from_ctx(ctx), lambda c: {"session": c.reattach(session_id)})


@sessions_app.command("resume")
def sessions_resume(
    ctx: typer.Context, session_id: Annotated[str, typer.Argument()]
) -> None:
    """Press Enter in a live terminal pane, or revive an exited session.

    Live resume applies to tmux / claude_tty panes; other transports reject it.
    The session goes running only when the Enter submits a typed message.
    Refused while a dialog is open.
    """
    _emit(_settings_from_ctx(ctx), lambda c: {"session": c.resume(session_id)})


@sessions_app.command("history")
def sessions_history(
    ctx: typer.Context,
    query: Annotated[
        str,
        typer.Argument(
            help="Search query, as in the dashboard: space-separated terms are "
            'ANDed, OR separates groups; a term is a word, "quoted phrase", or '
            "/regex/, optionally prefixed by a field (title:, repo:, branch:, "
            "dir:, agent:, status:, ...). Empty lists everything.",
        ),
    ] = "",
    cursor: Annotated[
        str | None,
        typer.Option(help="Continue from a previous page's `cursor`."),
    ] = None,
    limit: Annotated[
        int,
        typer.Option(min=0, max=100, help="Page size (0 returns only `total`)."),
    ] = 20,
    exclude_source: Annotated[
        list[str] | None,
        typer.Option(
            "--exclude-source",
            help="Skip sessions of this source (e.g. assistant). Repeatable.",
        ),
    ] = None,
) -> None:
    """Page exited, unpinned sessions, newest activity first.

    Prints ``{sessions, has_more, cursor, total}``; pass ``cursor`` back with
    ``--cursor`` for the next page.
    """
    _emit(
        _settings_from_ctx(ctx),
        lambda c: c.list_history(
            query, cursor=cursor, limit=limit, exclude_sources=exclude_source
        ),
    )


@sessions_app.command("approve-plan")
def sessions_approve_plan(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
    plan_item_id: Annotated[
        str,
        typer.Option(
            "--plan-item-id",
            help="The plan event's `item_id` (an `item_type: plan` event in "
            "`sessions events --compact`).",
        ),
    ],
    decision: Annotated[
        PlanDecision,
        typer.Option(
            help="accept / acceptForSession leave plan mode and run the plan; "
            "decline / cancel stay in plan mode."
        ),
    ] = PlanDecision.ACCEPT,
    text: Annotated[
        str | None, typer.Option(help="Note sent to the agent with the decision.")
    ] = None,
) -> None:
    """Decide a plan-mode session's proposed plan (not the same as approve)."""
    _emit(
        _settings_from_ctx(ctx),
        lambda c: {
            "session": c.approve_plan(
                session_id, plan_item_id, decision.value, text=text
            )
        },
    )


@sessions_app.command("cancel-question")
def sessions_cancel_question(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
    tool_use_id: Annotated[
        str | None,
        typer.Option(
            help="Target a specific question by tool-use id. Omit to cancel the "
            "newest pending question.",
        ),
    ] = None,
) -> None:
    """Dismiss a session's pending question without answering it."""
    _emit(
        _settings_from_ctx(ctx),
        lambda c: {"session": c.cancel_question(session_id, tool_use_id)},
    )


_HeldIdArgument = Annotated[
    str, typer.Argument(help="The held message's id (from `held list`).")
]


@held_app.command("list")
def held_list(ctx: typer.Context, session_id: Annotated[str, typer.Argument()]) -> None:
    """List the messages a session is holding, oldest first."""
    _emit(
        _settings_from_ctx(ctx),
        lambda c: {"held_messages": c.list_held_messages(session_id)},
    )


@held_app.command("release")
def held_release(ctx: typer.Context, held_id: _HeldIdArgument) -> None:
    """Deliver one held message now, even while its session is in Focus."""
    _emit(
        _settings_from_ctx(ctx),
        lambda c: {"session": c.release_held_message(held_id)},
    )


@held_app.command("release-all")
def held_release_all(
    ctx: typer.Context, session_id: Annotated[str, typer.Argument()]
) -> None:
    """Deliver every message a session holds, from any sender, now."""
    _emit(
        _settings_from_ctx(ctx),
        lambda c: {"session": c.release_held_messages(session_id)},
    )


@held_app.command("cancel")
def held_cancel(ctx: typer.Context, held_id: _HeldIdArgument) -> None:
    """Discard one held message without delivering it."""

    def _run(c: WaypointClient) -> dict[str, Any]:
        c.cancel_held_message(held_id)
        return {"cancelled": held_id}

    _emit(_settings_from_ctx(ctx), _run)


@held_app.command("cancel-all")
def held_cancel_all(
    ctx: typer.Context, session_id: Annotated[str, typer.Argument()]
) -> None:
    """Discard every message a session holds, from any sender."""

    def _run(c: WaypointClient) -> dict[str, Any]:
        c.cancel_held_messages(session_id)
        return {"session_id": session_id, "cancelled": "all"}

    _emit(_settings_from_ctx(ctx), _run)


@sessions_app.command("import")
def sessions_import(
    ctx: typer.Context,
    backend: Annotated[str, typer.Argument()],
    json_source: Annotated[
        str | None,
        typer.Option(
            "--json",
            help="Path to a JSON object body, or - to read it from stdin.",
            metavar="FILE|-",
        ),
    ] = None,
    thread_id: Annotated[
        str | None,
        typer.Option("--thread-id", help="Backend-native thread id to import."),
    ] = None,
    import_history: Annotated[
        bool | None,
        typer.Option(
            "--import-history/--no-import-history",
            help=(
                "Replay the thread's prior conversation into the new session's "
                "transcript (default). --no-import-history starts empty and only "
                "resumes the agent's own context."
            ),
        ),
    ] = None,
    launch_env: Annotated[
        list[str] | None,
        typer.Option(
            "--launch-env",
            help=(
                "Environment variable for the agent process as KEY=VALUE. "
                "Repeatable; values may contain '='."
            ),
        ),
    ] = None,
    account_profile: Annotated[
        str | None,
        typer.Option(
            "--account-profile",
            help="Import (list + resume) under this account/config profile "
            "(see `accounts list`).",
        ),
    ] = None,
) -> None:
    """Import a backend-native thread into Waypoint.

    Provide the request body via ``--json`` and/or the individual flags; an
    explicit flag overrides the same field in the JSON body.
    """
    body = _parse_json_object(json_source) if json_source is not None else {}
    if thread_id is not None:
        body["thread_id"] = thread_id
    if import_history is not None:
        body["import_history"] = import_history
    if launch_env is not None:
        body["launch_env"] = _parse_launch_env(launch_env)
    if account_profile is not None:
        body["account_profile_id"] = account_profile
    if not body.get("thread_id"):
        raise typer.BadParameter("pass --thread-id or a --json body with thread_id")
    _emit(
        _settings_from_ctx(ctx),
        lambda c: {"session": c.import_thread(backend, body)},
    )


@sessions_app.command("output")
def sessions_output(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
    messages: Annotated[int | None, typer.Option()] = None,
    text: Annotated[
        bool,
        typer.Option(
            "--text",
            help="Print only the concatenated agent output text for shell piping.",
        ),
    ] = False,
    raw: Annotated[
        bool,
        typer.Option(
            "--raw",
            help="Return events as stored, without coalescing.",
        ),
    ] = False,
    compact: Annotated[
        bool,
        typer.Option(
            "--compact",
            help=(
                "Print a compact agent-readable transcript as messages without "
                "raw backend metadata."
            ),
        ),
    ] = False,
) -> None:
    """Show just the conversational transcript from a session."""
    if compact and text:
        typer.echo("error: --compact cannot be combined with --text", err=True)
        raise typer.Exit(code=1)
    if compact and raw:
        typer.echo("error: --compact cannot be combined with --raw", err=True)
        raise typer.Exit(code=1)

    if text:
        page = _run_client(
            _settings_from_ctx(ctx),
            lambda c: _events_page(c, session_id, messages),
        )
        if not raw:
            from waypoint.events import coalesce_events

            page["events"] = coalesce_events(page["events"])

        agent_text = ("\n\n" if not raw else "").join(
            event["text"]
            for event in _conversation_events(page)
            if event.get("kind") == "agent_output"
        )
        typer.echo(agent_text, nl=False)
        return

    def _get_and_process(c: WaypointClient) -> dict[str, Any]:
        page = _events_page(c, session_id, messages)
        if not raw:
            from waypoint.events import coalesce_events

            page["events"] = coalesce_events(page["events"])
        if compact:
            return _compact_transcript_page(page)
        return {"events": _conversation_events(page)}

    _emit(
        _settings_from_ctx(ctx),
        _get_and_process,
    )


@notifications_app.command("status")
def notifications_status(ctx: typer.Context) -> None:
    """Show notification channel health and delivery counts (by status)."""
    _emit(_settings_from_ctx(ctx), lambda c: c.get_notifications_status())


@board_app.command("post")
def board_post(
    ctx: typer.Context,
    channel: Annotated[str, typer.Argument()],
    text: Annotated[str, typer.Argument()],
    key: Annotated[
        str | None,
        typer.Option(
            "--key", help="Upsert this (channel, key) cell instead of appending."
        ),
    ] = None,
    meta: Annotated[
        list[str] | None,
        typer.Option("--meta", help="Attach metadata as key=value. Repeatable."),
    ] = None,
    author_session_id: Annotated[
        str | None,
        _caller_option(
            help="Authoring session; defaults to this session's id. "
            "Keyed cells are pruned when that session is deleted; "
            "keyless log posts survive as durable history."
        ),
    ] = None,
) -> None:
    """Post to a board channel (append, or upsert a cell with --key)."""
    metadata = _parse_meta(meta)
    _emit(
        _settings_from_ctx(ctx),
        lambda c: {
            "entry": c.post_board(
                channel,
                text,
                key=key,
                author_session_id=author_session_id,
                metadata=metadata,
            )
        },
    )


@board_app.command("read")
def board_read(
    ctx: typer.Context,
    channel: Annotated[str, typer.Argument()],
    since: Annotated[
        int | None,
        typer.Option("--since", help="Only entries with an id greater than this."),
    ] = None,
    key: Annotated[
        str | None, typer.Option("--key", help="Only the cell with this key.")
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option(
            "--json", help="Emit structured JSON instead of the rendered view."
        ),
    ] = False,
) -> None:
    """Read entries from a board channel.

    Default view: a Cells section followed by a Log section (newest-first).
    With --json: ``{"channel": ..., "cells": [...], "log": [...]}``.
    """
    entries = _run_client(
        _settings_from_ctx(ctx), lambda c: c.read_board(channel, since=since, key=key)
    )
    cells = [e for e in entries if e.get("key") is not None]
    log = [e for e in entries if e.get("key") is None]

    if key is not None and not cells:
        typer.echo(f"no cell '{key}' matched in {channel}", err=True)

    if json_output:
        typer.echo(
            json.dumps({"channel": channel, "cells": cells, "log": log}, indent=2)
        )
        return

    typer.echo(f"=== Cells ({channel}) ===")
    if cells:
        for cell in cells:
            meta_str = "  ".join(
                f"{k}={v}" for k, v in (cell.get("metadata") or {}).items()
            )
            line = cell.get("key", "")
            if meta_str:
                line += f"  [{meta_str}]"
            line += f"  {cell.get('text', '')}"
            typer.echo(line)
    else:
        typer.echo("(no cells)")

    typer.echo(f"\n=== Log ({channel}) ===")
    if log:
        for post in reversed(log):
            ts = post.get("created_at", "")
            author = post.get("author_label") or post.get("author_session_id") or "—"
            typer.echo(f"{ts}  {author}: {post.get('text', '')}")
    else:
        typer.echo("(no posts)")


@board_app.command("ready")
def board_ready(
    ctx: typer.Context,
    channel: Annotated[str, typer.Argument()],
) -> None:
    """List tasks in a channel whose deps are all done (read-only helper).

    Reads the ``task:``/``status:`` cell convention and reports the tasks that
    are pending with every dependency satisfied. This is a convenience view; it
    enforces nothing and stays out of the way of the skill-side task logic.
    """
    entries = _run_client(_settings_from_ctx(ctx), lambda c: c.read_board(channel))
    ready = compute_ready_tasks(entries)
    typer.echo(json.dumps({"channel": channel, "ready": ready}, indent=2))


@board_app.command("log")
def board_log(
    ctx: typer.Context,
    channel: Annotated[str, typer.Argument()],
    since: Annotated[
        int | None,
        typer.Option("--since", help="Only posts with an id greater than this."),
    ] = None,
    author: Annotated[
        str | None,
        typer.Option("--author", help="Filter by author session id."),
    ] = None,
    grep: Annotated[
        str | None,
        typer.Option("--grep", help="Substring match on post text (case-insensitive)."),
    ] = None,
    limit: Annotated[
        int | None,
        typer.Option("--limit", help="Maximum number of posts to show."),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option(
            "--json", help="Emit structured JSON instead of the rendered view."
        ),
    ] = False,
) -> None:
    """Show the append-log (keyless posts) for a channel, newest-first."""
    entries = _run_client(
        _settings_from_ctx(ctx), lambda c: c.read_board(channel, since=since)
    )
    posts = [e for e in entries if e.get("key") is None]

    if author is not None:
        posts = [p for p in posts if p.get("author_session_id") == author]
        if not posts:
            typer.echo(f"no posts by '{author}' matched in {channel}", err=True)

    if grep is not None:
        posts = [p for p in posts if grep.lower() in (p.get("text") or "").lower()]
        if not posts:
            typer.echo(f"no posts matching '{grep}' matched in {channel}", err=True)

    posts = list(reversed(posts))
    if limit is not None:
        posts = posts[:limit]

    if json_output:
        typer.echo(json.dumps(posts, indent=2))
        return

    if posts:
        for post in posts:
            ts = post.get("created_at", "")
            author_label = (
                post.get("author_label") or post.get("author_session_id") or "—"
            )
            typer.echo(f"{ts}  {author_label}: {post.get('text', '')}")
    else:
        typer.echo("(no posts)")


@board_app.command("channels")
def board_channels(ctx: typer.Context) -> None:
    """List board channels and their entry counts."""
    _emit(_settings_from_ctx(ctx), lambda c: {"channels": c.list_board_channels()})


@board_app.command("clear")
def board_clear(
    ctx: typer.Context,
    channel: Annotated[str, typer.Argument()],
    keep_last: Annotated[
        int | None,
        typer.Option(
            "--keep-last",
            help="Retain the N most-recent log posts; cells are always dropped.",
            min=1,
        ),
    ] = None,
    actor_session_id: Annotated[
        str | None,
        _caller_option(
            help="Clearing session; defaults to this session's id. A wake "
            "subscriber is not woken by its own board clear."
        ),
    ] = None,
) -> None:
    """Remove all posts from a channel, keeping the (now empty) channel.

    With --keep-last N, the N most-recent keyless log posts are kept; cells
    are always deleted.
    """
    _emit(
        _settings_from_ctx(ctx),
        lambda c: c.clear_board(
            channel, keep_last=keep_last, actor_session_id=actor_session_id
        ),
    )


@board_app.command("delete")
def board_delete(
    ctx: typer.Context,
    channel: Annotated[str, typer.Argument()],
    actor_session_id: Annotated[
        str | None,
        _caller_option(
            help="Deleting session; defaults to this session's id. A wake "
            "subscriber is not woken by its own board delete."
        ),
    ] = None,
) -> None:
    """Delete a channel entirely, posts and all."""
    _emit(
        _settings_from_ctx(ctx),
        lambda c: c.delete_board(channel, actor_session_id=actor_session_id),
    )


@board_app.command("delete-entry")
def board_delete_entry(
    ctx: typer.Context,
    channel: Annotated[str, typer.Argument()],
    entry_id: Annotated[int, typer.Argument()],
    actor_session_id: Annotated[
        str | None,
        _caller_option(
            help="Deleting session; defaults to this session's id. A wake "
            "subscriber is not woken by its own board-entry delete."
        ),
    ] = None,
) -> None:
    """Delete a single post (log entry or cell) by its id."""
    _emit(
        _settings_from_ctx(ctx),
        lambda c: c.delete_board_entry(
            channel, entry_id, actor_session_id=actor_session_id
        ),
    )


@board_app.command("edit-entry")
def board_edit_entry(
    ctx: typer.Context,
    channel: Annotated[str, typer.Argument()],
    entry_id: Annotated[int, typer.Argument()],
    text: Annotated[str, typer.Argument()],
    meta: Annotated[
        list[str] | None,
        typer.Option("--meta", help="Replace metadata with key=value. Repeatable."),
    ] = None,
    author_session_id: Annotated[
        str | None,
        _caller_option(
            help="Editing session; defaults to this session's id so its own "
            "board-update wake self-excludes."
        ),
    ] = None,
) -> None:
    """Edit a post's text and metadata in place (the cell key is immutable)."""
    metadata = _parse_meta(meta)
    _emit(
        _settings_from_ctx(ctx),
        lambda c: {
            "entry": c.update_board_entry(
                channel, entry_id, text, metadata, author_session_id=author_session_id
            )
        },
    )


@board_app.command("set-meta")
def board_set_meta(
    ctx: typer.Context,
    channel: Annotated[str, typer.Argument()],
    meta: Annotated[
        list[str] | None,
        typer.Option("--meta", help="Set metadata key=value. Repeatable."),
    ] = None,
    key: Annotated[
        str | None, typer.Option("--key", help="Cell key to target.")
    ] = None,
    entry_id: Annotated[
        int | None, typer.Option("--entry-id", help="Entry id to target.")
    ] = None,
    merge: Annotated[
        bool,
        typer.Option(
            "--merge/--replace",
            help="Merge --meta into the existing metadata (patch) instead of "
            "replacing the whole blob.",
        ),
    ] = False,
    unset: Annotated[
        list[str] | None,
        typer.Option("--unset", help="Remove metadata key(s). Repeatable."),
    ] = None,
    author_session_id: Annotated[
        str | None,
        _caller_option(
            help="Editing session; defaults to this session's id so its own "
            "board-update wake self-excludes."
        ),
    ] = None,
) -> None:
    """Update a keyed cell's metadata without changing its text."""
    if key is None and entry_id is None:
        raise typer.BadParameter("Provide --key or --entry-id.")
    if key is not None and entry_id is not None:
        raise typer.BadParameter("--key and --entry-id are mutually exclusive.")
    metadata = _parse_meta(meta)

    def _run(c: WaypointClient) -> dict[str, Any]:
        if key is not None:
            entries = c.read_board(channel, key=key)
            if not entries:
                typer.echo(f"error: no entry with key '{key}' in {channel}", err=True)
                raise typer.Exit(code=1)
            eid: int = entries[0]["id"]
        else:
            assert entry_id is not None
            eid = entry_id
        return {
            "entry": c.update_board_entry(
                channel,
                eid,
                text=None,
                metadata=metadata,
                merge=merge,
                unset=unset,
                author_session_id=author_session_id,
            )
        }

    _emit(_settings_from_ctx(ctx), _run)


@board_app.command("wait")
def board_wait(
    ctx: typer.Context,
    channels: Annotated[
        list[str] | None,
        typer.Option(
            "--channels",
            help="Channel glob to wait on (fnmatch, e.g. 'ticket-*'). Repeatable.",
        ),
    ] = None,
    since: Annotated[
        int | None,
        typer.Option(
            "--since",
            help="Only entries with an id greater than this; defaults to the "
            "highest id present at connect.",
        ),
    ] = None,
    timeout: Annotated[
        str | None,
        typer.Option(
            "--timeout",
            help="Give up after this duration (e.g. 5m, 2h); exit 124 on timeout.",
        ),
    ] = None,
) -> None:
    """Block until a watched board channel gets a new entry, or time out.

    Emits ``{"outcome": ..., "channel": ..., "entries": [...]}`` where outcome is
    ``changed`` or ``timeout``. Exit codes: 0 on changed, 124 on timeout. Prefers
    the global WS stream, falling back to polling. An interactive convenience —
    not the manager's loop driver.
    """
    if not channels:
        raise typer.BadParameter("provide at least one --channels glob")
    timeout_seconds = _parse_duration(timeout) if timeout is not None else None
    outcomes: list[str] = []

    def run(c: WaypointClient) -> dict[str, Any]:
        result = asyncio.run(_wait_for_board(c, channels, since, timeout_seconds))
        outcomes.append(result.outcome)
        return {
            "outcome": result.outcome,
            "channel": result.channel,
            "entries": result.entries,
        }

    _emit(_settings_from_ctx(ctx), run)
    if outcomes and outcomes[0] == "timeout":
        raise typer.Exit(code=WAIT_TIMEOUT_EXIT_CODE)


@inbox_app.command("post")
def inbox_post(
    ctx: typer.Context,
    json_source: Annotated[
        str,
        typer.Option(
            "--json",
            help="Path to a JSON object body ({subject, blocks[]}), or - for stdin.",
            metavar="FILE|-",
        ),
    ],
    from_session_id: Annotated[
        str | None,
        _caller_option(
            help="Requesting session; defaults to this session's id. Reply "
            "attachments are pinned into this session's store."
        ),
    ] = None,
    attach: Annotated[
        list[Path] | None,
        typer.Option(
            "--attach",
            help="Local file to upload to the sender session and attach as an "
            "openable block, inserted before the first question/approval block "
            "(appended when the item is non-interactive). Repeatable; order is "
            "preserved.",
            metavar="PATH",
        ),
    ] = None,
) -> None:
    """Post an inbox item. The body is JSON because a multi-block item is
    inherently structured; skills build the block list. ``--attach`` uploads a
    local file to the sender session and threads it in as an openable block."""
    body = _parse_json_object(json_source)
    subject = body.get("subject")
    blocks = body.get("blocks", [])
    if not isinstance(subject, str) or not subject:
        raise typer.BadParameter("--json must include a non-empty 'subject'")
    if not isinstance(blocks, list):
        raise typer.BadParameter("--json 'blocks' must be a list")
    raw_sender = from_session_id or body.get("from_session_id")
    resolved_session = (
        raw_sender if isinstance(raw_sender, str) and raw_sender else None
    )
    # Validate the sender and paths before any upload, so a bad --attach fails
    # before posting.
    if attach:
        if resolved_session is None:
            raise typer.BadParameter(
                "--attach requires a sender session: run it in a session, pass "
                "--from-session-id, or include 'from_session_id' in the --json body."
            )
        for path in attach:
            if not path.is_file():
                raise typer.BadParameter(f"--attach is not a readable file: {path}")

    def run(c: WaypointClient) -> dict[str, Any]:
        attachment_blocks: list[dict[str, Any]] = []
        if attach:
            assert resolved_session is not None  # guarded above
            for path in attach:
                spec = c.upload_attachment(resolved_session, path)
                attachment_blocks.append(
                    {
                        "type": "attachment",
                        "ref": {
                            "session_id": resolved_session,
                            "attachment_id": spec["id"],
                        },
                    }
                )
        merged = _splice_inbox_attachment_blocks(blocks, attachment_blocks)
        return {"item": c.post_inbox(subject, merged, from_session_id=resolved_session)}

    _emit(_settings_from_ctx(ctx), run)


@inbox_app.command("get")
def inbox_get(ctx: typer.Context, item_id: Annotated[str, typer.Argument()]) -> None:
    """Read a single inbox item, including block answers and replies."""
    _emit(_settings_from_ctx(ctx), lambda c: {"item": c.get_inbox(item_id)})


@inbox_app.command("list")
def inbox_list(
    ctx: typer.Context,
    status: Annotated[
        str | None,
        typer.Option("--status", help="Filter by status: open | resolved."),
    ] = None,
    q: Annotated[
        str | None,
        typer.Option("--q", help="Search subject + sender label."),
    ] = None,
    limit: Annotated[
        int | None, typer.Option("--limit", help="Page size (default 20).")
    ] = None,
    cursor: Annotated[
        str | None, typer.Option("--cursor", help="Load-more cursor from a prior page.")
    ] = None,
) -> None:
    """List inbox items (status filter, subject/label search, load-more)."""
    _emit(
        _settings_from_ctx(ctx),
        lambda c: c.list_inbox(status=status, query=q, limit=limit, cursor=cursor),
    )


@inbox_app.command("answer")
def inbox_answer(
    ctx: typer.Context,
    item_id: Annotated[str, typer.Argument()],
    block_id: Annotated[str, typer.Argument()],
    answer_json: Annotated[
        str | None,
        typer.Option(
            "--answer-json",
            help='JSON answer for the block, e.g. \'{"selected":["yes"]}\' '
            'or \'{"decision":"approve"}\'.',
        ),
    ] = None,
    notes: Annotated[
        str | None,
        typer.Option("--notes", help="Free-text reply note attached to the block."),
    ] = None,
    attach: Annotated[
        list[str] | None,
        typer.Option(
            "--attach",
            help="Attach an existing blob as session_id:attachment_id. Repeatable.",
        ),
    ] = None,
    actor_session_id: Annotated[
        str | None,
        _caller_option(
            help="Answering session; defaults to this session's id. A wake "
            "subscriber is not woken by its own answer (a human answer, with no "
            "session, does wake it)."
        ),
    ] = None,
) -> None:
    """Answer and/or reply to one block (scripting path; the UI is primary)."""
    answer: dict[str, Any] | None = None
    if answer_json is not None:
        try:
            parsed = json.loads(answer_json)
        except json.JSONDecodeError as exc:
            raise typer.BadParameter(f"--answer-json is not valid JSON: {exc}") from exc
        if not isinstance(parsed, dict):
            raise typer.BadParameter("--answer-json must be a JSON object")
        answer = parsed
    reply: dict[str, Any] | None = None
    if notes is not None or attach:
        attachments: list[dict[str, str]] = []
        for item in attach or []:
            session_part, sep, attachment_part = item.partition(":")
            if not sep or not session_part or not attachment_part:
                raise typer.BadParameter(
                    f"--attach expects session_id:attachment_id, got: {item}"
                )
            attachments.append(
                {"session_id": session_part, "attachment_id": attachment_part}
            )
        reply = {"notes": notes, "attachments": attachments}
    if answer is None and reply is None:
        raise typer.BadParameter("provide --answer-json and/or --notes/--attach")
    _emit(
        _settings_from_ctx(ctx),
        lambda c: {
            "item": c.submit_inbox_block(
                item_id,
                block_id,
                answer=answer,
                reply=reply,
                actor_session_id=actor_session_id,
            )
        },
    )


@inbox_app.command("read")
def inbox_read(
    ctx: typer.Context,
    item_id: Annotated[str, typer.Argument()],
    actor_session_id: Annotated[
        str | None,
        _caller_option(
            help="Reading session; defaults to this session's id. A wake "
            "subscriber is not woken by its own mark-read."
        ),
    ] = None,
) -> None:
    """Mark an item read (resolves a no-action FYI item)."""
    _emit(
        _settings_from_ctx(ctx),
        lambda c: {
            "item": c.mark_inbox_read(item_id, actor_session_id=actor_session_id)
        },
    )


@inbox_app.command("delete")
def inbox_delete(ctx: typer.Context, item_id: Annotated[str, typer.Argument()]) -> None:
    """Delete an inbox item (a waiting lead sees a terminal ``gone`` outcome)."""
    _emit(_settings_from_ctx(ctx), lambda c: c.delete_inbox(item_id))


@inbox_app.command("wait")
def inbox_wait(
    ctx: typer.Context,
    item_id: Annotated[str, typer.Argument()],
    until: Annotated[
        str | None,
        typer.Option(
            "--until",
            help="resolved (all required blocks answered) or update (first "
            "change past --since). Defaults to resolved.",
        ),
    ] = None,
    since: Annotated[
        int | None,
        typer.Option(
            "--since",
            help="Version baseline for --until update; defaults to the version "
            "observed at connect.",
        ),
    ] = None,
    timeout: Annotated[
        str | None,
        typer.Option(
            "--timeout",
            help="Give up after this duration (e.g. 5m, 2h); exit 124 on timeout.",
        ),
    ] = None,
) -> None:
    """Block until an item resolves, changes, or is deleted.

    Emits ``{"outcome": ..., "item": ...}`` where outcome is resolved, update,
    timeout, or gone. Exit codes: 0 on resolved/update, 124 on timeout, 3 on
    gone — so a lead can branch in a shell chain. Prefers the WS stream,
    falling back to polling.
    """
    until_set = parse_inbox_wait_until(until)
    timeout_seconds = _parse_duration(timeout) if timeout is not None else None
    outcomes: list[str] = []

    def run(c: WaypointClient) -> dict[str, Any]:
        result = asyncio.run(
            _wait_for_inbox(c, item_id, until_set, since, timeout_seconds)
        )
        outcomes.append(result.outcome)
        return {"outcome": result.outcome, "item": result.item}

    _emit(_settings_from_ctx(ctx), run)
    code = inbox_wait_exit_code(outcomes[0]) if outcomes else 1
    if code:
        raise typer.Exit(code=code)


@schedule_app.command("list")
def schedule_list(ctx: typer.Context) -> None:
    """List all scheduled sessions and whether the scheduler is held."""
    _emit(_settings_from_ctx(ctx), lambda c: c.list_schedules())


@schedule_app.command("hold")
def schedule_hold(ctx: typer.Context) -> None:
    """Hold automatic delivery: nothing scheduled fires and held messages are not
    released on their own, until `schedule resume`. Explicit sends still work."""
    _emit(_settings_from_ctx(ctx), lambda c: c.hold_scheduler())


@schedule_app.command("resume")
def schedule_resume(ctx: typer.Context) -> None:
    """Resume automatic delivery: due scheduled items fire and held messages
    release as usual."""
    _emit(_settings_from_ctx(ctx), lambda c: c.resume_scheduler())


@schedule_app.command("create")
def schedule_create(
    ctx: typer.Context,
    backend: Annotated[
        str | None,
        typer.Option(callback=_validate_backend, autocompletion=_complete_backend),
    ] = None,
    cwd: Annotated[
        str | None, typer.Option(help="Working directory for the session.")
    ] = None,
    preset: Annotated[
        str | None,
        typer.Option(
            "--preset",
            help="Apply a session preset (by id or name) before scheduling. "
            "Explicit flags override preset values.",
        ),
    ] = None,
    no_preset: Annotated[
        bool,
        typer.Option(
            "--no-preset",
            help="Do not apply the default preset when --preset is unset.",
        ),
    ] = False,
    launch_target_id: Annotated[str | None, typer.Option()] = None,
    launch_mode: Annotated[str | None, typer.Option()] = None,
    transport: Annotated[
        str | None,
        typer.Option(
            help="Pin the transport (interface) the scheduled agent is driven "
            "over: 'claude_cli' (Chat), 'claude_tty' (Emulated), or 'tmux' "
            "(Terminal). Must be one of the agent's supported transports; takes "
            "precedence over --launch-mode. Omit to use the agent's default "
            "transport (claude_code defaults to Emulated).",
        ),
    ] = None,
    title: Annotated[str | None, typer.Option()] = None,
    model: Annotated[str | None, typer.Option()] = None,
    effort: Annotated[str | None, typer.Option()] = None,
    permission_mode: Annotated[str | None, typer.Option()] = None,
    prompt: Annotated[
        str | None,
        typer.Option("--prompt", help="Initial prompt sent to the session on launch."),
    ] = None,
    launch_env: Annotated[
        list[str] | None,
        typer.Option(
            "--launch-env",
            help=(
                "Environment variable for the agent process as KEY=VALUE. "
                "Repeatable; values may contain '='."
            ),
        ),
    ] = None,
    delay_seconds: Annotated[
        int | None,
        typer.Option(help="Launch this many seconds from now."),
    ] = None,
    scheduled_at: Annotated[
        str | None,
        typer.Option(help="ISO 8601 datetime at which to launch the session."),
    ] = None,
    cron: Annotated[
        str | None,
        typer.Option(help=_CRON_HELP),
    ] = None,
    timezone: Annotated[
        str | None,
        typer.Option(help=_TIMEZONE_HELP),
    ] = None,
    start_at: Annotated[
        str | None,
        typer.Option(help=_START_AT_HELP),
    ] = None,
    account_profile: Annotated[
        str | None,
        typer.Option(
            "--account-profile",
            help="Launch under this account/config profile (agent backends that "
            "host profiles only; see `accounts list`).",
        ),
    ] = None,
    usage_limit_source: Annotated[
        str | None,
        typer.Option(
            "--usage-limit-source",
            help="Rate-limit readout source: 'plugin' or 'usage_provider' "
            "(requires --usage-provider and --usage-provider-account). Defaults "
            "to the preset's provider, else the account profile's default when "
            "the schedule fires, else 'plugin'.",
        ),
    ] = None,
    usage_provider: _UsageProviderOption = None,
    usage_provider_account: _UsageProviderAccountOption = None,
    args: Annotated[list[str] | None, typer.Argument()] = None,
) -> None:
    """Schedule a session launch on the running server."""
    use_default = preset is None and not no_preset
    launch_env_map = _parse_launch_env(launch_env) if launch_env is not None else None
    usage_source, usage_provider_id, usage_account_key = _resolve_usage_selection(
        usage_limit_source, usage_provider, usage_provider_account
    )

    def _run(c: WaypointClient) -> dict[str, Any]:
        # Preserve the launch warnings on the values the preset would resolve to.
        spec = _preset_spec_for_warnings(c, preset, use_default)
        eff_backend = backend or spec.get("backend")
        eff_model = model or spec.get("model")
        eff_permission = permission_mode or spec.get("permission_mode")
        if eff_backend:
            if eff_permission is not None:
                _validate_launch_permission_mode(c, eff_backend, eff_permission)
            if eff_model is not None:
                _warn_unknown_model(c, eff_backend, eff_model, launch_target_id)
        return {
            "schedule": c.create_schedule(
                backend=backend,
                cwd=cwd,
                launch_target_id=launch_target_id,
                launch_mode=launch_mode,
                transport=transport,
                title=title,
                model=model,
                effort=effort,
                permission_mode=permission_mode,
                initial_prompt=prompt,
                args=list(args or []),
                delay_seconds=delay_seconds,
                scheduled_at=scheduled_at,
                cron=cron,
                timezone=timezone,
                start_at=start_at,
                launch_env=launch_env_map,
                account_profile_id=account_profile,
                usage_limit_source=usage_source,
                usage_provider_id=usage_provider_id,
                usage_provider_account_key=usage_account_key,
                preset_id=preset,
                use_default_preset=use_default,
            )
        }

    _emit(_settings_from_ctx(ctx), _run)


@schedule_app.command("delete")
def schedule_delete(
    ctx: typer.Context, schedule_id: Annotated[str, typer.Argument()]
) -> None:
    """Cancel and remove a scheduled session."""
    _emit(
        _settings_from_ctx(ctx),
        lambda c: {"schedule": c.delete_schedule(schedule_id)},
    )


@schedule_app.command("clear-history")
def schedule_clear_history(ctx: typer.Context) -> None:
    """Remove completed/cancelled schedule records."""
    _emit(_settings_from_ctx(ctx), lambda c: c.clear_schedule_history())


def _preset_spec_payload(
    *,
    backend: str | None,
    launch_mode: str | None,
    transport: str | None,
    model: str | None,
    effort: str | None,
    permission_mode: str | None,
    account_profile_id: str | None,
    args: list[str] | None,
    config_override: list[str] | None,
    launch_env: list[str] | None,
    tag: list[str] | None,
    usage_limit_source: str | None,
    usage_provider: str | None,
    usage_provider_account: str | None,
) -> dict[str, Any]:
    """Build a preset spec body from launch options, including only the fields the
    caller supplied so update PATCH-merges instead of clobbering omitted fields.

    Presets deliberately omit cwd/title/launch_target_id (per-launch specifics),
    so those are not accepted here — they stay on ``sessions start`` /
    ``schedule create``."""
    spec: dict[str, Any] = {}
    for key, value in (
        ("backend", backend),
        ("launch_mode", launch_mode),
        ("transport", transport),
        ("model", model),
        ("effort", effort),
        ("permission_mode", permission_mode),
        ("account_profile_id", account_profile_id),
    ):
        if value is not None:
            spec[key] = value
    if args is not None:
        spec["args"] = list(args)
    if config_override is not None:
        spec["config_overrides"] = list(config_override)
    if launch_env is not None:
        spec["launch_env"] = _parse_launch_env(launch_env)
    if tag is not None:
        spec["tags"] = _parse_tags(tag)
    usage_source, usage_provider_id, usage_account_key = _resolve_usage_selection(
        usage_limit_source, usage_provider, usage_provider_account
    )
    if usage_source is not None:
        # The selection is a coupled triple: send all three so an update to
        # ``plugin`` clears provider fields the PATCH merge would otherwise keep.
        spec["usage_limit_source"] = usage_source
        spec["usage_provider_id"] = usage_provider_id
        spec["usage_provider_account_key"] = usage_account_key
    return spec


_PresetBackendOption = Annotated[
    str | None, typer.Option(help="Backend id for the preset.")
]
_PresetLaunchEnvOption = Annotated[
    list[str] | None,
    typer.Option(
        "--launch-env",
        help="Environment variable as KEY=VALUE. Repeatable; values may contain '='.",
    ),
]
_PresetConfigOverrideOption = Annotated[
    list[str] | None,
    typer.Option("--config-override", help="Backend config override. Repeatable."),
]
_PresetTagOption = Annotated[
    list[str] | None,
    typer.Option("--tag", help="Tag as key=value (or a bare key). Repeatable."),
]
_PresetAccountProfileOption = Annotated[
    str | None,
    typer.Option(
        "--account-profile",
        help="Account/config profile to launch under (see `accounts list`).",
    ),
]
_PresetUsageLimitSourceOption = Annotated[
    str | None,
    typer.Option(
        "--usage-limit-source",
        help="Rate-limit readout source: 'plugin' or 'usage_provider'. "
        "'usage_provider' requires --usage-provider and --usage-provider-account. "
        "'plugin' clears a saved provider and pins nothing, so a launch takes "
        "its usual default.",
    ),
]


@presets_app.command("list")
def presets_list(ctx: typer.Context) -> None:
    """List session presets (env values redacted)."""
    _emit(_settings_from_ctx(ctx), lambda c: c.list_session_presets())


@presets_app.command("show")
def presets_show(
    ctx: typer.Context,
    ref: Annotated[str, typer.Argument(help="Preset id or name.")],
    show_secrets: Annotated[
        bool,
        typer.Option("--show-secrets", help="Include launch_env values in output."),
    ] = False,
) -> None:
    """Show a single preset. Env values are redacted unless --show-secrets."""
    _emit(
        _settings_from_ctx(ctx),
        lambda c: {
            "preset": c.get_session_preset(ref, include_secret_values=show_secrets)
        },
    )


@presets_app.command("create")
def presets_create(
    ctx: typer.Context,
    name: Annotated[str, typer.Option(help="Unique preset name.")],
    description: Annotated[str | None, typer.Option()] = None,
    default: Annotated[
        bool, typer.Option("--default", help="Mark this preset as the default.")
    ] = False,
    backend: _PresetBackendOption = None,
    launch_mode: Annotated[str | None, typer.Option()] = None,
    transport: Annotated[str | None, typer.Option()] = None,
    model: Annotated[str | None, typer.Option()] = None,
    effort: Annotated[str | None, typer.Option()] = None,
    permission_mode: Annotated[str | None, typer.Option()] = None,
    account_profile: _PresetAccountProfileOption = None,
    usage_limit_source: _PresetUsageLimitSourceOption = None,
    usage_provider: _UsageProviderOption = None,
    usage_provider_account: _UsageProviderAccountOption = None,
    launch_env: _PresetLaunchEnvOption = None,
    config_override: _PresetConfigOverrideOption = None,
    tag: _PresetTagOption = None,
    args: Annotated[list[str] | None, typer.Argument()] = None,
) -> None:
    """Create a session preset from launch options (cwd/title are per-launch)."""
    spec = _preset_spec_payload(
        backend=backend,
        launch_mode=launch_mode,
        transport=transport,
        model=model,
        effort=effort,
        permission_mode=permission_mode,
        account_profile_id=account_profile,
        args=args,
        config_override=config_override,
        launch_env=launch_env,
        tag=tag,
        usage_limit_source=usage_limit_source,
        usage_provider=usage_provider,
        usage_provider_account=usage_provider_account,
    )
    body: dict[str, Any] = {"name": name, "spec": spec, "is_default": default}
    if description is not None:
        body["description"] = description
    _emit(
        _settings_from_ctx(ctx),
        lambda c: {"preset": c.create_session_preset(body)},
    )


@presets_app.command("update")
def presets_update(
    ctx: typer.Context,
    ref: Annotated[str, typer.Argument(help="Preset id or name.")],
    name: Annotated[str | None, typer.Option()] = None,
    description: Annotated[str | None, typer.Option()] = None,
    backend: _PresetBackendOption = None,
    launch_mode: Annotated[str | None, typer.Option()] = None,
    transport: Annotated[str | None, typer.Option()] = None,
    model: Annotated[str | None, typer.Option()] = None,
    effort: Annotated[str | None, typer.Option()] = None,
    permission_mode: Annotated[str | None, typer.Option()] = None,
    account_profile: _PresetAccountProfileOption = None,
    usage_limit_source: _PresetUsageLimitSourceOption = None,
    usage_provider: _UsageProviderOption = None,
    usage_provider_account: _UsageProviderAccountOption = None,
    launch_env: _PresetLaunchEnvOption = None,
    config_override: _PresetConfigOverrideOption = None,
    tag: _PresetTagOption = None,
    args: Annotated[list[str] | None, typer.Argument()] = None,
) -> None:
    """Update a preset. Only the fields you pass change; the rest are preserved."""
    spec = _preset_spec_payload(
        backend=backend,
        launch_mode=launch_mode,
        transport=transport,
        model=model,
        effort=effort,
        permission_mode=permission_mode,
        account_profile_id=account_profile,
        args=args,
        config_override=config_override,
        launch_env=launch_env,
        tag=tag,
        usage_limit_source=usage_limit_source,
        usage_provider=usage_provider,
        usage_provider_account=usage_provider_account,
    )
    body: dict[str, Any] = {}
    if name is not None:
        body["name"] = name
    if description is not None:
        body["description"] = description
    if spec:
        body["spec"] = spec
    _emit(
        _settings_from_ctx(ctx),
        lambda c: {"preset": c.update_session_preset(ref, body)},
    )


@presets_app.command("delete")
def presets_delete(
    ctx: typer.Context,
    ref: Annotated[str, typer.Argument(help="Preset id or name.")],
) -> None:
    """Delete a preset. Sessions/schedules created from it are unaffected."""
    _emit(_settings_from_ctx(ctx), lambda c: c.delete_session_preset(ref))


@presets_app.command("default")
def presets_default(
    ctx: typer.Context,
    ref: Annotated[
        str | None,
        typer.Argument(help="Preset id or name. Omit to show the current default."),
    ] = None,
) -> None:
    """Set the default preset, or show the current default when no id is given."""
    if ref is None:
        _emit(
            _settings_from_ctx(ctx),
            lambda c: {
                "default_preset_id": c.list_session_presets().get("default_preset_id")
            },
        )
    else:
        _emit(
            _settings_from_ctx(ctx),
            lambda c: {"preset": c.set_default_session_preset(ref)},
        )


@presets_app.command("clear-default")
def presets_clear_default(ctx: typer.Context) -> None:
    """Clear the default preset (leaves all presets in place)."""
    _emit(_settings_from_ctx(ctx), lambda c: c.clear_default_session_preset())


def _mapping(value: Any) -> dict[str, Any]:
    """A manifest section as a mapping, or an empty one when absent/malformed."""
    return value if isinstance(value, dict) else {}


def _load_manifest(path: Path) -> dict[str, Any]:
    """Read and parse a manifest, requiring a top-level mapping."""
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except OSError as exc:
        raise typer.BadParameter(f"could not read manifest {path}: {exc}") from exc
    except yaml.YAMLError as exc:
        raise typer.BadParameter(f"manifest {path} is not valid YAML: {exc}") from exc
    if not isinstance(raw, dict):
        raise typer.BadParameter("manifest must be a top-level mapping")
    return raw


def _manager_config_from_manifest(raw: dict[str, Any]) -> dict[str, Any]:
    """Extract the machine-relevant ManagerConfig fields from a manifest.

    The role/preset/template/channel fields are skill-consumed and ignored here;
    only the fields the server-side scheduler enforces are forwarded.
    """

    def _section(name: str) -> dict[str, Any]:
        value = raw.get(name)
        return value if isinstance(value, dict) else {}

    retry = _section("retry")
    priority = _section("priority")
    timeouts = _section("timeouts")
    config: dict[str, Any] = {}
    sources: list[tuple[str, dict[str, Any], str]] = [
        ("max_delegate_attempts", retry, "max_delegate_attempts"),
        ("max_lead_restarts", retry, "max_lead_restarts"),
        ("backoff_seconds", retry, "backoff_seconds"),
        ("human_latency_hours", timeouts, "human_latency_hours"),
    ]
    for dest, source, name in sources:
        if source.get(name) is not None:
            config[dest] = source[name]
    if raw.get("trunk") is not None:
        config["trunk"] = raw["trunk"]
    levels = priority.get("levels")
    if isinstance(levels, list) and levels:
        config["priority_levels"] = list(levels)
    return config


def _role_launch_args(spec: Any) -> str:
    """The `sessions start` launch flags for a manifest role — its `preset:` name,
    else its inline `launch:` block (backend/model/permission_mode/transport)."""
    if not isinstance(spec, dict):
        return ""
    if spec.get("preset") is not None:
        return f"--preset {spec['preset']}"
    launch = spec.get("launch")
    if not isinstance(launch, dict):
        return ""
    parts: list[str] = []
    for key, flag in (
        ("backend", "--backend"),
        ("model", "--model"),
        ("permission_mode", "--permission-mode"),
        ("transport", "--transport"),
    ):
        value = launch.get(key)
        if value is None:
            continue
        text = str(value)
        # Quote a value carrying shell metacharacters (e.g. a model like `opus[1m]`)
        # so the baked command line survives globbing when the manager runs it.
        if any(ch in text for ch in "[]*? "):
            text = f'"{text}"'
        parts.append(f"{flag} {text}")
    return " ".join(parts)


def _manager_static_bindings(
    raw: dict[str, Any], repo_dir: str, session_id: str, templates_dir: str
) -> dict[str, str]:
    """The static placeholder values `manager init` bakes into every template.

    These resolve once at init and never change per ticket, so the compiled
    templates carry literal channels, launch commands, and policy — the manager
    reads no manifest at runtime.
    """
    board = _mapping(raw.get("board"))
    scale = _mapping(raw.get("scale"))
    escalation = _mapping(raw.get("escalation"))
    integration = _mapping(raw.get("integration"))
    roles = _mapping(raw.get("roles"))

    mode = str(integration.get("mode", "pr"))
    if mode not in ("pr", "local"):
        raise typer.BadParameter(
            f"integration.mode must be 'pr' or 'local', got {mode!r}"
        )

    def _join(value: Any) -> str:
        if isinstance(value, list):
            return ", ".join(str(item) for item in value)
        return str(value or "")

    return {
        "project": str(raw.get("project") or ""),
        "trunk": str(raw.get("trunk") or ""),
        "spec_dir": str(raw.get("spec_dir") or ".waypoint/specs"),
        "branch_pattern": str(raw.get("branch_pattern") or "{type}/{slug}"),
        "repo_dir": repo_dir,
        "manager_session_id": session_id,
        "tickets_channel": str(board.get("tickets_channel") or ""),
        "org_channel": str(board.get("org_channel") or ""),
        "ticket_channel_prefix": str(board.get("ticket_channel_prefix") or ""),
        "substantial_when": _join(scale.get("substantial_when")).strip(),
        "self_decide": _join(escalation.get("self_decide")),
        "always_escalate": _join(escalation.get("always_escalate")),
        "require_ci_green": (
            "true" if integration.get("require_ci_green", True) else "false"
        ),
        "tech_lead_launch": _role_launch_args(roles.get("tech_lead")),
        "prd_writer_launch": _role_launch_args(roles.get("prd_writer")),
        "rfc_writer_launch": _role_launch_args(roles.get("rfc_writer")),
        "templates_dir": templates_dir,
        "integration_mode": mode,
    }


def _compiled_templates_root(raw: dict[str, Any], repo_dir: str) -> str:
    """The absolute directory `manager init` writes the compiled templates to —
    the manifest's `templates_dir` (default `.waypoint/manager/templates`), resolved
    under the repo when relative."""
    configured = raw.get("templates_dir")
    root = Path(str(configured) if configured else ".waypoint/manager/templates")
    if not root.is_absolute():
        root = Path(repo_dir) / root
    return str(root.resolve())


def _compile_manager_templates(
    raw: dict[str, Any],
    static: dict[str, str],
    templates_dir: Path,
) -> None:
    """Bake the static bindings into every role's raw templates and write the
    compiled copies under `<templates_dir>/<role>/<step>.md`, leaving the per-ticket
    placeholders for the manager (its own steps) or `manager render` (children). A
    role's relative `templates:` path resolves under the repo root, like
    `templates_dir` and `spec_dir`."""
    base = Path(static["repo_dir"])
    roles = _mapping(raw.get("roles"))
    for role, spec in roles.items():
        if not isinstance(spec, dict) or spec.get("templates") is None:
            continue
        src_dir = (base / str(spec["templates"])).resolve()
        if not src_dir.is_dir():
            raise typer.BadParameter(
                f"role {role!r} templates dir not found: {src_dir}"
            )
        dst_dir = templates_dir / str(role)
        dst_dir.mkdir(parents=True, exist_ok=True)
        for src in sorted(src_dir.glob("*.md")):
            resolved = _resolve_conditionals(src.read_text(encoding="utf-8"), static)
            compiled, _ = _substitute_placeholders(resolved, static)
            (dst_dir / src.name).write_text(compiled, encoding="utf-8")


def _ticket_render_bindings(ticket: dict[str, Any]) -> dict[str, str]:
    """Ticket-record placeholder values (a null field renders as empty, not left
    unresolved — e.g. a trivial ticket legitimately has no `spec_ref`)."""
    return {
        "ticket_id": str(ticket.get("id", "")),
        "ticket_title": str(ticket.get("title", "")),
        "priority": str(ticket.get("priority", "")),
        "scale": str(ticket.get("scale") or ""),
        "footprint": ", ".join(ticket.get("footprint") or []),
        "spec_ref": str(ticket.get("spec_ref") or ""),
        "branch": str(ticket.get("branch") or ""),
        "pr_url": str(ticket.get("pr_url") or ""),
    }


def _git_toplevel() -> str:
    result = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=False,
    )
    top = result.stdout.strip()
    return top or str(Path.cwd())


def _resolve_manager_id(c: WaypointClient, manager_id: str | None) -> str:
    """Resolve the target manager: an explicit ``--manager`` id, else the one
    manager bound to the current repo (one manager per repo)."""
    if manager_id:
        return manager_id
    repo = _git_toplevel()
    managers = c.manager_list().get("managers") or []
    matches = [m for m in managers if m.get("repo_dir") == repo]
    if len(matches) == 1:
        return str(matches[0]["id"])
    if not matches:
        raise typer.BadParameter(
            f"no manager initialized for repo {repo!r}; run "
            "`waypoint manager init --manifest <path>` or pass --manager <id>"
        )
    raise typer.BadParameter(
        f"multiple managers for repo {repo!r}; pass --manager <id>"
    )


_PLACEHOLDER_RE = re.compile(r"\{\{(\w+)\}\}")
_IF_RE = re.compile(r"^\s*\{\{#if (\w+) == (\w+)\}\}\s*$")
_ENDIF_RE = re.compile(r"^\s*\{\{/if\}\}\s*$")


def _resolve_conditionals(text: str, bindings: dict[str, str]) -> str:
    """Strip `{{#if <key> == <value>}}`…`{{/if}}` blocks that the baked bindings
    do not select, keeping the body of the matching blocks verbatim.

    Markers occupy their own lines; a marker line is dropped and a body line is
    kept or dropped whole, so a kept fenced code block survives byte-for-byte.
    `manager init` resolves these once, before `_substitute_placeholders`, so a
    compiled template carries only its mode's instructions and `manager render`
    sees no conditionals.
    """
    out: list[str] = []
    keep_stack: list[bool] = []
    for line in text.splitlines(keepends=True):
        opener = _IF_RE.match(line)
        if opener is not None:
            key, value = opener.group(1), opener.group(2)
            if key not in bindings:
                raise typer.BadParameter(
                    f"unknown conditional key {{{{#if {key} == ...}}}} "
                    "in a manager template"
                )
            keep_stack.append(bindings[key] == value)
            continue
        if _ENDIF_RE.match(line) is not None:
            if not keep_stack:
                raise typer.BadParameter("unmatched {{/if}} in a manager template")
            keep_stack.pop()
            continue
        if all(keep_stack):
            out.append(line)
    if keep_stack:
        raise typer.BadParameter("unclosed {{#if}} in a manager template")
    result = "".join(out)
    if "{{#if" in result or "{{/if" in result:
        raise typer.BadParameter(
            "manager-template conditional marker must occupy its own line"
        )
    return result


def _substitute_placeholders(
    text: str, bindings: dict[str, str]
) -> tuple[str, set[str]]:
    unresolved: set[str] = set()

    def _repl(match: re.Match[str]) -> str:
        name = match.group(1)
        if name in bindings:
            return bindings[name]
        unresolved.add(name)
        return match.group(0)

    return _PLACEHOLDER_RE.sub(_repl, text), unresolved


def _render_manager_tree(tree: dict[str, Any]) -> None:
    if tree.get("free"):
        typer.echo("tree: free")
    else:
        typer.echo(f"tree: held by {tree.get('held_by')}")


@manager_app.command("init")
def manager_init(
    ctx: typer.Context,
    manifest: Annotated[
        Path,
        typer.Option(
            "--manifest",
            exists=True,
            dir_okay=False,
            help="Path to the project's waypoint-manager.yaml.",
        ),
    ],
    owner: Annotated[
        str | None,
        _caller_option(
            "--owner",
            help="The manager's own session id (defaults to this session). "
            "Deleting the owner cascades a manager deinit.",
        ),
    ] = None,
) -> None:
    """Persist the machine-relevant config and compile the prompt templates.

    Bakes the manifest's static placeholders (channels, launch commands, policy)
    into every role's templates, writing the compiled copies to `templates_dir`
    (default `.waypoint/manager/templates`) — the manager's runtime source of truth.
    """
    raw = _load_manifest(manifest)
    config = _manager_config_from_manifest(raw)
    session_id = owner or ""  # owner already defaults to this session
    repo_dir = _git_toplevel()
    templates_dir = _compiled_templates_root(raw, repo_dir)
    static = _manager_static_bindings(raw, repo_dir, session_id, templates_dir)
    _compile_manager_templates(raw, static, Path(templates_dir))
    config["repo_dir"] = repo_dir
    if static.get("project"):
        config["project"] = static["project"]
    config["render_context"] = {
        "templates_dir": templates_dir,
        "tickets_channel": static["tickets_channel"],
        "ticket_channel_prefix": static["ticket_channel_prefix"],
    }
    if owner:
        config["owner_session_id"] = owner
    _emit(_settings_from_ctx(ctx), lambda c: {"config": c.manager_init(config)})


@manager_app.command("ls")
def manager_ls(
    ctx: typer.Context,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emit structured JSON instead of a summary."),
    ] = False,
) -> None:
    """List every manager initialized in this instance (one per repository)."""
    result = _run_client(_settings_from_ctx(ctx), lambda c: c.manager_list())
    if json_output:
        typer.echo(json.dumps(result, indent=2))
        return
    managers = result.get("managers") or []
    if not managers:
        typer.echo("(no managers)")
        return
    for m in managers:
        typer.echo(
            f"  {m.get('id')}  {m.get('project') or '-'}  "
            f"{m.get('repo_dir') or '-'}  tickets={m.get('ticket_count')} "
            f"attention={m.get('attention_count')}"
        )


@manager_app.command("deinit")
def manager_deinit(
    ctx: typer.Context,
    manager_id: ManagerIdOption = None,
    yes: Annotated[
        bool, typer.Option("--yes", help="Skip the confirmation prompt.")
    ] = False,
) -> None:
    """Clear one manager's state: its tickets and persisted config.

    Removes state records only — spawned sessions, branches, and board channels
    are reaped separately (`sessions delete`, `board delete`).
    """
    if not yes:
        typer.confirm(
            "Clear this manager's tickets and config?",
            abort=True,
        )
    _emit(
        _settings_from_ctx(ctx),
        lambda c: c.manager_deinit(_resolve_manager_id(c, manager_id)),
    )


@manager_app.command("render")
def manager_render(
    ctx: typer.Context,
    role: Annotated[
        str,
        typer.Option(
            "--role",
            help="Child role whose template to render (tech_lead, prd_writer, "
            "rfc_writer).",
        ),
    ],
    step: Annotated[
        str,
        typer.Option(
            "--step", help="Compiled template step: <step>.md under the role."
        ),
    ],
    ticket_id: Annotated[
        str | None,
        typer.Option(
            "--ticket",
            help="Ticket id; resolves ticket-scoped placeholders from the server "
            "and the ticket's board cell.",
        ),
    ] = None,
    overrides: Annotated[
        list[str] | None,
        typer.Option(
            "--set",
            help="Override or add a binding as key=value (repeatable; highest "
            "precedence). For a runtime value the ticket does not carry.",
        ),
    ] = None,
    allow_unresolved: Annotated[
        bool,
        typer.Option(
            "--allow-unresolved",
            help="Leave unknown {{placeholders}} in place instead of failing.",
        ),
    ] = False,
    manager_id: ManagerIdOption = None,
) -> None:
    """Render a child prompt from its compiled template and print the body.

    The manager renders every prompt it hands a child and sends the substituted
    prose. `--role`/`--step` locate the compiled template under the `templates_dir`
    persisted at `manager init` (its static placeholders already baked); this fills
    the per-ticket placeholders from the --ticket record and its board cell, with
    --set at the highest precedence. Fails on an unknown placeholder unless
    --allow-unresolved.
    """

    def _fetch(
        c: WaypointClient,
    ) -> tuple[dict[str, Any], dict[str, Any] | None, list[dict[str, Any]]]:
        mid = _resolve_manager_id(c, manager_id)
        rc = (c.manager_state(mid).get("config") or {}).get("render_context") or {}
        ticket = c.manager_get_ticket(mid, ticket_id) if ticket_id is not None else None
        tickets_channel = rc.get("tickets_channel")
        cell = (
            c.read_board(tickets_channel, key=f"ticket:{ticket_id}")
            if ticket_id is not None and tickets_channel
            else []
        )
        return rc, ticket, cell

    rc, ticket, cell = _run_client(_settings_from_ctx(ctx), _fetch)
    templates_dir = rc.get("templates_dir")
    if not templates_dir:
        raise typer.BadParameter(
            "no render context; run `waypoint manager init --manifest <path>` first"
        )
    template = Path(templates_dir) / role / f"{step}.md"
    if not template.is_file():
        raise typer.BadParameter(
            f"no compiled template for role {role!r} step {step!r} at {template}"
        )
    text = template.read_text(encoding="utf-8")

    bindings: dict[str, str] = {}
    if ticket is not None:
        bindings.update(_ticket_render_bindings(ticket))
        prefix = str(rc.get("ticket_channel_prefix") or "")
        if ticket_id is not None:
            bindings["ticket_channel"] = f"{prefix}{ticket_id}"
        if cell:
            entry = cell[-1]
            bindings["ticket_body"] = entry.get("text") or ""
            meta = entry.get("metadata") or {}
            for field in ("input_type", "spec_route"):
                if meta.get(field) is not None:
                    bindings[field] = str(meta[field])
    for item in overrides or []:
        key, sep, value = item.partition("=")
        if not sep:
            raise typer.BadParameter(f"--set expects key=value, got {item!r}")
        bindings[key.strip()] = value
    rendered, unresolved = _substitute_placeholders(text, bindings)
    if unresolved and not allow_unresolved:
        raise typer.BadParameter(
            "unresolved placeholders: "
            + ", ".join(sorted(unresolved))
            + " (add a --set binding or --allow-unresolved)"
        )
    typer.echo(rendered, nl=False)


@manager_app.command("state")
def manager_state(
    ctx: typer.Context,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emit structured JSON instead of a summary."),
    ] = False,
    manager_id: ManagerIdOption = None,
) -> None:
    """Show the whole ticket set and the derived tree state."""
    state = _run_client(
        _settings_from_ctx(ctx),
        lambda c: c.manager_state(_resolve_manager_id(c, manager_id)),
    )
    if json_output:
        typer.echo(json.dumps(state, indent=2))
        return
    _render_manager_tree(state.get("tree") or {})
    tickets = state.get("tickets") or []
    if not tickets:
        typer.echo("(no tickets)")
        return
    for ticket in tickets:
        typer.echo(
            f"  {ticket.get('id')}  [{ticket.get('priority')}]  "
            f"{ticket.get('state')}  {ticket.get('title')}"
        )


@manager_app.command("next")
def manager_next(
    ctx: typer.Context,
    tried: Annotated[
        list[str] | None,
        typer.Option(
            "--tried",
            help="Ticket id to exclude from the recommendation (this drain's "
            "tried set). Repeatable.",
        ),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emit structured JSON instead of a summary."),
    ] = False,
    manager_id: ManagerIdOption = None,
) -> None:
    """Re-anchor: derived tree state, per-ticket legal transitions, one recommendation."""
    result = _run_client(
        _settings_from_ctx(ctx),
        lambda c: c.manager_next(_resolve_manager_id(c, manager_id), tried),
    )
    if json_output:
        typer.echo(json.dumps(result, indent=2))
        return
    _render_manager_tree(result.get("tree") or {})
    recommended = result.get("recommended")
    if recommended:
        typer.echo(
            f"recommended: {recommended.get('ticket_id')} "
            f"{recommended.get('from_state')} -> {recommended.get('to_state')} "
            f"({recommended.get('event')}: {recommended.get('reason')})"
        )
    else:
        typer.echo("recommended: (none — drained to fixpoint)")
    for ticket in result.get("tickets") or []:
        legal = ", ".join(ticket.get("legal_transitions") or [])
        typer.echo(
            f"  {ticket.get('ticket_id')} [{ticket.get('priority')}] "
            f"{ticket.get('state')} -> {{{legal}}}"
        )


@manager_app.command("reconcile")
def manager_reconcile(
    ctx: typer.Context,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emit structured JSON instead of a summary."),
    ] = False,
    manager_id: ManagerIdOption = None,
) -> None:
    """Report the drain's server-derived reconcile signals in one snapshot.

    Aggregates unregistered intake posts, dead leads (resume candidates), latency
    timeouts, stale gates (awaiting tickets whose gate item is absent),
    finalize-pending (terminal tickets still holding a branch to reap), and
    resolved gates (awaiting tickets whose answered gate has a deferred transition).
    Read-only: the manager acts on each.
    """
    report = _run_client(
        _settings_from_ctx(ctx),
        lambda c: c.manager_reconcile(_resolve_manager_id(c, manager_id)),
    )
    if json_output:
        typer.echo(json.dumps(report, indent=2))
        return
    intake = report.get("unregistered_intake") or []
    dead = report.get("dead_leads") or []
    latency = report.get("latency_timeouts") or []
    stale = report.get("stale_gates") or []
    finalize = report.get("finalize_pending") or []
    resolved = report.get("resolved_gates") or []
    typer.echo(
        f"intake: {len(intake)}  dead-leads: {len(dead)}  "
        f"latency-timeouts: {len(latency)}  stale-gates: {len(stale)}  "
        f"finalize-pending: {len(finalize)}  resolved-gates: {len(resolved)}"
    )
    for item in intake:
        typer.echo(f"  intake {item.get('id')}: {item.get('text')}")
    for lead in dead:
        typer.echo(
            f"  dead-lead {lead.get('ticket_id')} ({lead.get('state')}): "
            f"lead {lead.get('lead_session_id')} {lead.get('lead_status') or 'missing'}"
        )
    for item in latency:
        typer.echo(
            f"  latency {item.get('ticket_id')} ({item.get('state')}): "
            f"{item.get('hours_elapsed'):.1f}h waiting"
        )
    for gate in stale:
        typer.echo(f"  stale-gate {gate.get('ticket_id')} ({gate.get('state')})")
    for pending in finalize:
        typer.echo(
            f"  finalize-pending {pending.get('ticket_id')} ({pending.get('state')}): "
            f"branch {pending.get('branch')}"
        )
    for gate in resolved:
        typer.echo(f"  resolved-gate {gate.get('ticket_id')} ({gate.get('state')})")


@manager_ticket_app.command("add")
def manager_ticket_add(
    ctx: typer.Context,
    title: Annotated[str, typer.Argument(help="Human-readable ticket title.")],
    ticket_id: Annotated[
        str | None,
        typer.Option("--id", help="Explicit ticket id (else server-generated)."),
    ] = None,
    priority: Annotated[str, typer.Option(help="Priority level, e.g. p0..p3.")] = "p2",
    kind: Annotated[str | None, typer.Option()] = None,
    scale: Annotated[
        str | None, typer.Option(help="'trivial' or 'substantial'.")
    ] = None,
    footprint: Annotated[
        list[str] | None,
        typer.Option("--footprint", help="Coarse path glob. Repeatable."),
    ] = None,
    deps: Annotated[
        list[str] | None,
        typer.Option("--dep", help="Dependency ticket id. Repeatable."),
    ] = None,
    manager_id: ManagerIdOption = None,
) -> None:
    """Create an intake ticket."""
    body: dict[str, Any] = {"title": title, "priority": priority}
    if ticket_id is not None:
        body["id"] = ticket_id
    if kind is not None:
        body["kind"] = kind
    if scale is not None:
        body["scale"] = scale
    if footprint:
        body["footprint"] = footprint
    if deps:
        body["deps"] = deps
    _emit(
        _settings_from_ctx(ctx),
        lambda c: {
            "ticket": c.manager_create_ticket(_resolve_manager_id(c, manager_id), body)
        },
    )


@manager_ticket_app.command("delete")
def manager_ticket_delete(
    ctx: typer.Context,
    ticket_id: Annotated[str, typer.Argument(help="Ticket id.")],
    manager_id: ManagerIdOption = None,
) -> None:
    """Delete one ticket's state record (not its spawned sessions or branch)."""
    _emit(
        _settings_from_ctx(ctx),
        lambda c: c.manager_delete_ticket(
            _resolve_manager_id(c, manager_id), ticket_id
        ),
    )


@manager_ticket_app.command("show")
def manager_ticket_show(
    ctx: typer.Context,
    ticket_id: Annotated[str, typer.Argument(help="Ticket id.")],
    manager_id: ManagerIdOption = None,
) -> None:
    """Show a single ticket."""
    _emit(
        _settings_from_ctx(ctx),
        lambda c: {
            "ticket": c.manager_get_ticket(
                _resolve_manager_id(c, manager_id), ticket_id
            )
        },
    )


@manager_ticket_app.command("update")
def manager_ticket_update(
    ctx: typer.Context,
    ticket_id: Annotated[str, typer.Argument(help="Ticket id.")],
    priority: Annotated[str | None, typer.Option()] = None,
    kind: Annotated[str | None, typer.Option()] = None,
    scale: Annotated[str | None, typer.Option()] = None,
    footprint: Annotated[list[str] | None, typer.Option("--footprint")] = None,
    deps: Annotated[list[str] | None, typer.Option("--dep")] = None,
    spec_ref: Annotated[str | None, typer.Option()] = None,
    intended_lead_title: Annotated[str | None, typer.Option()] = None,
    lead_session_id: Annotated[str | None, typer.Option()] = None,
    branch: Annotated[str | None, typer.Option()] = None,
    pr_url: Annotated[str | None, typer.Option()] = None,
    inbox_item_id: Annotated[str | None, typer.Option("--inbox-item")] = None,
    reset_attempts: Annotated[
        bool,
        typer.Option(
            "--reset-attempts",
            help="Zero the delegate attempts budget (retry after a config fix).",
        ),
    ] = False,
    reset_lead_restarts: Annotated[
        bool,
        typer.Option(
            "--reset-lead-restarts",
            help="Zero the lead-restart budget (retry after fixing a dying lead).",
        ),
    ] = False,
    manager_id: ManagerIdOption = None,
) -> None:
    """Edit ticket metadata (no state change; use 'transition' for that)."""
    body: dict[str, Any] = {}
    for name, value in (
        ("priority", priority),
        ("kind", kind),
        ("scale", scale),
        ("spec_ref", spec_ref),
        ("intended_lead_title", intended_lead_title),
        ("lead_session_id", lead_session_id),
        ("branch", branch),
        ("pr_url", pr_url),
        ("inbox_item_id", inbox_item_id),
    ):
        if value is not None:
            body[name] = value
    if footprint is not None:
        body["footprint"] = footprint
    if deps is not None:
        body["deps"] = deps
    if reset_attempts:
        body["reset_attempts"] = True
    if reset_lead_restarts:
        body["reset_lead_restarts"] = True
    if not body:
        raise typer.BadParameter("provide at least one field to update")
    _emit(
        _settings_from_ctx(ctx),
        lambda c: {
            "ticket": c.manager_update_ticket(
                _resolve_manager_id(c, manager_id), ticket_id, body
            )
        },
    )


@manager_ticket_app.command("transition")
def manager_ticket_transition(
    ctx: typer.Context,
    ticket_id: Annotated[str, typer.Argument(help="Ticket id.")],
    to: Annotated[str, typer.Option("--to", help="Target state.")],
    reason: Annotated[str | None, typer.Option("--reason")] = None,
    scale: Annotated[str | None, typer.Option()] = None,
    spec_ref: Annotated[str | None, typer.Option()] = None,
    intended_lead_title: Annotated[str | None, typer.Option()] = None,
    lead_session_id: Annotated[str | None, typer.Option()] = None,
    branch: Annotated[str | None, typer.Option()] = None,
    pr_url: Annotated[str | None, typer.Option()] = None,
    is_partial: Annotated[
        bool | None, typer.Option("--is-partial/--not-partial")
    ] = None,
    manager_id: ManagerIdOption = None,
) -> None:
    """Transition a ticket to a target state (server validates legality)."""
    body: dict[str, Any] = {"to": to}
    for name, value in (
        ("reason", reason),
        ("scale", scale),
        ("spec_ref", spec_ref),
        ("intended_lead_title", intended_lead_title),
        ("lead_session_id", lead_session_id),
        ("branch", branch),
        ("pr_url", pr_url),
    ):
        if value is not None:
            body[name] = value
    if is_partial is not None:
        body["is_partial"] = is_partial
    _emit(
        _settings_from_ctx(ctx),
        lambda c: {
            "ticket": c.manager_transition_ticket(
                _resolve_manager_id(c, manager_id), ticket_id, body
            )
        },
    )


@accounts_app.command("list")
def accounts_list(
    ctx: typer.Context,
    backend: Annotated[
        str | None,
        typer.Option(
            callback=_validate_backend,
            autocompletion=_complete_backend,
            help="Only list profiles for this backend.",
        ),
    ] = None,
    launch_target_id: Annotated[
        str | None,
        typer.Option(
            help="Resolve target-merged profiles for a launch target (e.g. a "
            "remote host) rather than the local defaults."
        ),
    ] = None,
) -> None:
    """List configured account/config profiles, redacted: no paths or account keys.

    Only agent backends that host profiles (claude_code, codex) appear. With a
    launch target the profiles are target-merged; without one they are the local
    defaults from the backend catalogue.
    """

    def run(c: WaypointClient) -> Any:
        if launch_target_id is not None:
            profiles_by_backend: dict[str, list[dict[str, Any]]] = {}
            for target in c.get_me().get("launch_targets", []):
                if target.get("id") == launch_target_id:
                    profiles_by_backend = target.get("account_profiles_by_backend", {})
                    break
            else:
                raise WaypointError(f"unknown launch target: {launch_target_id}")
            accounts = [
                {"backend": backend_id, "profiles": profiles}
                for backend_id, profiles in profiles_by_backend.items()
                if backend is None or backend_id == backend
            ]
        else:
            accounts = [
                {
                    "backend": descriptor["id"],
                    "profiles": descriptor["account_profiles"],
                }
                for descriptor in c.list_backends()
                if descriptor.get("account_profiles")
                and (backend is None or descriptor["id"] == backend)
            ]
        return {"accounts": accounts}

    _emit(_settings_from_ctx(ctx), run)


@accounts_app.command("probe")
def accounts_probe(
    ctx: typer.Context,
    backend: Annotated[
        str,
        typer.Argument(callback=_validate_backend, autocompletion=_complete_backend),
    ],
    profile: Annotated[str, typer.Argument(help="Account profile id.")],
    launch_target_id: Annotated[
        str | None,
        typer.Option(help="Probe the profile as resolved for this launch target."),
    ] = None,
    show_key: Annotated[
        bool,
        typer.Option(
            "--show-key",
            help="Include the private-class account_key (hidden by default).",
        ),
    ] = False,
) -> None:
    """Probe the account a profile authenticates as (verified label; key hidden).

    The canonical way to read a profile's exact account_key for
    ``expected_account_key`` — pass ``--show-key`` to reveal it.
    """
    _emit(
        _settings_from_ctx(ctx),
        lambda c: c.probe_account(
            backend, profile, launch_target_id=launch_target_id, show_key=show_key
        ),
    )


def _profile_hosting_backends(c: WaypointClient, backend: str | None) -> list[str]:
    return [
        descriptor["id"]
        for descriptor in c.list_backends()
        if descriptor.get("account_profiles")
        and (backend is None or descriptor["id"] == backend)
    ]


@accounts_app.command("doctor")
def accounts_doctor(
    ctx: typer.Context,
    backend: Annotated[
        str | None,
        typer.Option(
            callback=_validate_backend,
            autocompletion=_complete_backend,
            help="Only diagnose this backend's profiles.",
        ),
    ] = None,
    launch_target_id: Annotated[
        str | None,
        typer.Option(help="Diagnose profiles as resolved for this launch target."),
    ] = None,
    json_output: Annotated[
        bool, typer.Option("--json", help="Emit the structured report as JSON.")
    ] = False,
    show_paths: Annotated[
        bool,
        typer.Option("--show-paths", help="Include config-dir paths in details."),
    ] = False,
    show_key: Annotated[
        bool,
        typer.Option(
            "--show-key",
            help="Include private-class account keys in the match check detail.",
        ),
    ] = False,
) -> None:
    """Diagnose account profiles per backend; exits non-zero on any failing check.

    Runs a checklist (config dir, readiness, transcript setup, expected-account
    match, support, default usage provider) for each profile. Human table by
    default; ``--json`` emits a machine-readable report.
    """

    def run(c: WaypointClient) -> list[dict[str, Any]]:
        reports: list[dict[str, Any]] = []
        for backend_id in _profile_hosting_backends(c, backend):
            reports.extend(
                c.account_doctor(
                    backend_id,
                    launch_target_id=launch_target_id,
                    show_paths=show_paths,
                    show_key=show_key,
                )
            )
        return reports

    reports = _run_client(_settings_from_ctx(ctx), run)
    if json_output:
        typer.echo(json.dumps(reports, indent=2))
    else:
        _render_doctor_reports(reports)
    if any(not report["ok"] for report in reports):
        raise typer.Exit(code=1)


def _render_doctor_reports(reports: list[dict[str, Any]]) -> None:
    if not reports:
        typer.echo("no account profiles configured")
        return
    for report in reports:
        mark = "OK" if report["ok"] else "FAIL"
        typer.echo(
            f"[{mark}] {report['backend']}/{report['profile']} ({report['label']})"
        )
        for check in report["checks"]:
            check_mark = "ok  " if check["ok"] else "FAIL"
            detail = f" — {check['detail']}" if check.get("detail") else ""
            typer.echo(f"    {check_mark} {check['name']}{detail}")


@accounts_app.command("setup-transcripts")
def accounts_setup_transcripts(
    ctx: typer.Context,
    backend: Annotated[
        str,
        typer.Argument(callback=_validate_backend, autocompletion=_complete_backend),
    ],
    profile: Annotated[str, typer.Argument(help="Account profile id.")],
    launch_target_id: Annotated[
        str | None,
        typer.Option(help="Reserved; remote setup-transcripts is not yet supported."),
    ] = None,
    shared_dir: Annotated[
        str | None,
        typer.Option(help="Override the profile's shared_transcript_dir."),
    ] = None,
    policy: Annotated[
        str | None,
        typer.Option(help="Override the transcript policy (only symlink_shared)."),
    ] = None,
) -> None:
    """Set up a profile's shared transcript symlink (migrating existing content).

    Idempotent on a correct symlink; migrates a populated native store into the
    shared dir (refusing same-named conflicts, keeping a backup) before replacing
    it with the symlink. Never runs implicitly during a switch.
    """
    _emit(
        _settings_from_ctx(ctx),
        lambda c: c.setup_account_transcripts(
            backend,
            profile,
            launch_target_id=launch_target_id,
            shared_dir=shared_dir,
            policy=policy,
        ),
    )


@schedule_message_app.command("list")
def schedule_message_list(
    ctx: typer.Context,
    session_id: Annotated[
        str | None,
        typer.Option(help="Filter by target session id."),
    ] = None,
) -> None:
    """List all scheduled messages and whether the scheduler is held."""
    _emit(
        _settings_from_ctx(ctx),
        lambda c: c.list_message_schedules(session_id=session_id),
    )


@schedule_message_app.command("create")
def schedule_message_create(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument(help="Target session id.")],
    text: Annotated[str, typer.Argument(help="Message text to send.")],
    delay_seconds: Annotated[
        int | None,
        typer.Option(help="Send this many seconds from now."),
    ] = None,
    scheduled_at: Annotated[
        str | None,
        typer.Option(help="ISO 8601 datetime at which to send the message."),
    ] = None,
    cron: Annotated[
        str | None,
        typer.Option(help=_CRON_HELP),
    ] = None,
    timezone: Annotated[
        str | None,
        typer.Option(help=_TIMEZONE_HELP),
    ] = None,
    start_at: Annotated[
        str | None,
        typer.Option(help=_START_AT_HELP),
    ] = None,
    when_idle: Annotated[
        bool,
        typer.Option(
            "--when-idle",
            help=(
                "Hold the message until the session is next idle (or now if it "
                "already is). Mutually exclusive with all timing/recurrence flags."
            ),
        ),
    ] = False,
    idle_batch: Annotated[
        str | None,
        typer.Option(
            "--idle-batch",
            help=(
                "With --when-idle, which idle batch to join: 'with-previous' "
                "joins the imminent next-idle batch, 'next-cycle' (default) waits "
                "for the following idle point."
            ),
        ),
    ] = None,
    no_submit: Annotated[
        bool,
        typer.Option("--no-submit", help="Do not auto-submit the message."),
    ] = False,
) -> None:
    """Schedule a message to be sent to a session, once, on a recurring cron, or
    at the next idle point."""
    if idle_batch is not None and not when_idle:
        raise typer.BadParameter("--idle-batch requires --when-idle")
    trigger: str | None = None
    idle_batch_mode: str | None = None
    if when_idle:
        for name, value in (
            ("--delay-seconds", delay_seconds),
            ("--scheduled-at", scheduled_at),
            ("--cron", cron),
            ("--timezone", timezone),
            ("--start-at", start_at),
        ):
            if value is not None:
                raise typer.BadParameter(f"--when-idle cannot be combined with {name}")
        trigger = "idle"
        choice = idle_batch or "next-cycle"
        if choice not in {"with-previous", "next-cycle"}:
            raise typer.BadParameter(
                "--idle-batch must be 'with-previous' or 'next-cycle'"
            )
        idle_batch_mode = choice.replace("-", "_")
    _emit(
        _settings_from_ctx(ctx),
        lambda c: {
            "message_schedule": c.create_message_schedule(
                session_id,
                text,
                submit=not no_submit,
                delay_seconds=delay_seconds,
                scheduled_at=scheduled_at,
                cron=cron,
                timezone=timezone,
                start_at=start_at,
                trigger=trigger,
                idle_batch_mode=idle_batch_mode,
            )
        },
    )


@schedule_message_app.command("delete")
def schedule_message_delete(
    ctx: typer.Context,
    schedule_id: Annotated[str, typer.Argument(help="Message schedule id to cancel.")],
) -> None:
    """Cancel and remove a scheduled message."""
    _emit(
        _settings_from_ctx(ctx),
        lambda c: {"message_schedule": c.delete_message_schedule(schedule_id)},
    )


@schedule_message_app.command("send-now")
def schedule_message_send_now(
    ctx: typer.Context,
    schedule_id: Annotated[str, typer.Argument(help="Pending message schedule id.")],
) -> None:
    """Deliver a pending scheduled message now.

    A recurring schedule delivers one occurrence and keeps its next run.
    """
    _emit(
        _settings_from_ctx(ctx),
        lambda c: c.send_message_schedule_now(schedule_id),
    )


@schedule_message_app.command("clear-history")
def schedule_message_clear_history(
    ctx: typer.Context,
    session_id: Annotated[
        str | None,
        typer.Option(help="Only clear history for this target session."),
    ] = None,
) -> None:
    """Remove completed/cancelled/failed message schedule records."""
    _emit(
        _settings_from_ctx(ctx),
        lambda c: c.clear_message_schedule_history(session_id=session_id),
    )


@maintenance_app.command("stats")
def maintenance_stats(ctx: typer.Context) -> None:
    """Print DB table sizes and FS footprint."""
    settings = _settings_from_ctx(ctx)
    storage = Storage(settings.database_path)
    try:
        stats = storage.db_stats()
        orphans = storage.scan_orphan_session_dirs(settings.sessions_dir)
        stats["orphan_session_dirs"] = len(orphans)
        stats["telemetry_backfill"] = {
            "done": storage.telemetry.get_meta("backfill_done") == "true",
            "through": storage.telemetry.get_meta("backfill_through"),
        }
        typer.echo(json.dumps(stats, indent=2))
    finally:
        storage.close()


@maintenance_app.command("prune-orphans")
def maintenance_prune_orphans(
    ctx: typer.Context,
    yes: Annotated[
        bool,
        typer.Option(
            "--yes",
            help="Confirm deletion. Without this flag the command is a dry run.",
        ),
    ] = False,
) -> None:
    """Delete orphaned session directories."""
    settings = _settings_from_ctx(ctx)
    storage = Storage(settings.database_path)
    try:
        orphans = storage.scan_orphan_session_dirs(settings.sessions_dir)
        if not orphans:
            typer.echo("No orphaned session directories found.")
            return

        if not yes:
            typer.echo(f"Found {len(orphans)} orphaned session directories (dry run):")
            for o in orphans:
                typer.echo(f"  - {o}")
            typer.echo("Run with --yes to remove them.")
            return

        for o in orphans:
            shutil.rmtree(o, ignore_errors=True)
            typer.echo(f"removed {o}")
    finally:
        storage.close()


@maintenance_app.command("trim-events")
def maintenance_trim_events(
    ctx: typer.Context,
    transport: Annotated[
        list[str] | None,
        typer.Option("--transport", help="Filter by transport. Repeatable."),
    ] = None,
    status: Annotated[
        list[str] | None,
        typer.Option("--status", help="Filter by session status. Repeatable."),
    ] = None,
    older_than: Annotated[
        int | None,
        typer.Option("--older-than", help="Filter by sessions older than X days."),
    ] = None,
    yes: Annotated[
        bool,
        typer.Option(
            "--yes",
            help="Confirm deletion. Without this flag the command is a dry run.",
        ),
    ] = False,
) -> None:
    """Delete content events for the given transport(s)."""
    if not transport:
        raise typer.BadParameter(
            "trim-events requires --transport (e.g. --transport tmux). "
            "Refusing to delete content events across all transports: structured "
            "sessions render their agent_output in the transcript, so an unscoped "
            "delete would destroy real history."
        )
    settings = _settings_from_ctx(ctx)
    cutoff = (
        datetime.now(UTC) - timedelta(days=older_than)
        if older_than is not None
        else None
    )

    storage = Storage(settings.database_path)
    try:
        count = storage.delete_events_for(
            transports=transport,
            statuses=status,
            older_than=cutoff,
            dry_run=not yes,
        )
        if not yes:
            typer.echo(
                f"Would delete {count} events (dry run). Run with --yes to confirm."
            )
        else:
            typer.echo(f"Deleted {count} events.")
    finally:
        storage.close()


_SessionsOption = Annotated[
    list[str] | None,
    typer.Option("--session", help="Only this session. Repeatable."),
]


def _require_sessions(storage: Storage, session_ids: Collection[str]) -> None:
    if unknown := [one for one in session_ids if not storage.get_session(one)]:
        raise typer.BadParameter(
            f"No session {', '.join(unknown)}.", param_hint="--session"
        )


def _merge_line(stats: MergeStats) -> str:
    line = (
        f"{stats.items:,} items, {stats.rows_before:,} events -> "
        f"{stats.rows_after:,}, {stats.bytes_before / 1e6:.1f} MB -> "
        f"{stats.bytes_after / 1e6:.1f} MB"
    )
    if stats.deferred:
        line += f", {stats.deferred:,} deferred"
    return line


@maintenance_app.command("merge-streamed-events")
def maintenance_merge_streamed_events(
    ctx: typer.Context,
    session: _SessionsOption = None,
    yes: Annotated[
        bool,
        typer.Option(
            "--yes",
            help="Confirm the merge. Without this flag the command is a dry run.",
        ),
    ] = False,
    server_stopped: Annotated[
        bool,
        typer.Option(
            "--server-stopped",
            help=(
                "Merge without the limits that keep a running server's writes "
                "waiting. Needs nothing answering at the configured address and "
                "no other connection open on the database."
            ),
        ),
    ] = False,
) -> None:
    """Store each finished streamed item as one event.

    Also records each session's latest task list. Meant to run beside a server
    that merges items, whose writes it keeps from waiting long: an item over 64
    MiB or 200,000 events is deferred, and `--yes --server-stopped` merges it once
    the server is stopped. The check for a server and its version sees only one at
    the configured address, not one elsewhere on the same database. The web apps
    must be on the server's version too. Run it again to finish a stopped run,
    then run `maintenance vacuum` with the server stopped to shrink the file.
    """
    settings = _settings_from_ctx(ctx)
    if yes:
        backend = _probe_backend(settings)
        if server_stopped and (backend.listening or _database_in_use(settings)):
            typer.echo(
                f"A server answers at {base_url(settings)} or another connection "
                "has the database open. Stop the server before using "
                "--server-stopped.",
                err=True,
            )
            raise typer.Exit(code=1)
        if backend.listening and not backend.merges_items:
            typer.echo(
                f"Cannot confirm that the server at {base_url(settings)} merges "
                "streamed items. Restart it on this version, or stop it, before "
                "merging its history.",
                err=True,
            )
            raise typer.Exit(code=1)
    # A server this command cannot see may be writing.
    budget = None if server_stopped else MERGE_LOCK_BUDGET

    session_ids = dict.fromkeys(session or ())
    storage = Storage(settings.database_path)
    try:
        _require_sessions(storage, session_ids)
        report = merge_stored_items(
            storage,
            get_registry(),
            apply=yes,
            session_ids=session_ids,
            on_session=lambda session_id, stats: typer.echo(
                f"{session_id}: {_merge_line(stats)}"
            ),
            budget=budget,
        )
    finally:
        storage.close()
    typer.echo(f"{report.sessions} sessions: {_merge_line(report.stats)}")
    searched = "searched" if yes else "to search"
    typer.echo(f"Sessions {searched} for a task list: {report.todo_pointers}")
    if report.stats.deferred:
        typer.echo(
            f"{report.stats.deferred:,} items {'were' if yes else 'would be'} "
            "deferred, being over the limits that keep a running server's writes "
            "waiting. Stop the server and run with --yes --server-stopped to merge "
            "them."
        )
    if not yes:
        flags = "--yes --server-stopped" if server_stopped else "--yes"
        typer.echo(f"Dry run. Run with {flags} to merge.")
        return
    typer.echo(
        "Merged. Stop the server and run `maintenance vacuum` to reclaim the file "
        "space."
    )


def _session_cleanup_line(cleanup: SessionCleanup, *, applied: bool) -> str:
    parts = []
    if notes := cleanup.notes:
        parts.append(
            f"{notes.removed:,} notes {'removed' if applied else 'to remove'}, "
            f"{notes.slimmed:,} {'rewritten' if applied else 'to rewrite'}, "
            f"{notes.freed / 1e6:.1f} MB"
        )
    if (pictures := cleanup.pictures).events:
        parts.append(
            f"{pictures.events:,} events "
            f"{'without' if applied else 'to lose'} their pictures, "
            f"{pictures.freed / 1e6:.1f} MB"
        )
    if pictures.left:
        parts.append(f"{pictures.left:,} events keep their pictures")
    if cleanup.changed:
        parts.append(f"{cleanup.changed:,} changed while read")
    return "; ".join(parts)


def _cleanup_summary(report: CleanupReport, *, applied: bool) -> Iterator[str]:
    """What a run of clean-history freed, or would free."""
    notes, pictures = report.total.notes, report.total.pictures
    done = "gives" if applied else "would give"
    if notes:
        name = " and ".join(sorted(report.note_names))
        yield (
            f"Superseded {name}: {notes.removed:,} "
            f"{'removed' if applied else 'to remove'} and {notes.slimmed:,} "
            f"{'rewritten' if applied else 'to rewrite'} in "
            f"{report.note_sessions:,} sessions; the database {done} back "
            f"{notes.freed / 1e6:.1f} MB."
        )
    if notes.kept_whole:
        yield (
            f"  {notes.kept_whole:,} of the notes that stay "
            f"{'still hold' if applied else 'would keep'} a copy of content "
            "their preview shows only part of."
        )
    if pictures.events:
        take = "take" if applied else "would take"
        yield (
            f"Pictures in old events: {pictures.events:,} events in "
            f"{report.picture_sessions:,} sessions; the database {done} back "
            f"{pictures.freed / 1e6:.1f} MB, and new picture files {take} "
            f"{pictures.file_bytes / 1e6:.1f} MB ({pictures.files:,} files; "
            f"{pictures.saved_before:,} pictures were saved already)."
        )
    left = [
        f"{count:,} {why}"
        for count, why in (
            (
                pictures.skipped[PictureSkip.TOO_LARGE],
                "with a picture too large to keep",
            ),
            (
                pictures.skipped[PictureSkip.UNREADABLE],
                "with a picture that is not base64",
            ),
            (
                pictures.skipped[PictureSkip.UNWRITABLE],
                "whose picture could not be written",
            ),
            (pictures.unkept_calls, "calls with a picture no result keeps"),
            (pictures.running, "of a turn that may still run"),
        )
        if count
    ]
    if left:
        yield f"Events that keep their pictures: {', '.join(left)}."
    if report.total.changed:
        yield f"{report.total.changed:,} rows changed while read; run it again."


def _sqlite_temp_dir() -> Path:
    """Where SQLite puts the temporary file of a vacuum, by its own order."""
    for candidate in (
        os.environ.get("SQLITE_TMPDIR"),
        os.environ.get("TMPDIR"),
        "/var/tmp",
        "/usr/tmp",
        "/tmp",
    ):
        if candidate and os.path.isdir(candidate):
            if os.access(candidate, os.W_OK | os.X_OK):
                return Path(candidate)
    return Path(".")


def _gigabytes(size: float) -> str:
    """``size`` bytes in GB, rounded up to a tenth, as free space needed."""
    return f"{math.ceil(size / 1e8) / 10:.1f}"


def _vacuum_advice(database: Path, kept_bytes: int) -> str:
    """The next step after a clean-up, with the free space it needs and where."""
    temp = _sqlite_temp_dir()
    # VACUUM writes the new database to a temporary file and then, through the
    # write-ahead log, back into place. A filesystem that reserves space ahead
    # of a growing file holds up to twice its size for each.
    need = 2 * kept_bytes
    # A linked database lives, and is rewritten, where the link points.
    folder = database.resolve().parent
    if temp.stat().st_dev == folder.stat().st_dev:
        where = (
            f"up to {_gigabytes(2 * need)} GB free on the disk that holds "
            f"{folder} and {temp}"
        )
    else:
        where = (
            f"up to {_gigabytes(need)} GB free beside the database in "
            f"{folder}, and as much in {temp} for a temporary file "
            "(SQLITE_TMPDIR chooses another folder)"
        )
    return (
        "The database file shrinks only by `waypoint maintenance vacuum`, run "
        f"with the server stopped. It needs {where}."
    )


@maintenance_app.command("clean-history")
def maintenance_clean_history(
    ctx: typer.Context,
    session: _SessionsOption = None,
    yes: Annotated[
        bool,
        typer.Option(
            "--yes",
            help="Confirm the clean-up. Without this flag the command is a dry run.",
        ),
    ] = False,
) -> None:
    """Free the space old history takes; conversations stay whole.

    Removes the turn diff notes that a later note of the same turn replaced, and
    moves the pictures tool results hold in the database into attachment files.
    It runs beside the server, which must be on this version, and running it again
    finishes a stopped run. The database file shrinks after `maintenance vacuum`,
    with the server stopped.
    """
    settings = _settings_from_ctx(ctx)
    if not settings.database_path.is_file():
        typer.echo(f"No database at {settings.database_path}.", err=True)
        raise typer.Exit(code=1)
    if yes:
        backend = _probe_backend(settings)
        if backend.listening and not backend.keeps_tool_pictures:
            typer.echo(
                f"Cannot confirm that the server at {base_url(settings)} serves "
                "pictures kept as files. Restart it on this version, or stop it, "
                "before cleaning its history.",
                err=True,
            )
            raise typer.Exit(code=1)

    session_ids = dict.fromkeys(session or ())
    storage = Storage(settings.database_path, read_only=not yes)
    try:
        _require_sessions(storage, session_ids)
        attachments = AttachmentStore(settings.attachments_dir)
        registry = get_registry()
        report = clean_history(
            storage,
            registry,
            ToolPictures(storage, registry, attachments, settings),
            attachments,
            apply=yes,
            session_ids=session_ids,
            on_session=lambda session_id, cleanup: typer.echo(
                f"{session_id}: {_session_cleanup_line(cleanup, applied=yes)}"
            ),
        )
        kept = storage.used_bytes()
    finally:
        storage.close()
    summary = list(_cleanup_summary(report, applied=yes))
    for line in summary or ["Nothing to clean."]:
        typer.echo(line)
    if not yes:
        if not report.changes:
            if summary:
                typer.echo("Dry run: nothing was changed.")
            return
        typer.echo("Dry run: nothing was changed. Run with --yes to clean.")
        # What the database would hold once cleaned.
        kept -= report.total.notes.freed + report.total.pictures.freed
    typer.echo(_vacuum_advice(settings.database_path, max(kept, 0)))


@maintenance_app.command("vacuum")
def maintenance_vacuum(ctx: typer.Context) -> None:
    """Run SQLite VACUUM."""
    settings = _settings_from_ctx(ctx)
    storage = Storage(settings.database_path)
    try:
        storage.vacuum()
        typer.echo("Database vacuumed.")
    finally:
        storage.close()


@maintenance_app.command("clear-structured-logs")
def maintenance_clear_structured_logs(
    ctx: typer.Context,
    yes: Annotated[
        bool,
        typer.Option(
            "--yes",
            help="Confirm deletion. Without this flag the command is a dry run.",
        ),
    ] = False,
) -> None:
    """Delete per-session events.jsonl audit logs (redundant with the DB)."""
    settings = _settings_from_ctx(ctx)
    storage = Storage(settings.database_path)
    try:
        # Skip RUNNING sessions: if structured logging is enabled the runtime
        # holds an open append handle, and unlinking it would silently orphan
        # the inode the runtime keeps writing to.
        running = {
            s.id for s in storage.list_sessions() if s.status == SessionStatus.RUNNING
        }
        logs = [
            p
            for p in storage.scan_structured_logs(settings.sessions_dir)
            if p.parent.name not in running
        ]
        if not logs:
            typer.echo("No structured logs to clear (RUNNING sessions skipped).")
            return
        total = sum(p.stat().st_size for p in logs if p.exists())
        if not yes:
            typer.echo(
                f"Found {len(logs)} events.jsonl files "
                f"({total / 1e6:.1f} MB) (dry run). Run with --yes to delete."
            )
            return
        removed = 0
        for log_path in logs:
            try:
                log_path.unlink()
                removed += 1
            except OSError as exc:
                typer.echo(f"skipped {log_path}: {exc}")
        typer.echo(f"Deleted {removed} events.jsonl files ({total / 1e6:.1f} MB).")
    finally:
        storage.close()


def _backend_reachable(settings: Settings) -> bool:
    """Best-effort probe of the configured host/port for a live backend.

    Keys on the configured host/port, so it cannot prove no server exists (a
    server on a different port/config is invisible here) — the write-lock probe
    is the correctness backstop for that case.
    """
    try:
        response = httpx.get(f"{base_url(settings)}/health", timeout=1.0)
    except httpx.HTTPError:
        return False
    return response.is_success


class _Backend(NamedTuple):
    """What the configured address answers."""

    # Whether a server accepts connections there.
    listening: bool
    # Whether it says it merges streamed items.
    merges_items: bool
    # Whether it says it serves the pictures ``clean-history`` moves to files.
    keeps_tool_pictures: bool


def _probe_backend(settings: Settings) -> _Backend:
    """Whether a server is at the configured address, and whether it honours the
    sequence floor. A refused connection is the only proof of no server, and an
    unclear answer counts as one that does not merge."""
    try:
        response = httpx.get(f"{base_url(settings)}/health", timeout=5.0)
        body = response.json()
    except httpx.ConnectError:
        return _Backend(False, False, False)
    except (httpx.HTTPError, ValueError):
        return _Backend(True, False, False)
    body = body if isinstance(body, dict) else {}
    return _Backend(
        True,
        body.get(MERGES_ITEMS_HEALTH_KEY) is True,
        body.get(KEEPS_TOOL_PICTURES_HEALTH_KEY) is True,
    )


def _database_in_use(settings: Settings) -> bool:
    """Whether another connection has the database open, whatever its port or
    config. Only the last connection to a database in write-ahead mode can hold
    it exclusively, and a running server keeps its connection open."""
    db_path = settings.database_path
    if not db_path.exists():
        return False
    conn = sqlite3.connect(str(db_path), timeout=0.5, isolation_level=None)
    try:
        conn.execute("PRAGMA locking_mode = EXCLUSIVE")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("COMMIT")
        return False
    except sqlite3.OperationalError:
        return True
    finally:
        conn.close()


def _database_write_locked(settings: Settings) -> bool:
    """Detect a concurrent writer holding the database, regardless of port.

    Probes on a throwaway connection (never the writable ``Storage`` this
    command later opens, which would self-lock). ``BEGIN IMMEDIATE`` acquires
    the WAL write lock; if another writer holds it the attempt raises. In WAL
    the lock is held only during an actual write, so an idle backend passes —
    best-effort per the RFC, backing the "stop the server first" instruction.
    """
    db_path = settings.database_path
    if not db_path.exists():
        return False
    conn = sqlite3.connect(str(db_path), timeout=0.5)
    try:
        conn.execute("PRAGMA busy_timeout = 500")
        conn.execute("BEGIN IMMEDIATE")
        conn.rollback()
        return False
    except sqlite3.OperationalError:
        return True
    finally:
        conn.close()


@maintenance_app.command("rebuild-telemetry")
def maintenance_rebuild_telemetry(
    ctx: typer.Context,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Re-run even if a backfill already completed for this database.",
        ),
    ] = False,
    yes: Annotated[
        bool,
        typer.Option("--yes", help="Skip the confirmation prompt (scripting/CI)."),
    ] = False,
) -> None:
    """Re-derive telemetry facts from existing sessions/events/ledger, rebuild rollups.

    Reuses the boot-time backfill code path. Run with the backend stopped.
    """
    settings = _settings_from_ctx(ctx)
    if _backend_reachable(settings) or _database_write_locked(settings):
        typer.echo(
            "A Waypoint backend appears to be using this database. Stop it first "
            "(waypointctl stop) before rebuilding telemetry.",
            err=True,
        )
        raise typer.Exit(code=1)

    storage = Storage(settings.database_path)
    try:
        already = storage.telemetry.get_meta("backfill_done") == "true"
        if already and not force:
            typer.echo(
                "A telemetry backfill already completed for this database. "
                "Re-running re-derives history, including any previously deleted "
                "or pre-enablement activity. Pass --force to proceed.",
                err=True,
            )
            raise typer.Exit(code=1)
        if already and not yes:
            typer.confirm(
                "Re-derive telemetry history now? This re-derives history, "
                "including any previously deleted or pre-enablement activity.",
                abort=True,
            )

        asyncio.run(TelemetryIngester(storage, get_registry()).backfill(force=force))

        stats = storage.db_stats()
        typer.echo(
            json.dumps(
                {
                    "telemetry_facts": stats.get("telemetry_facts", {}).get(
                        "row_count"
                    ),
                    "telemetry_daily_rollup": stats.get(
                        "telemetry_daily_rollup", {}
                    ).get("row_count"),
                    "backfill_through": storage.telemetry.get_meta("backfill_through"),
                    "note": (
                        "Activity is recovered as far back as the events table; "
                        "token totals only as far back as the token ledger."
                    ),
                },
                indent=2,
            )
        )
    finally:
        storage.close()


def run_reset(settings: Settings | None = None, *, confirmed: bool) -> None:
    settings = settings or load_settings()
    db_path = settings.database_path
    sessions_dir = settings.sessions_dir
    # SQLite write-ahead log siblings live next to the main file; nuke them too
    # so a re-init starts with a clean slate.
    db_siblings = [
        db_path.with_suffix(db_path.suffix + suffix) for suffix in ("-wal", "-shm")
    ]
    targets: list[Path] = [db_path, *db_siblings, sessions_dir]
    existing = [target for target in targets if target.exists()]

    if not existing:
        print(f"Nothing to reset under {settings.data_dir}.")
        return

    if not confirmed:
        print(f"Would remove (data_dir: {settings.data_dir}):")
        for target in existing:
            print(f"  - {target}")
        print()
        print("Stop the backend before running, then re-run with --yes to confirm.")
        print("Config is untouched in either case.")
        return

    for target in existing:
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
        print(f"removed {target}")
    settings.ensure_dirs()
    print(f"recreated {settings.data_dir}")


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
            # A group that runs without a subcommand (e.g. ``backends``) is a
            # usable command in its own right, so describe it alongside its
            # children rather than only recursing.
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
    # Strip the leading "waypoint " (or other root) from the reported command.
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
                bits = [opt["type"]]
                bits.append("required" if opt["required"] else "optional")
                if opt["default"] is not None:
                    bits.append(f"default={opt['default']}")
                detail = ", ".join(bits)
                line = f"    {flags} [{detail}]"
                if opt["help"]:
                    line += f" — {opt['help']}"
                lines.append(line)
        lines.append("")
    return "\n".join(lines).rstrip()


def run_doctor(settings: Settings | None = None) -> None:
    settings = settings or load_settings()
    # System binaries are checked unconditionally; per-plugin binaries
    # come from each registered plugin's ``capabilities.cli_binary``
    # (overridable per-plugin via ``plugin_configs.<id>.local_bin``)
    # so a new backend shows up here automatically without editing
    # this file.
    checks: dict[str, Any] = {
        "tmux": shutil.which("tmux"),
        "ssh": shutil.which("ssh"),
        "tailscale": shutil.which("tailscale"),
    }
    for plugin in get_registry().all():
        binary = (
            settings.plugin_config(plugin.id).local_bin
            or plugin.capabilities.cli_binary
        )
        if binary is None or binary in checks:
            continue
        checks[binary] = shutil.which(binary)
    checks["config_path"] = str(settings.config_path) if settings.config_path else None
    checks["account_profiles"] = _account_profile_doctor_summary(settings)
    print(json.dumps(checks, indent=2))


def _account_profile_doctor_summary(settings: Settings) -> list[dict[str, Any]]:
    """Server-free per-profile summary for the root ``doctor`` report.

    Runs the shared static checklist (config dir, readiness, transcript setup,
    support) locally — the live ``account_matches_expected`` check needs the
    running server, so ``waypoint accounts doctor`` is the way to verify accounts.
    """
    summary: list[dict[str, Any]] = []
    for backend in sorted(get_registry().backends()):
        if not backend_hosts_account_profiles(settings, backend):
            continue
        for profile_id, profile in resolve_account_profiles(settings, backend).items():
            checks = account_profile_static_checks(
                settings, backend, profile_id, profile, local=True
            )
            summary.append(
                {
                    "backend": backend,
                    "profile": profile_id,
                    "ok": all(c.ok for c in checks),
                    "checks": [c.model_dump(mode="json") for c in checks],
                }
            )
    return summary


def main() -> None:
    app()
