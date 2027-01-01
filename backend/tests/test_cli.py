import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import click
import httpx
import pytest
import typer
from typer.testing import CliRunner

from cli_output import error_text
from waypoint.cli import (
    _backend_choices,
    _database_write_locked,
    _json_safe,
    _settings_from_arg,
    app,
    exit_code_for_wait,
    parse_wait_until,
    reached_wait_status,
)
from waypoint.client import WaypointClient
from waypoint.log_redaction import RedactCredentials
from waypoint.schemas import (
    EventKind,
    EventRecord,
    SessionRecord,
    SessionSource,
    SessionStatus,
)
from waypoint.settings import Settings
from waypoint.storage import Storage
from waypoint.telemetry.ingest import TelemetryIngester

runner = CliRunner()


def _config(tmp_path: Path) -> Path:
    cfg = tmp_path / "waypoint.yaml"
    cfg.write_text(
        f"default_backend: codex\ndata_dir: {tmp_path / 'data'}\n", encoding="utf-8"
    )
    return cfg


def test_help_lists_command_groups() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for name in (
        "serve",
        "doctor",
        "backends",
        "models",
        "reset",
        "sessions",
        "board",
        "schedule",
    ):
        assert name in result.stdout


def test_serve_keeps_credentials_out_of_its_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    served: dict[str, Any] = {}
    monkeypatch.setattr(
        "waypoint.cli.uvicorn.run", lambda _app, **kwargs: served.update(kwargs)
    )

    result = runner.invoke(app, ["--config", str(_config(tmp_path)), "serve"])

    assert result.exit_code == 0, result.output
    config = served["log_config"]
    assert config["filters"]["credentials"]["()"] is RedactCredentials
    assert [h["filters"] for h in config["handlers"].values()] == [
        ["credentials"]
    ] * len(config["handlers"])


def test_in_process_session_group_is_gone() -> None:
    result = runner.invoke(app, ["session", "start"])
    assert result.exit_code == 2
    assert "No such command 'session'" in result.output


def test_board_help_lists_commands() -> None:
    result = runner.invoke(app, ["board", "--help"])
    assert result.exit_code == 0
    for name in (
        "post",
        "read",
        "channels",
        "clear",
        "delete",
        "delete-entry",
        "edit-entry",
        "set-meta",
    ):
        assert name in result.stdout


def test_backends_help_lists_threads() -> None:
    result = runner.invoke(app, ["backends", "--help"])
    assert result.exit_code == 0
    assert "threads" in result.stdout


def test_notifications_status_emits_health_and_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/notifications/status":
            return httpx.Response(
                200,
                json={
                    "enabled": True,
                    "channels": [
                        {"channel_id": "t", "available": True, "detail": None}
                    ],
                    "counts": {"sent": 3, "suppressed": 2},
                },
            )
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app, ["--config", str(_config(tmp_path)), "notifications", "status"]
    )
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["enabled"] is True
    assert payload["counts"]["suppressed"] == 2


def test_help_command_dumps_full_surface() -> None:
    # No server or token configured — recursive help is pure introspection.
    result = runner.invoke(app, ["help"])
    assert result.exit_code == 0
    for command in ("sessions start", "board set-meta", "usage"):
        assert command in result.stdout
    assert "--backend" in result.stdout


def test_help_json_is_structured() -> None:
    result = runner.invoke(app, ["help", "--json"])
    assert result.exit_code == 0
    commands = json.loads(result.stdout)
    by_path = {entry["command"]: entry for entry in commands}
    start = by_path["sessions start"]
    backend = next(o for o in start["options"] if "--backend" in o["flags"])
    # --backend is optional: a --preset (or the default preset) may supply it,
    # with required-field validation happening after preset resolution.
    assert backend["required"] is False
    assert backend["type"] == "str"
    assert any("--launch-env" in o["flags"] for o in start["options"])
    assert any("--preset" in o["flags"] for o in start["options"])
    schedule_create = by_path["schedule create"]
    assert any("--launch-env" in o["flags"] for o in schedule_create["options"])
    assert any("--cron" in o["flags"] for o in schedule_create["options"])
    assert any("--timezone" in o["flags"] for o in schedule_create["options"])
    schedule_message_create = by_path["schedule message create"]
    assert any("--cron" in o["flags"] for o in schedule_message_create["options"])
    assert any("--timezone" in o["flags"] for o in schedule_message_create["options"])


def _walk_leaf_paths(group: click.Group, prefix: str) -> list[str]:
    paths: list[str] = []
    for name, cmd in group.commands.items():
        if cmd.hidden:
            continue
        path = f"{prefix} {name}".strip()
        if isinstance(getattr(cmd, "commands", None), dict):
            if getattr(cmd, "invoke_without_command", False):
                paths.append(path)
            paths.extend(_walk_leaf_paths(cast(click.Group, cmd), path))
        else:
            paths.append(path)
    return paths


def test_help_covers_every_leaf_command() -> None:
    # Regression guard: every leaf in the tree must appear in the dump so the
    # surface can't silently drift away from the generated help.
    result = runner.invoke(app, ["help", "--json"])
    assert result.exit_code == 0
    dumped = {entry["command"] for entry in json.loads(result.stdout)}
    root = cast(click.Group, typer.main.get_command(app))
    expected = set(_walk_leaf_paths(root, ""))
    assert expected <= dumped


def test_help_surfaces_runnable_groups() -> None:
    # `backends` runs without a subcommand (lists backend capabilities), so it
    # must appear as its own command, not only its `threads` child.
    result = runner.invoke(app, ["help", "--json"])
    assert result.exit_code == 0
    by_path = {entry["command"]: entry for entry in json.loads(result.stdout)}
    assert "backends" in by_path
    assert by_path["backends"]["help"]


def test_json_safe_stringifies_non_primitive_defaults() -> None:
    # Primitives pass through untouched so the JSON dump stays faithful.
    for value in (None, True, 3, 1.5, "x"):
        assert _json_safe(value) == value
    # Non-serializable defaults (enums, paths, frozensets) coerce to str so a
    # future option can never break `help --json`.
    assert _json_safe(frozenset({"a"})) == str(frozenset({"a"}))
    assert _json_safe(Path("/tmp/x")) == "/tmp/x"


def test_board_post_rejects_malformed_meta(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "board",
            "post",
            "topic:x",
            "hello",
            "--meta",
            "novalue",
        ],
    )
    assert result.exit_code != 0
    assert "key=value" in result.output


def test_board_edit_entry_rejects_malformed_meta(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "board",
            "edit-entry",
            "topic:x",
            "7",
            "new text",
            "--meta",
            "novalue",
        ],
    )
    assert result.exit_code != 0
    assert "key=value" in result.output


def test_backend_choices_excludes_only_the_fallback_wrapper() -> None:
    """Launch ``--backend`` lists agents plus claude_tty; only the tmux
    managed-launch fallback wrapper is excluded (it is routed to via the
    registry, never selected directly)."""
    choices = set(_backend_choices())
    assert {"claude_code", "codex", "opencode", "claude_tty"}.issubset(choices)
    assert "tmux" not in choices


def test_sessions_start_rejects_fallback_wrapper_as_backend(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "start",
            "--backend",
            "tmux",
            "--cwd",
            "/tmp",
        ],
    )
    assert result.exit_code != 0
    assert "unknown backend" in result.output


def test_models_rejects_unknown_backend(tmp_path: Path) -> None:
    result = runner.invoke(app, ["--config", str(_config(tmp_path)), "models", "bogus"])
    assert result.exit_code != 0
    assert "unknown backend" in result.output


def test_schedule_message_idle_batch_requires_when_idle(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "schedule",
            "message",
            "create",
            "sess-1",
            "hi",
            "--idle-batch",
            "with-previous",
        ],
    )
    assert result.exit_code != 0
    assert "--idle-batch requires --when-idle" in error_text(result.output)


def test_schedule_message_when_idle_rejects_timing(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "schedule",
            "message",
            "create",
            "sess-1",
            "hi",
            "--when-idle",
            "--delay-seconds",
            "60",
        ],
    )
    assert result.exit_code != 0
    assert "--when-idle cannot be combined with --delay-seconds" in error_text(
        result.output
    )


def test_schedule_message_when_idle_rejects_bad_batch(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "schedule",
            "message",
            "create",
            "sess-1",
            "hi",
            "--when-idle",
            "--idle-batch",
            "whenever",
        ],
    )
    assert result.exit_code != 0
    assert "with-previous" in error_text(result.output)


def test_schedule_message_when_idle_sends_idle_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: dict[str, Any] = {}

    def fake_create(self, session_id, text, **kwargs):  # noqa: ANN001
        captured.update(kwargs)
        captured["session_id"] = session_id
        captured["text"] = text
        return {"id": "ms1"}

    monkeypatch.setattr(WaypointClient, "create_message_schedule", fake_create)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "schedule",
            "message",
            "create",
            "sess-1",
            "run tests",
            "--when-idle",
            "--idle-batch",
            "with-previous",
        ],
    )
    assert result.exit_code == 0, result.output
    assert captured["trigger"] == "idle"
    assert captured["idle_batch_mode"] == "with_previous"


def test_models_sweep_skips_fallback_and_isolates_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/backends":
            return httpx.Response(
                200,
                json={
                    "backends": [
                        {
                            "id": "claude_code",
                            "capabilities": {"is_fallback_for_managed_launch": False},
                        },
                        {
                            "id": "codex",
                            "capabilities": {"is_fallback_for_managed_launch": False},
                        },
                        {
                            "id": "tmux",
                            "capabilities": {"is_fallback_for_managed_launch": True},
                        },
                    ]
                },
            )
        if path.endswith("/models"):
            backend = path[len("/api/backends/") : -len("/models")]
            requested.append(backend)
            if backend == "codex":
                return httpx.Response(502, json={"detail": "codex discovery failed"})
            return httpx.Response(
                200, json={"backend": backend, "models": [{"id": "x"}]}
            )
        return httpx.Response(404, json={"detail": f"unexpected {path}"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(app, ["--config", str(_config(tmp_path)), "models"])
    assert result.exit_code == 0
    by_id = {entry["backend"]: entry for entry in json.loads(result.stdout)["backends"]}
    # The fallback backend is filtered out before any model request.
    assert set(by_id) == {"claude_code", "codex"}
    assert "tmux" not in requested
    # A live-discovery failure becomes an error entry, not a failed sweep.
    assert by_id["claude_code"]["models"] == [{"id": "x"}]
    assert "error" in by_id["codex"]


def test_backends_threads_emits_threads_and_params(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/backends/claude_code/threads":
            state["threads_params"] = dict(request.url.params)
            return httpx.Response(
                200,
                json={
                    "threads": [
                        {"id": "thread-1", "title": "Alpha", "cwd": "/tmp/repo"}
                    ]
                },
            )
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "backends",
            "threads",
            "claude_code",
            "--launch-target-id",
            "ssh-box",
        ],
    )
    assert result.exit_code == 0
    assert json.loads(result.stdout) == {
        "threads": [{"id": "thread-1", "title": "Alpha", "cwd": "/tmp/repo"}]
    }
    assert state["threads_params"] == {"launch_target_id": "ssh-box"}


def test_backends_threads_surfaces_server_capability_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/backends/tmux/threads":
            return httpx.Response(
                400,
                json={"detail": "thread discovery is not supported for tmux"},
            )
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        ["--config", str(_config(tmp_path)), "backends", "threads", "tmux"],
    )
    assert result.exit_code != 0
    assert "thread discovery is not supported for tmux" in result.output


def test_sessions_list_spawned_by_passes_param(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/sessions" and request.method == "GET":
            state["params"] = dict(request.url.params)
            return httpx.Response(
                200, json={"sessions": [{"id": "child-1", "spawner_session_id": "p1"}]}
            )
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        ["--config", str(_config(tmp_path)), "sessions", "list", "--spawned-by", "p1"],
    )
    assert result.exit_code == 0
    assert json.loads(result.stdout)["sessions"] == [
        {"id": "child-1", "spawner_session_id": "p1"}
    ]
    assert state["params"] == {"spawned_by": "p1"}


def test_sessions_list_mine_reads_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYPOINT_SESSION_ID", "my-session")
    state: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/sessions" and request.method == "GET":
            state["params"] = dict(request.url.params)
            return httpx.Response(200, json={"sessions": []})
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        ["--config", str(_config(tmp_path)), "sessions", "list", "--mine"],
    )
    assert result.exit_code == 0
    assert state["params"] == {"spawned_by": "my-session"}


def test_sessions_list_mine_errors_when_env_unset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("WAYPOINT_SESSION_ID", raising=False)
    result = runner.invoke(
        app,
        ["--config", str(_config(tmp_path)), "sessions", "list", "--mine"],
    )
    assert result.exit_code != 0
    assert "--spawned-by" in error_text(result.output)


def test_sessions_list_recursive_passes_param(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/sessions" and request.method == "GET":
            state["params"] = dict(request.url.params)
            return httpx.Response(200, json={"sessions": []})
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "list",
            "--spawned-by",
            "p1",
            "--recursive",
        ],
    )
    assert result.exit_code == 0, result.output
    assert state["params"] == {"spawned_by": "p1", "recursive": "true"}


def test_sessions_list_recursive_requires_scope(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        ["--config", str(_config(tmp_path)), "sessions", "list", "--recursive"],
    )
    assert result.exit_code != 0
    assert "recursive" in result.output.lower()


def test_sessions_list_idle_for_filters_client_side(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/sessions" and request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "sessions": [
                        {"id": "fresh", "last_event_at": now.isoformat()},
                        {
                            "id": "stale",
                            "last_event_at": (now - timedelta(hours=2)).isoformat(),
                        },
                    ]
                },
            )
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        ["--config", str(_config(tmp_path)), "sessions", "list", "--idle-for", "1h"],
    )
    assert result.exit_code == 0, result.output
    ids = [s["id"] for s in json.loads(result.stdout)["sessions"]]
    assert ids == ["stale"]


def test_sessions_tree_renders_nested(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/sessions" and request.method == "GET":
            params = dict(request.url.params)
            asked.append(params)
            if params == {"id": "root"}:
                rows = [{"id": "root", "title": "R", "status": "idle"}]
            else:
                rows = [
                    {"id": "a", "spawner_session_id": "root"},
                    {"id": "b", "spawner_session_id": "a"},
                ]
            return httpx.Response(200, json={"sessions": rows})
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        ["--config", str(_config(tmp_path)), "sessions", "tree", "root"],
    )
    assert result.exit_code == 0, result.output
    tree = json.loads(result.stdout)["tree"]
    assert tree["id"] == "root"
    assert tree["children"][0]["id"] == "a"
    assert tree["children"][0]["children"][0]["id"] == "b"
    assert asked == [{"id": "root"}, {"spawned_by": "root", "recursive": "true"}]


def test_sessions_tree_unknown_id_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/sessions" and request.method == "GET":
            assert dict(request.url.params) == {"id": "ghost"}
            return httpx.Response(200, json={"sessions": []})
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        ["--config", str(_config(tmp_path)), "sessions", "tree", "ghost"],
    )
    assert result.exit_code != 0
    assert "ghost" in result.output


def test_sessions_reap_deletes_matched_sessions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    deleted: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/sessions" and request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "sessions": [
                        {"id": "c1", "spawner_session_id": "p1"},
                        {"id": "c2", "spawner_session_id": "p1"},
                    ]
                },
            )
        if request.url.path.startswith("/api/sessions/") and request.method == "DELETE":
            sid = request.url.path.rsplit("/", 1)[-1]
            deleted.append(sid)
            return httpx.Response(200, json={"deleted": sid})
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        ["--config", str(_config(tmp_path)), "sessions", "reap", "--spawned-by", "p1"],
    )
    assert result.exit_code == 0
    summary = json.loads(result.stdout)
    assert set(summary["reaped"]) == {"c1", "c2"}
    assert summary["failed"] == []
    assert set(deleted) == {"c1", "c2"}


def test_sessions_reap_reports_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/sessions" and request.method == "GET":
            return httpx.Response(200, json={"sessions": [{"id": "c1"}, {"id": "c2"}]})
        if request.url.path == "/api/sessions/c1" and request.method == "DELETE":
            return httpx.Response(200, json={"deleted": "c1"})
        if request.url.path == "/api/sessions/c2" and request.method == "DELETE":
            return httpx.Response(500, json={"detail": "internal error"})
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        ["--config", str(_config(tmp_path)), "sessions", "reap", "--all"],
    )
    assert result.exit_code == 0
    summary = json.loads(result.stdout)
    assert summary["reaped"] == ["c1"]
    assert summary["failed"] == ["c2"]


def test_sessions_reap_requires_scope(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        ["--config", str(_config(tmp_path)), "sessions", "reap"],
    )
    assert result.exit_code != 0
    assert "--all" in result.output or "scope" in result.output


def test_sessions_launch_tag_sends_tags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/sessions" and request.method == "POST":
            state["create"] = json.loads(request.content)
            return httpx.Response(200, json={"session": {"id": "new"}})
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "start",
            "--backend",
            "codex",
            "--cwd",
            "/tmp",
            "--tag",
            "role=backend-lead",
            "--tag",
            "overflow",
        ],
    )
    assert result.exit_code == 0, result.output
    assert state["create"]["tags"] == {"role": "backend-lead", "overflow": ""}


def test_sessions_tag_command_sends_set_and_unset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/sessions/s1/tags" and request.method == "PATCH":
            state["body"] = json.loads(request.content)
            return httpx.Response(200, json={"session": {"id": "s1", "tags": {}}})
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "tag",
            "s1",
            "--set",
            "role=qa",
            "--unset",
            "old",
        ],
    )
    assert result.exit_code == 0, result.output
    assert state["body"] == {"set": {"role": "qa"}, "unset": ["old"]}


def test_sessions_tag_command_requires_change(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        ["--config", str(_config(tmp_path)), "sessions", "tag", "s1"],
    )
    assert result.exit_code != 0


def test_sessions_list_tag_passes_params(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/sessions" and request.method == "GET":
            state["params"] = list(request.url.params.multi_items())
            return httpx.Response(200, json={"sessions": []})
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "list",
            "--tag",
            "role=qa",
            "--tag",
            "overflow",
        ],
    )
    assert result.exit_code == 0, result.output
    assert state["params"] == [("tag", "role=qa"), ("tag", "overflow")]


def test_sessions_reap_tag_and_exclude(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    deleted: list[str] = []
    state: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/sessions" and request.method == "GET":
            state["params"] = list(request.url.params.multi_items())
            return httpx.Response(
                200, json={"sessions": [{"id": "keep"}, {"id": "drop"}]}
            )
        if request.url.path.startswith("/api/sessions/") and request.method == "DELETE":
            sid = request.url.path.rsplit("/", 1)[-1]
            deleted.append(sid)
            return httpx.Response(200, json={"deleted": sid})
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "reap",
            "--tag",
            "overflow",
            "--exclude",
            "keep",
        ],
    )
    assert result.exit_code == 0, result.output
    summary = json.loads(result.stdout)
    assert summary["reaped"] == ["drop"]
    assert summary["skipped"] == ["keep"]
    assert deleted == ["drop"]
    assert ("tag", "overflow") in state["params"]


def test_sessions_import_reads_json_file_and_emits_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload_path = tmp_path / "thread.json"
    payload_path.write_text(
        '{"thread_id": "thread-1", "cwd": "/tmp/repo"}', encoding="utf-8"
    )
    state: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/backends/claude_code/sessions/import":
            state["import_body"] = json.loads(request.content)
            return httpx.Response(200, json={"session": {"id": "imported-1"}})
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "import",
            "claude_code",
            "--json",
            str(payload_path),
        ],
    )
    assert result.exit_code == 0
    assert json.loads(result.stdout) == {"session": {"id": "imported-1"}}
    assert state["import_body"] == {"thread_id": "thread-1", "cwd": "/tmp/repo"}


def test_sessions_import_launch_env_overrides_json_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload_path = tmp_path / "thread.json"
    payload_path.write_text(
        json.dumps(
            {
                "thread_id": "thread-1",
                "launch_env": {"FROM_JSON": "old"},
            }
        ),
        encoding="utf-8",
    )
    state: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/backends/claude_code/sessions/import":
            state["import_body"] = json.loads(request.content)
            return httpx.Response(200, json={"session": {"id": "imported-env"}})
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "import",
            "claude_code",
            "--json",
            str(payload_path),
            "--launch-env",
            "FROM_FLAG=new",
            "--launch-env",
            "HAS_EQUALS=a=b",
        ],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {"session": {"id": "imported-env"}}
    assert state["import_body"] == {
        "thread_id": "thread-1",
        "launch_env": {"FROM_FLAG": "new", "HAS_EQUALS": "a=b"},
    }


def test_sessions_import_reads_stdin_when_dash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/backends/claude_code/sessions/import":
            state["import_body"] = json.loads(request.content)
            return httpx.Response(200, json={"session": {"id": "imported-stdin"}})
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "import",
            "claude_code",
            "--json",
            "-",
        ],
        input='{"thread_id": "stdin-1"}',
    )
    assert result.exit_code == 0
    assert json.loads(result.stdout) == {"session": {"id": "imported-stdin"}}
    assert state["import_body"] == {"thread_id": "stdin-1"}


def test_sessions_import_rejects_malformed_json(tmp_path: Path) -> None:
    payload_path = tmp_path / "thread.json"
    payload_path.write_text("not json", encoding="utf-8")
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "import",
            "claude_code",
            "--json",
            str(payload_path),
        ],
    )
    assert result.exit_code != 0
    assert "not valid JSON" in result.output


def test_sessions_import_rejects_non_object_json(tmp_path: Path) -> None:
    payload_path = tmp_path / "thread.json"
    payload_path.write_text('["thread-1"]', encoding="utf-8")
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "import",
            "claude_code",
            "--json",
            str(payload_path),
        ],
    )
    assert result.exit_code != 0
    assert "JSON object" in result.output


def test_sessions_output_filters_events_and_passes_messages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/sessions/s1/events":
            state["events_params"] = dict(request.url.params)
            return httpx.Response(
                200,
                json={
                    "events": [
                        {"kind": "status_update", "text": "busy", "sequence": 1},
                        {"kind": "user_input", "text": "question", "sequence": 2},
                        {"kind": "tool_call", "text": "ignored", "sequence": 3},
                        {
                            "kind": "agent_output",
                            "text": "answ",
                            "sequence": 4,
                            "metadata": {"item_id": "1"},
                        },
                        {
                            "kind": "agent_output",
                            "text": "er",
                            "sequence": 5,
                            "metadata": {"item_id": "1"},
                        },
                        {"kind": "system_note", "text": "ignored", "sequence": 6},
                    ],
                    "has_more": True,
                },
            )
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "output",
            "s1",
            "--messages",
            "7",
        ],
    )
    assert result.exit_code == 0

    def dict_without_none(d):
        return {k: v for k, v in d.items() if v is not None}

    actual = json.loads(result.stdout)
    actual["events"] = [dict_without_none(e) for e in actual["events"]]

    assert actual == {
        "events": [
            {"kind": "user_input", "text": "question", "sequence": 2},
            {
                "kind": "agent_output",
                "text": "answer",
                "sequence": 5,
                "metadata": {"item_id": "1"},
            },
        ]
    }
    assert state["events_params"] == {"messages": "7"}


def test_sessions_output_text_prints_only_agent_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/sessions/s1/events":
            return httpx.Response(
                200,
                json={
                    "events": [
                        {"kind": "user_input", "text": "question", "sequence": 1},
                        {
                            "kind": "agent_output",
                            "text": "hello",
                            "sequence": 2,
                            "metadata": {"item_id": "1"},
                        },
                        {"kind": "tool_result", "text": "ignored", "sequence": 3},
                        {
                            "kind": "agent_output",
                            "text": " world",
                            "sequence": 4,
                            "metadata": {"item_id": "2"},
                        },
                    ],
                    "has_more": False,
                },
            )
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "output",
            "s1",
            "--text",
        ],
    )
    assert result.exit_code == 0
    assert result.stdout == "hello\n\n world"


def test_sessions_output_compact_returns_messages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/sessions/s1/events":
            return httpx.Response(
                200,
                json={
                    "events": [
                        {"kind": "status_update", "text": "busy", "sequence": 1},
                        {"kind": "user_input", "text": "question", "sequence": 2},
                        {
                            "kind": "agent_output",
                            "text": "answ",
                            "sequence": 3,
                            "metadata": {
                                "item_id": "msg-1",
                                "payload": {"verbose": True},
                            },
                        },
                        {
                            "kind": "agent_output",
                            "text": "er",
                            "sequence": 4,
                            "metadata": {
                                "item_id": "msg-1",
                                "payload": {"verbose": True},
                            },
                        },
                        {"kind": "tool_result", "text": "ignored", "sequence": 5},
                    ],
                    "has_more": True,
                },
            )
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "output",
            "s1",
            "--compact",
        ],
    )
    assert result.exit_code == 0

    assert json.loads(result.stdout) == {
        "messages": [
            {"seq": 2, "role": "user", "text": "question"},
            {
                "seq": 4,
                "role": "assistant",
                "text": "answer",
                "item_id": "msg-1",
            },
        ],
        "has_more": True,
    }


def test_sessions_output_compact_rejects_text(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "output",
            "s1",
            "--compact",
            "--text",
        ],
    )

    assert result.exit_code == 1
    assert "--compact cannot be combined with --text" in result.output


def test_sessions_output_compact_rejects_raw(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "output",
            "s1",
            "--compact",
            "--raw",
        ],
    )

    assert result.exit_code == 1
    assert "--compact cannot be combined with --raw" in result.output


def test_answer_question_rejects_malformed_answers_json(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "answer-question",
            "s1",
            "--answer",
            "ok",
            "--answers-json",
            "not json",
        ],
    )
    assert result.exit_code != 0
    assert "not valid JSON" in result.output


def test_answer_question_rejects_non_array_answers_json(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "answer-question",
            "s1",
            "--answer",
            "ok",
            "--answers-json",
            '{"question": "q"}',
        ],
    )
    assert result.exit_code != 0
    assert "array of objects" in result.output


def test_config_is_a_top_level_option(tmp_path: Path) -> None:
    # `--config` lives on the root app, before the command.
    result = runner.invoke(app, ["--config", str(_config(tmp_path)), "reset"])
    assert result.exit_code == 0
    assert "Nothing to reset" in result.stdout


def test_reset_requires_yes_to_delete(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "waypoint.db").write_text("x", encoding="utf-8")
    result = runner.invoke(app, ["--config", str(cfg), "reset"])
    assert result.exit_code == 0
    assert "Would remove" in result.stdout
    assert (tmp_path / "data" / "waypoint.db").exists()


def test_unknown_backend_is_rejected(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "start",
            "--backend",
            "bogus",
            "--cwd",
            "/tmp",
        ],
    )
    assert result.exit_code != 0
    assert "unknown backend" in result.output


def test_doctor_reports_config_path(tmp_path: Path) -> None:
    result = runner.invoke(app, ["--config", str(_config(tmp_path)), "doctor"])
    assert result.exit_code == 0
    assert "config_path" in result.stdout


def test_schedule_help_lists_commands() -> None:
    result = runner.invoke(app, ["schedule", "--help"])
    assert result.exit_code == 0
    for name in ("list", "create", "delete", "clear-history"):
        assert name in result.stdout


def test_schedule_create_rejects_unknown_backend(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "schedule",
            "create",
            "--backend",
            "bogus",
            "--cwd",
            "/tmp",
        ],
    )
    assert result.exit_code != 0
    assert "unknown backend" in result.output


def test_schedule_create_emits_schedule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/schedules" and request.method == "POST":
            payload = json.loads(request.content)
            state["payload"] = payload
            return httpx.Response(200, json={"schedule": {"id": "sc1", **payload}})
        return httpx.Response(404, json={"detail": "unexpected"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "schedule",
            "create",
            "--backend",
            "claude_code",
            "--cwd",
            "/tmp",
            "--prompt",
            "hello",
            "--launch-env",
            "FOO=bar",
            "--launch-env",
            "HAS_EQUALS=a=b",
            "--delay-seconds",
            "60",
        ],
    )
    assert result.exit_code == 0
    out = json.loads(result.stdout)
    assert out["schedule"]["id"] == "sc1"
    assert out["schedule"]["initial_prompt"] == "hello"
    assert out["schedule"]["delay_seconds"] == 60
    payload = state["payload"]
    assert isinstance(payload, dict)
    assert payload["launch_env"] == {"FOO": "bar", "HAS_EQUALS": "a=b"}


def test_parse_wait_until_defaults_and_validates() -> None:
    assert parse_wait_until(None) == frozenset(
        {"idle", "waiting_input", "exited", "error"}
    )
    assert parse_wait_until("exited, error") == frozenset({"exited", "error"})
    with pytest.raises(typer.BadParameter):
        parse_wait_until("bogus,idle")
    with pytest.raises(typer.BadParameter):
        parse_wait_until(",")
    assert parse_wait_until("idle,awaiting_answer") == frozenset(
        {"idle", "awaiting_answer"}
    )


def test_awaiting_answer_matches_only_a_turn_ended_on_its_question() -> None:
    until = parse_wait_until("idle,awaiting_answer")
    waiting = {"status": "waiting_input", "awaiting_answer": False}
    assert reached_wait_status(waiting, until) is None
    assert reached_wait_status({**waiting, "awaiting_answer": True}, until) == (
        "waiting_input"
    )
    assert reached_wait_status({"status": "idle"}, until) == "idle"
    assert reached_wait_status({"status": "running"}, until) is None


def test_exit_code_for_wait_maps_terminal_status() -> None:
    assert exit_code_for_wait(None) == 124  # timeout
    assert exit_code_for_wait("error") == 1
    assert exit_code_for_wait("idle") == 0
    assert exit_code_for_wait("waiting_input") == 0
    assert exit_code_for_wait("exited") == 0


def _session_state(status: str) -> dict[str, Any]:
    return {
        "type": "session_state",
        "payload": {"session": {"id": "s1", "status": status}},
    }


def _patch_stream(
    monkeypatch: pytest.MonkeyPatch, envelopes: list[dict[str, Any]]
) -> None:
    async def stream(self: WaypointClient, session_id: str) -> AsyncIterator[dict]:
        for envelope in envelopes:
            yield envelope

    monkeypatch.setattr(WaypointClient, "stream_session_envelopes", stream)


def test_wait_emits_final_session_and_exits_zero_on_idle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYPOINT_TOKEN", "t")
    _patch_stream(monkeypatch, [_session_state("running"), _session_state("idle")])
    result = runner.invoke(
        app, ["--config", str(_config(tmp_path)), "sessions", "wait", "s1"]
    )
    assert result.exit_code == 0
    # Nothing intermediate: a single final session blob.
    assert json.loads(result.stdout)["session"]["status"] == "idle"


def test_wait_exits_one_on_error_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYPOINT_TOKEN", "t")
    _patch_stream(monkeypatch, [_session_state("error")])
    result = runner.invoke(
        app, ["--config", str(_config(tmp_path)), "sessions", "wait", "s1"]
    )
    assert result.exit_code == 1
    assert json.loads(result.stdout)["session"]["status"] == "error"


def test_wait_falls_back_to_polling_when_ws_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYPOINT_TOKEN", "t")

    async def failing_stream(
        self: WaypointClient, session_id: str
    ) -> AsyncIterator[dict]:
        raise OSError("connection refused")
        yield {}  # pragma: no cover - makes this an async generator

    monkeypatch.setattr(WaypointClient, "stream_session_envelopes", failing_stream)
    monkeypatch.setattr(
        WaypointClient,
        "get_session",
        lambda self, session_id: {"id": session_id, "status": "exited"},
    )
    result = runner.invoke(
        app, ["--config", str(_config(tmp_path)), "sessions", "wait", "s1"]
    )
    assert result.exit_code == 0
    assert json.loads(result.stdout)["session"]["status"] == "exited"


def test_wait_times_out_with_code_124(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYPOINT_TOKEN", "t")
    # A stream that never reaches the until-set; the timeout must win.
    _patch_stream(monkeypatch, [_session_state("running")])
    monkeypatch.setattr(
        WaypointClient,
        "get_session",
        lambda self, session_id: {"id": session_id, "status": "running"},
    )
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "wait",
            "s1",
            "--timeout",
            "0.05",
        ],
    )
    assert result.exit_code == 124
    assert json.loads(result.stdout)["session"]["status"] == "running"


def test_events_follow_streams_ndjson_until_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYPOINT_TOKEN", "t")
    _patch_stream(
        monkeypatch,
        [
            {"type": "event", "payload": {"event": {"sequence": 1}}},
            _session_state("running"),
            {"type": "event", "payload": {"event": {"sequence": 2}}},
            _session_state("exited"),
            {"type": "event", "payload": {"event": {"sequence": 3}}},
        ],
    )
    result = runner.invoke(
        app,
        ["--config", str(_config(tmp_path)), "sessions", "events", "s1", "--follow"],
    )
    assert result.exit_code == 0
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    # Only event envelopes are emitted, one compact JSON object per line, and
    # the stream stops at the terminal `exited` state (event 3 never prints).
    assert len(lines) == 2
    assert all(
        line == json.dumps(json.loads(line), separators=(",", ":")) for line in lines
    )
    assert [json.loads(line)["payload"]["event"]["sequence"] for line in lines] == [
        1,
        2,
    ]


def _board_set_meta_handler(
    request: httpx.Request, state: dict[str, Any]
) -> httpx.Response:
    path = request.url.path
    if path == "/api/board/job:x" and request.method == "GET":
        key_filter = request.url.params.get("key")
        entries = [
            {"id": 42, "channel": "job:x", "key": "task:1", "text": "original text"}
        ]
        if key_filter:
            entries = [e for e in entries if e.get("key") == key_filter]
        return httpx.Response(200, json={"channel": "job:x", "entries": entries})
    if path == "/api/board/job:x/entries/42" and request.method == "PATCH":
        payload = json.loads(request.content)
        state["patch_body"] = payload
        return httpx.Response(
            200,
            json={
                "entry": {
                    "id": 42,
                    "channel": "job:x",
                    "text": "original text",
                    **payload,
                }
            },
        )
    return httpx.Response(404, json={"detail": f"unexpected {path}"})


def test_board_set_meta_by_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state: dict[str, Any] = {}

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(
            transport=httpx.MockTransport(lambda r: _board_set_meta_handler(r, state)),
            base_url="http://t",
        )
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "board",
            "set-meta",
            "job:x",
            "--key",
            "task:1",
            "--meta",
            "status=done",
        ],
    )
    assert result.exit_code == 0
    out = json.loads(result.stdout)
    # Text is preserved; only metadata changed.
    assert out["entry"]["text"] == "original text"
    assert out["entry"]["metadata"] == {"status": "done"}
    assert "text" not in state["patch_body"]


def test_board_set_meta_by_entry_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, Any] = {}

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(
            transport=httpx.MockTransport(lambda r: _board_set_meta_handler(r, state)),
            base_url="http://t",
        )
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "board",
            "set-meta",
            "job:x",
            "--entry-id",
            "42",
            "--meta",
            "status=blocked",
        ],
    )
    assert result.exit_code == 0
    out = json.loads(result.stdout)
    assert out["entry"]["text"] == "original text"
    assert out["entry"]["metadata"] == {"status": "blocked"}
    assert "text" not in state["patch_body"]


def _start_in_worktree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cwd: str,
    respond: Callable[[dict[str, Any]], httpx.Response],
    *,
    branch: str = "feat/foo",
    extra: Sequence[str] = (),
) -> tuple[Any, dict[str, Any]]:
    """Run ``sessions start --worktree`` against a stand-in server; return the
    result and the request body it was sent."""
    sent: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/sessions" and request.method == "POST":
            sent.update(json.loads(request.content))
            return respond(sent)
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "start",
            "--backend",
            "codex",
            "--cwd",
            cwd,
            "--worktree",
            branch,
            *extra,
        ],
    )
    return result, sent


def test_sessions_start_worktree_asks_the_server_for_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, body = _start_in_worktree(
        tmp_path,
        monkeypatch,
        "/repos/myrepo",
        lambda _: httpx.Response(200, json={"session": {"id": "new"}}),
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {"session": {"id": "new"}}
    assert body["worktree"] == {
        "repo": "/repos/myrepo",
        "branch": "feat/foo",
        "base": None,
    }
    assert "cwd" not in body and "worktree_path" not in body


def test_sessions_start_worktree_resolves_a_relative_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "repo").mkdir()
    monkeypatch.chdir(tmp_path)
    result, body = _start_in_worktree(
        tmp_path,
        monkeypatch,
        "repo",
        lambda _: httpx.Response(200, json={"session": {"id": "new"}}),
    )
    assert result.exit_code == 0, result.output
    assert body["worktree"]["repo"] == str((tmp_path / "repo").resolve())


def test_sessions_start_worktree_sends_its_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, body = _start_in_worktree(
        tmp_path,
        monkeypatch,
        "/repos/myrepo",
        lambda _: httpx.Response(200, json={"session": {"id": "new"}}),
        extra=("--worktree-base", "origin/main"),
    )
    assert result.exit_code == 0, result.output
    assert body["worktree"]["base"] == "origin/main"


@pytest.mark.parametrize(
    ("cwd", "branch", "parameter"),
    [("/repos/myrepo", "", "--worktree"), ("", "feat/foo", "--cwd")],
)
def test_sessions_start_worktree_needs_a_cwd_and_a_branch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cwd: str,
    branch: str,
    parameter: str,
) -> None:
    result, body = _start_in_worktree(
        tmp_path,
        monkeypatch,
        cwd,
        lambda _: httpx.Response(200, json={"session": {"id": "new"}}),
        branch=branch,
    )
    assert result.exit_code == 2
    assert parameter in error_text(result.stderr)
    assert body == {}


def test_sessions_start_launch_env_sends_request_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/sessions" and request.method == "POST":
            body = json.loads(request.content)
            state["create_body"] = body
            return httpx.Response(200, json={"session": {"id": "new", **body}})
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "start",
            "--backend",
            "codex",
            "--cwd",
            "/tmp/repo",
            "--launch-env",
            "FOO=bar",
            "--launch-env",
            "HAS_EQUALS=a=b",
        ],
    )
    assert result.exit_code == 0, result.output
    body = state["create_body"]
    assert isinstance(body, dict)
    assert body["launch_env"] == {"FOO": "bar", "HAS_EQUALS": "a=b"}


def test_sessions_start_rejects_malformed_launch_env(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "start",
            "--backend",
            "codex",
            "--cwd",
            "/tmp/repo",
            "--launch-env",
            "NOT_KEY_VALUE",
        ],
    )
    assert result.exit_code == 2


@pytest.mark.parametrize(
    ("status_code", "detail", "expected"),
    [
        (400, "branch 'feat/foo' already exists", "branch 'feat/foo' already exists"),
        # A server that predates worktrees ignores the field.
        (400, "invalid launch: cwd: Field required", "cannot make worktrees"),
        (
            422,
            [{"type": "missing", "loc": ["body", "cwd"], "msg": "Field required"}],
            "cannot make worktrees",
        ),
    ],
)
def test_sessions_start_worktree_refusal_is_one_sentence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
    detail: Any,
    expected: str,
) -> None:
    result, _ = _start_in_worktree(
        tmp_path,
        monkeypatch,
        "/repos/myrepo",
        lambda _: httpx.Response(status_code, json={"detail": detail}),
    )
    assert result.exit_code == 1
    assert result.stderr.startswith("error: ")
    assert expected in result.stderr
    assert "/api/sessions" not in result.stderr
    assert result.stderr.count("\n") == 1


# ── multi-id sessions wait ────────────────────────────────────────────────────


def _session_state_for(session_id: str, status: str) -> dict[str, Any]:
    """Session-state envelope with the given id (unlike _session_state which hardcodes s1)."""
    return {
        "type": "session_state",
        "payload": {"session": {"id": session_id, "status": status}},
    }


def test_wait_multi_all_emits_sessions_and_exits_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYPOINT_TOKEN", "t")

    streams: dict[str, list[dict[str, Any]]] = {
        "s1": [_session_state_for("s1", "running"), _session_state_for("s1", "idle")],
        "s2": [_session_state_for("s2", "idle")],
    }

    async def stream(self: WaypointClient, session_id: str) -> AsyncIterator[dict]:
        for envelope in streams[session_id]:
            yield envelope

    monkeypatch.setattr(WaypointClient, "stream_session_envelopes", stream)
    result = runner.invoke(
        app,
        ["--config", str(_config(tmp_path)), "sessions", "wait", "s1", "s2"],
    )
    assert result.exit_code == 0
    out = json.loads(result.stdout)
    assert "sessions" in out
    statuses = {s["id"]: s["status"] for s in out["sessions"]}
    assert statuses["s1"] == "idle"
    assert statuses["s2"] == "idle"


def test_wait_multi_any_returns_first_and_exits_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYPOINT_TOKEN", "t")

    # s2 reaches idle immediately; s1 would block indefinitely without cancel.
    import asyncio

    async def stream(self: WaypointClient, session_id: str) -> AsyncIterator[dict]:
        if session_id == "s2":
            yield _session_state("idle")
        else:
            # Never yields a terminal status — would block without --any.
            await asyncio.sleep(60)
            yield _session_state("idle")

    monkeypatch.setattr(WaypointClient, "stream_session_envelopes", stream)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "wait",
            "s1",
            "s2",
            "--any",
        ],
    )
    assert result.exit_code == 0
    out = json.loads(result.stdout)
    # --any returns a single-element sessions list (the first to finish).
    assert "sessions" in out
    assert len(out["sessions"]) == 1
    assert out["sessions"][0]["status"] == "idle"


def test_wait_multi_exits_one_when_any_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYPOINT_TOKEN", "t")

    streams: dict[str, list[dict[str, Any]]] = {
        "s1": [_session_state_for("s1", "idle")],
        "s2": [_session_state_for("s2", "error")],
    }

    async def stream(self: WaypointClient, session_id: str) -> AsyncIterator[dict]:
        for envelope in streams[session_id]:
            yield envelope

    monkeypatch.setattr(WaypointClient, "stream_session_envelopes", stream)
    result = runner.invoke(
        app,
        ["--config", str(_config(tmp_path)), "sessions", "wait", "s1", "s2"],
    )
    assert result.exit_code == 1


def test_wait_multi_exits_124_on_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYPOINT_TOKEN", "t")

    _patch_stream(monkeypatch, [_session_state("running")])
    monkeypatch.setattr(
        WaypointClient,
        "get_session",
        lambda self, session_id: {"id": session_id, "status": "running"},
    )
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "wait",
            "s1",
            "s2",
            "--timeout",
            "0.05",
        ],
    )
    assert result.exit_code == 124


# ── fleet events --follow ─────────────────────────────────────────────────────


def test_events_follow_single_session_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Single-id follow still works without a session_id prefix in output."""
    monkeypatch.setenv("WAYPOINT_TOKEN", "t")
    _patch_stream(
        monkeypatch,
        [
            {
                "type": "event",
                "payload": {"event": {"sequence": 1, "kind": "agent_output"}},
            },
            _session_state("exited"),
        ],
    )
    result = runner.invoke(
        app,
        ["--config", str(_config(tmp_path)), "sessions", "events", "s1", "--follow"],
    )
    assert result.exit_code == 0
    lines = [ln for ln in result.stdout.splitlines() if ln.strip()]
    assert len(lines) == 1
    # No session_id prefix for single-session follow.
    envelope = json.loads(lines[0])
    assert "session_id" not in envelope
    assert envelope["type"] == "event"


def test_events_follow_multi_prefixes_session_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYPOINT_TOKEN", "t")

    streams: dict[str, list[dict[str, Any]]] = {
        "s1": [
            {
                "type": "event",
                "payload": {"event": {"sequence": 1, "kind": "agent_output"}},
            },
            _session_state_for("s1", "exited"),
        ],
        "s2": [
            {
                "type": "event",
                "payload": {"event": {"sequence": 2, "kind": "user_input"}},
            },
            _session_state_for("s2", "exited"),
        ],
    }

    async def stream(self: WaypointClient, session_id: str) -> AsyncIterator[dict]:
        for envelope in streams[session_id]:
            yield envelope

    monkeypatch.setattr(WaypointClient, "stream_session_envelopes", stream)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "events",
            "s1",
            "s2",
            "--follow",
        ],
    )
    assert result.exit_code == 0
    lines = [ln for ln in result.stdout.splitlines() if ln.strip()]
    assert len(lines) == 2
    session_ids_seen = {json.loads(ln)["session_id"] for ln in lines}
    assert session_ids_seen == {"s1", "s2"}


def test_events_follow_filter_type_excludes_non_matching(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYPOINT_TOKEN", "t")
    _patch_stream(
        monkeypatch,
        [
            {
                "type": "event",
                "payload": {"event": {"sequence": 1, "kind": "agent_output"}},
            },
            {
                "type": "event",
                "payload": {"event": {"sequence": 2, "kind": "approval_request"}},
            },
            _session_state("exited"),
        ],
    )
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "events",
            "s1",
            "--follow",
            "--filter",
            "approval_request",
        ],
    )
    assert result.exit_code == 0
    lines = [ln for ln in result.stdout.splitlines() if ln.strip()]
    assert len(lines) == 1
    assert json.loads(lines[0])["payload"]["event"]["kind"] == "approval_request"


def test_events_follow_spawned_by_resolves_sessions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYPOINT_TOKEN", "t")

    all_sessions = [
        {"id": "child1", "spawner_session_id": "parent"},
        {"id": "child2", "spawner_session_id": "parent"},
        {"id": "other", "spawner_session_id": "other-parent"},
    ]
    seen_ids: list[str] = []

    async def stream(self: WaypointClient, session_id: str) -> AsyncIterator[dict]:
        seen_ids.append(session_id)
        yield _session_state("exited")

    def fake_list_sessions(self: WaypointClient, spawned_by: str) -> list[dict]:
        return [s for s in all_sessions if s["spawner_session_id"] == spawned_by]

    monkeypatch.setattr(WaypointClient, "stream_session_envelopes", stream)
    monkeypatch.setattr(WaypointClient, "list_sessions", fake_list_sessions)

    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "events",
            "--follow",
            "--spawned-by",
            "parent",
        ],
    )
    assert result.exit_code == 0
    assert set(seen_ids) == {"child1", "child2"}


def test_events_follow_mine_resolves_spawned_sessions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYPOINT_TOKEN", "t")
    monkeypatch.setenv("WAYPOINT_SESSION_ID", "me")

    all_sessions = [
        {"id": "my-child", "spawner_session_id": "me"},
        {"id": "other", "spawner_session_id": "someone-else"},
    ]
    seen_ids: list[str] = []

    async def stream(self: WaypointClient, session_id: str) -> AsyncIterator[dict]:
        seen_ids.append(session_id)
        yield _session_state("exited")

    def fake_list_sessions(self: WaypointClient, spawned_by: str) -> list[dict]:
        return [s for s in all_sessions if s["spawner_session_id"] == spawned_by]

    monkeypatch.setattr(WaypointClient, "stream_session_envelopes", stream)
    monkeypatch.setattr(WaypointClient, "list_sessions", fake_list_sessions)

    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "events",
            "--follow",
            "--mine",
        ],
    )
    assert result.exit_code == 0
    assert seen_ids == ["my-child"]


def test_events_follow_takes_both_spawn_filters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYPOINT_TOKEN", "t")
    monkeypatch.setenv("WAYPOINT_SESSION_ID", "me")

    children = {"parent": ["p1", "both"], "me": ["both", "m1"]}
    asked: list[str] = []
    seen_ids: list[str] = []

    async def stream(self: WaypointClient, session_id: str) -> AsyncIterator[dict]:
        seen_ids.append(session_id)
        yield _session_state("exited")

    def fake_list_sessions(self: WaypointClient, spawned_by: str) -> list[dict]:
        asked.append(spawned_by)
        return [{"id": session_id} for session_id in children[spawned_by]]

    monkeypatch.setattr(WaypointClient, "stream_session_envelopes", stream)
    monkeypatch.setattr(WaypointClient, "list_sessions", fake_list_sessions)

    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "events",
            "--follow",
            "--spawned-by",
            "parent",
            "--mine",
        ],
    )
    assert result.exit_code == 0
    assert asked == ["parent", "me"]
    assert seen_ids == ["p1", "both", "m1"]


# ── sessions send timeout semantics ──────────────────────────────────────────


def test_sessions_send_reports_delivered_on_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYPOINT_TOKEN", "t")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/sessions/s1/input":
            raise httpx.ReadTimeout("timeout", request=request)
        if request.url.path == "/api/sessions/s1":
            return httpx.Response(
                200, json={"session": {"id": "s1", "status": "running"}}
            )
        return httpx.Response(404, json={"detail": "unexpected"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        ["--config", str(_config(tmp_path)), "sessions", "send", "s1", "hi"],
    )
    assert result.exit_code == 0
    out = json.loads(result.stdout)
    assert out["session"]["send"] == "delivered"


def test_sessions_send_reports_unknown_on_timeout_idle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYPOINT_TOKEN", "t")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/sessions/s1/input":
            raise httpx.ReadTimeout("timeout", request=request)
        if request.url.path == "/api/sessions/s1":
            return httpx.Response(200, json={"session": {"id": "s1", "status": "idle"}})
        return httpx.Response(404, json={"detail": "unexpected"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        ["--config", str(_config(tmp_path)), "sessions", "send", "s1", "hi"],
    )
    # unknown send → exits 1 to signal uncertainty
    assert result.exit_code == 1
    out = json.loads(result.stdout)
    assert out["session"]["send"] == "unknown"


# ── sessions upload / sessions send --attachment-id ───────────────────────────


def test_sessions_upload_emits_attachment_specs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYPOINT_TOKEN", "t")
    f1 = tmp_path / "img.png"
    f2 = tmp_path / "doc.txt"
    f1.write_bytes(b"\x89PNG")
    f2.write_text("hello")
    uploads: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if (
            request.url.path == "/api/sessions/s1/attachments"
            and request.method == "POST"
        ):
            n = len(uploads) + 1
            att_id = f"att{n:032x}"
            uploads.append(att_id)
            return httpx.Response(
                200,
                json={
                    "id": att_id,
                    "filename": f"file{n}",
                    "mime": "application/octet-stream",
                    "size": 4,
                    "kind": "file",
                },
            )
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "upload",
            "s1",
            str(f1),
            str(f2),
        ],
    )
    assert result.exit_code == 0, result.output
    out = json.loads(result.stdout)
    assert "attachments" in out
    assert len(out["attachments"]) == 2
    assert [a["id"] for a in out["attachments"]] == uploads


def test_sessions_upload_pin_sends_form_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYPOINT_TOKEN", "t")
    f = tmp_path / "a.txt"
    f.write_text("x")
    state: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if (
            request.url.path == "/api/sessions/s1/attachments"
            and request.method == "POST"
        ):
            state["pinned"] = b'name="pin"' in request.content
            return httpx.Response(
                200,
                json={
                    "id": "att" + "0" * 29,
                    "filename": "a.txt",
                    "mime": "text/plain",
                    "size": 1,
                    "kind": "file",
                },
            )
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "upload",
            "s1",
            str(f),
            "--pin",
        ],
    )
    assert result.exit_code == 0, result.output
    assert state["pinned"] is True


def test_sessions_attachments_list_get_delete_pin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYPOINT_TOKEN", "t")
    state: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/sessions/s1/attachments" and request.method == "GET":
            return httpx.Response(200, json=[{"id": "a" * 32, "filename": "shot.png"}])
        if path.startswith("/api/sessions/s1/attachments/"):
            tail = path[len("/api/sessions/s1/attachments/") :]
            if tail.endswith("/pin"):
                state["pin"] = (request.method, tail[: -len("/pin")])
                return httpx.Response(204)
            if request.method == "GET":
                return httpx.Response(
                    200,
                    content=b"blob-bytes",
                    headers={"content-disposition": 'inline; filename="shot.png"'},
                )
            if request.method == "DELETE":
                state["deleted"] = tail
                return httpx.Response(204)
        return httpx.Response(404, json={"detail": f"unexpected {path}"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    cfg = str(_config(tmp_path))

    listed = runner.invoke(
        app, ["--config", cfg, "sessions", "attachments", "list", "s1"]
    )
    assert listed.exit_code == 0, listed.output
    assert json.loads(listed.stdout)["attachments"][0]["filename"] == "shot.png"

    out_path = tmp_path / "downloaded.png"
    got = runner.invoke(
        app,
        [
            "--config",
            cfg,
            "sessions",
            "attachments",
            "get",
            "s1",
            "a" * 32,
            "--out",
            str(out_path),
        ],
    )
    assert got.exit_code == 0, got.output
    assert out_path.read_bytes() == b"blob-bytes"

    deleted = runner.invoke(
        app, ["--config", cfg, "sessions", "attachments", "delete", "s1", "b" * 32]
    )
    assert deleted.exit_code == 0, deleted.output
    assert state["deleted"] == "b" * 32

    pinned = runner.invoke(
        app, ["--config", cfg, "sessions", "attachments", "pin", "s1", "c" * 32]
    )
    assert pinned.exit_code == 0, pinned.output
    assert state["pin"] == ("POST", "c" * 32)

    unpinned = runner.invoke(
        app, ["--config", cfg, "sessions", "attachments", "unpin", "s1", "c" * 32]
    )
    assert unpinned.exit_code == 0, unpinned.output
    assert state["pin"] == ("DELETE", "c" * 32)


def test_sessions_attachments_get_out_directory_uses_filename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYPOINT_TOKEN", "t")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"blob",
            headers={"content-disposition": 'inline; filename="shot.png"'},
        )

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    out_dir = tmp_path / "downloads"
    out_dir.mkdir()
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "attachments",
            "get",
            "s1",
            "a" * 32,
            "--out",
            str(out_dir),
        ],
    )
    assert result.exit_code == 0, result.output
    # A directory --out lands the blob under its original filename.
    assert (out_dir / "shot.png").read_bytes() == b"blob"


def test_sessions_send_attachment_id_passes_ids_to_send_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYPOINT_TOKEN", "t")
    state: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/sessions/s1/input":
            state["input_body"] = json.loads(request.content)
            return httpx.Response(200, json={"session": {"id": "s1"}})
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "send",
            "s1",
            "hello",
            "--attachment-id",
            "id-aaa",
            "--attachment-id",
            "id-bbb",
        ],
    )
    assert result.exit_code == 0, result.output
    assert state["input_body"]["attachments"] == ["id-aaa", "id-bbb"]


def test_sessions_shell_posts_the_command_and_prints_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYPOINT_TOKEN", "t")
    # With no session id the command is the human's, and carries no sender.
    monkeypatch.delenv("WAYPOINT_SESSION_ID", raising=False)
    seen: list[tuple[str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"session": {"id": "s1", "status": "idle"}})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "shell",
            "s1",
            "ls -l | wc -l",
        ],
    )
    assert result.exit_code == 0, result.output
    assert seen == [("/api/sessions/s1/shell", {"command": "ls -l | wc -l"})]
    assert json.loads(result.output) == {"session": {"id": "s1", "status": "idle"}}


def test_sessions_shell_stamps_the_sender_and_reports_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYPOINT_TOKEN", "t")
    monkeypatch.setenv("WAYPOINT_SESSION_ID", "peer")
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(
            200, json={"session": {"id": "s1"}, "held_message": {"id": "h1"}}
        )

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    base = ["--config", str(_config(tmp_path)), "sessions", "shell", "s1", "ls"]
    result = runner.invoke(app, base)
    assert result.exit_code == 0, result.output
    assert seen == [{"command": "ls", "sender_session_id": "peer"}]
    assert json.loads(result.output) == {
        "session": {"id": "s1", "send": "held", "held_message_id": "h1"}
    }
    # An explicit sender wins over the environment's.
    runner.invoke(app, [*base, "--sender-session-id", "other"])
    assert seen[-1]["sender_session_id"] == "other"


def test_sessions_shell_reports_a_session_that_does_not_run_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYPOINT_TOKEN", "t")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            409, json={"detail": "this session does not run shell commands"}
        )

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        ["--config", str(_config(tmp_path)), "sessions", "shell", "s1", "ls"],
    )
    assert result.exit_code == 1
    assert "does not run shell commands" in result.output


def test_sessions_send_stamps_sender_and_reports_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYPOINT_TOKEN", "t")
    monkeypatch.setenv("WAYPOINT_SESSION_ID", "peer")
    state: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        state["input_body"] = json.loads(request.content)
        return httpx.Response(
            200, json={"session": {"id": "s1"}, "held_message": {"id": "h1"}}
        )

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app, ["--config", str(_config(tmp_path)), "sessions", "send", "s1", "hi"]
    )
    assert result.exit_code == 0, result.output
    assert state["input_body"]["sender_session_id"] == "peer"
    assert json.loads(result.output)["session"]["send"] == "held"


def test_sessions_send_attach_and_attachment_id_combined(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYPOINT_TOKEN", "t")
    f = tmp_path / "a.txt"
    f.write_text("x")
    state: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if (
            request.url.path == "/api/sessions/s1/attachments"
            and request.method == "POST"
        ):
            return httpx.Response(
                200,
                json={
                    "id": "uploaded-id",
                    "filename": "a.txt",
                    "mime": "text/plain",
                    "size": 1,
                    "kind": "file",
                },
            )
        if request.url.path == "/api/sessions/s1/input":
            state["input_body"] = json.loads(request.content)
            return httpx.Response(200, json={"session": {"id": "s1"}})
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "send",
            "s1",
            "hello",
            "--attach",
            str(f),
            "--attachment-id",
            "preexisting-id",
        ],
    )
    assert result.exit_code == 0, result.output
    # uploaded files come first, then explicit IDs
    assert state["input_body"]["attachments"] == ["uploaded-id", "preexisting-id"]


# ── usage command ─────────────────────────────────────────────────────────────


def test_usage_emits_dashboard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/usage" and request.method == "GET":
            return httpx.Response(200, json={"buckets": [], "total_cost_usd": 0.5})
        return httpx.Response(404, json={"detail": "unexpected"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(app, ["--config", str(_config(tmp_path)), "usage"])
    assert result.exit_code == 0
    out = json.loads(result.stdout)
    assert out["buckets"] == []
    assert out["total_cost_usd"] == 0.5


def test_usage_refresh_posts_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    called: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/usage/refresh" and request.method == "POST":
            called.append("refresh")
            return httpx.Response(
                200, json={"buckets": [{"id": "b1"}], "total_cost_usd": 2.0}
            )
        return httpx.Response(404, json={"detail": "unexpected"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app, ["--config", str(_config(tmp_path)), "usage", "--refresh"]
    )
    assert result.exit_code == 0
    assert called == ["refresh"]
    out = json.loads(result.stdout)
    assert out["total_cost_usd"] == 2.0


def test_help_includes_usage_command() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "usage" in result.stdout


# ── board read / board log CLI tests ─────────────────────────────────────────


def _board_read_handler(entries: list[dict]) -> "httpx.MockTransport":
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/api/board/") and request.method == "GET":
            return httpx.Response(
                200,
                json={"channel": "job:test", "entries": entries},
            )
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, json={"token": "t", "expires_at": "x"})
        return httpx.Response(404, json={"detail": "unexpected"})

    return httpx.MockTransport(handler)


_MIXED_ENTRIES: list[dict[str, Any]] = [
    {
        "id": 1,
        "channel": "job:test",
        "key": "plan",
        "text": "plan text",
        "metadata": {"state": "done"},
        "created_at": "2024-01-01T00:00:00+00:00",
        "author_session_id": "lead",
        "author_label": "Lead Session",
    },
    {
        "id": 2,
        "channel": "job:test",
        "key": None,
        "text": "task 1 done",
        "metadata": {},
        "created_at": "2024-01-02T00:00:00+00:00",
        "author_session_id": "worker-1",
        "author_label": "Worker One",
    },
    {
        "id": 3,
        "channel": "job:test",
        "key": None,
        "text": "task 2 done",
        "metadata": {},
        "created_at": "2024-01-03T00:00:00+00:00",
        "author_session_id": "worker-2",
        "author_label": "Worker Two",
    },
]


def test_board_read_json_splits_cells_and_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(
            transport=_board_read_handler(_MIXED_ENTRIES),
            base_url="http://t",
        )
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        ["--config", str(_config(tmp_path)), "board", "read", "job:test", "--json"],
    )
    assert result.exit_code == 0
    out = json.loads(result.stdout)
    assert out["channel"] == "job:test"
    assert len(out["cells"]) == 1
    assert out["cells"][0]["key"] == "plan"
    assert len(out["log"]) == 2
    assert all(e["key"] is None for e in out["log"])


def test_board_read_default_render_shows_sections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(
            transport=_board_read_handler(_MIXED_ENTRIES),
            base_url="http://t",
        )
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        ["--config", str(_config(tmp_path)), "board", "read", "job:test"],
    )
    assert result.exit_code == 0
    assert "=== Cells" in result.output
    assert "=== Log" in result.output
    assert "plan" in result.output
    assert "task 1 done" in result.output
    assert "task 2 done" in result.output


def test_board_read_key_no_match_writes_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(
            transport=_board_read_handler([]),
            base_url="http://t",
        )
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "board",
            "read",
            "job:test",
            "--key",
            "missing",
        ],
    )
    assert result.exit_code == 0
    assert "no cell 'missing' matched" in result.output


def test_board_log_filters_by_author(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(
            transport=_board_read_handler(_MIXED_ENTRIES),
            base_url="http://t",
        )
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "board",
            "log",
            "job:test",
            "--author",
            "worker-1",
            "--json",
        ],
    )
    assert result.exit_code == 0
    posts = json.loads(result.stdout)
    assert len(posts) == 1
    assert posts[0]["author_session_id"] == "worker-1"


def test_board_log_filters_by_grep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(
            transport=_board_read_handler(_MIXED_ENTRIES),
            base_url="http://t",
        )
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "board",
            "log",
            "job:test",
            "--grep",
            "task 2",
            "--json",
        ],
    )
    assert result.exit_code == 0
    posts = json.loads(result.stdout)
    assert len(posts) == 1
    assert posts[0]["text"] == "task 2 done"


def test_board_log_empty_author_filter_writes_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(
            transport=_board_read_handler(_MIXED_ENTRIES),
            base_url="http://t",
        )
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "board",
            "log",
            "job:test",
            "--author",
            "nobody",
        ],
    )
    assert result.exit_code == 0
    assert "no posts by 'nobody' matched" in result.output


def test_board_clear_keep_last_passes_param(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, json={"token": "t", "expires_at": "x"})
        if request.url.path == "/api/board/job:test/clear" and request.method == "POST":
            state["params"] = dict(request.url.params)
            return httpx.Response(200, json={"channel": "job:test", "cleared": 2})
        return httpx.Response(404, json={"detail": "unexpected"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "board",
            "clear",
            "job:test",
            "--keep-last",
            "5",
        ],
    )
    assert result.exit_code == 0
    assert state["params"].get("keep_last") == "5"


def test_board_help_lists_log_command() -> None:
    result = runner.invoke(app, ["board", "--help"])
    assert result.exit_code == 0
    assert "log" in result.stdout


def _permission_mode_handler(
    posted: list[dict[str, Any]],
    *,
    backend: str,
    supports_inline: bool,
    modes: list[str],
    transport: str | None = None,
    supports_with_restart: bool = False,
    interrupts: bool = False,
    status: str = "idle",
) -> Any:
    transport = transport or backend

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/sessions/s1":
            return httpx.Response(
                200,
                json={
                    "session": {
                        "id": "s1",
                        "backend": backend,
                        "transport": transport,
                        "source": "managed",
                        "status": status,
                        "permission_mode": "default",
                    }
                },
            )
        if path == "/api/backends":
            return httpx.Response(
                200,
                json={
                    "backends": [
                        {
                            "id": backend,
                            "transport_id": transport,
                            "agent_capabilities": {
                                "permission_modes": [{"id": m} for m in modes],
                            },
                            "transport_capabilities": {
                                "supports_set_permission_mode_inline": supports_inline,
                                "supports_set_permission_mode_with_restart": (
                                    supports_with_restart
                                ),
                                "settings_change_interrupts_turn": interrupts,
                            },
                        }
                    ]
                },
            )
        if path == "/api/sessions/s1/launch-settings":
            return httpx.Response(
                200,
                json={
                    "backend": backend,
                    "transport": transport,
                    "supports_launch_settings_with_restart": False,
                    "transport_options": [],
                },
            )
        if path == "/api/sessions/s1/mode":
            posted.append(json.loads(request.content))
            return httpx.Response(
                200, json={"session": {"id": "s1", "permission_mode": "auto"}}
            )
        return httpx.Response(404, json={"detail": f"unexpected {path}"})

    return handler


def _fake_client_factory(handler: Any) -> Any:
    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    return fake_client


def test_set_permission_mode_posts_valid_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    posted: list[dict[str, Any]] = []
    handler = _permission_mode_handler(
        posted, backend="claude_code", supports_inline=True, modes=["default", "auto"]
    )
    monkeypatch.setattr("waypoint.cli.WaypointClient", _fake_client_factory(handler))
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "set-permission-mode",
            "s1",
            "auto",
        ],
    )
    assert result.exit_code == 0
    assert posted == [{"mode": "auto"}]
    assert json.loads(result.stdout)["session"]["permission_mode"] == "auto"


def test_set_permission_mode_rejects_unknown_mode_locally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    posted: list[dict[str, Any]] = []
    handler = _permission_mode_handler(
        posted, backend="claude_code", supports_inline=True, modes=["default", "auto"]
    )
    monkeypatch.setattr("waypoint.cli.WaypointClient", _fake_client_factory(handler))
    result = runner.invoke(
        app,
        ["--config", str(_config(tmp_path)), "sessions", "mode", "s1", "bogus"],
    )
    assert result.exit_code != 0
    assert "unknown permission mode" in error_text(result.output)
    # Validation is local — the server is never asked to set a bad mode.
    assert posted == []


def test_set_permission_mode_rejects_unsupported_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    posted: list[dict[str, Any]] = []
    handler = _permission_mode_handler(
        posted, backend="tmux", supports_inline=False, modes=[]
    )
    monkeypatch.setattr("waypoint.cli.WaypointClient", _fake_client_factory(handler))
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "set-permission-mode",
            "s1",
            "auto",
        ],
    )
    assert result.exit_code != 0
    assert "does not support" in error_text(result.output)
    assert posted == []


def _restart_only_mode_handler(posted: list[dict[str, Any]]) -> Any:
    return _permission_mode_handler(
        posted,
        backend="claude_code",
        transport="claude_tty",
        supports_inline=False,
        supports_with_restart=True,
        interrupts=True,
        modes=["default", "auto"],
    )


def test_set_permission_mode_restart_only_transport_needs_restart_consent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    posted: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "waypoint.cli.WaypointClient",
        _fake_client_factory(_restart_only_mode_handler(posted)),
    )
    result = runner.invoke(
        app, ["--config", str(_config(tmp_path)), "sessions", "mode", "s1", "auto"]
    )
    assert result.exit_code == 4
    assert posted == []


def test_set_permission_mode_restart_only_transport_applies_with_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    posted: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "waypoint.cli.WaypointClient",
        _fake_client_factory(_restart_only_mode_handler(posted)),
    )
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "mode",
            "s1",
            "auto",
            "--restart",
        ],
    )
    assert result.exit_code == 0, result.output
    assert posted == [{"mode": "auto"}]


def test_start_warns_on_unknown_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/backends/codex/models":
            return httpx.Response(
                200,
                json={
                    "backend": "codex",
                    "models": [{"id": "gpt-5"}],
                    "supports_free_text": True,
                },
            )
        if path == "/api/sessions" and request.method == "POST":
            return httpx.Response(200, json={"session": {"id": "new"}})
        return httpx.Response(404, json={"detail": f"unexpected {path}"})

    monkeypatch.setattr("waypoint.cli.WaypointClient", _fake_client_factory(handler))
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "start",
            "--backend",
            "codex",
            "--cwd",
            "/tmp",
            "--model",
            "gpt-5-codex",
        ],
    )
    # Warning, not rejection: the session is still created.
    assert result.exit_code == 0
    assert "is not among" in result.output


@pytest.mark.parametrize(
    ("model", "warned"), [("opus", False), ("opus[1m]", False), ("opus-x", True)]
)
def test_start_accepts_a_models_equivalent_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, model: str, warned: bool
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/backends/claude_code/models":
            return httpx.Response(
                200,
                json={
                    "backend": "claude_code",
                    "models": [{"id": "opus", "equivalent_ids": ["opus[1m]"]}],
                    "supports_free_text": True,
                },
            )
        if path == "/api/sessions" and request.method == "POST":
            return httpx.Response(200, json={"session": {"id": "new"}})
        return httpx.Response(404, json={"detail": f"unexpected {path}"})

    monkeypatch.setattr("waypoint.cli.WaypointClient", _fake_client_factory(handler))
    result = runner.invoke(
        app,
        ["--config", str(_config(tmp_path)), "sessions", "start"]
        + ["--backend", "claude_code", "--cwd", "/tmp", "--model", model],
    )

    assert result.exit_code == 0, result.output
    assert ("is not among" in result.output) is warned


# ── schedule message CLI tests ─────────────────────────────────────────────────


def test_schedule_message_help_lists_commands(tmp_path: Path) -> None:
    result = runner.invoke(app, ["schedule", "message", "--help"])
    assert result.exit_code == 0
    for name in ("list", "create", "send-now", "delete", "clear-history"):
        assert name in result.stdout


def _message_schedule_handler(
    request: httpx.Request,
) -> httpx.Response:
    path = request.url.path
    if path == "/api/message-schedules" and request.method == "GET":
        return httpx.Response(
            200,
            json={
                "message_schedules": [
                    {"id": "ms1", "session_id": "s1", "text": "hello"}
                ]
            },
        )
    if path == "/api/sessions/s1/message-schedules" and request.method == "POST":
        payload = json.loads(request.content)
        return httpx.Response(200, json={"message_schedule": {"id": "ms1", **payload}})
    if path.endswith("/send-now") and request.method == "POST":
        schedule_id = path.split("/")[-2]
        return httpx.Response(
            200,
            json={
                "message_schedule": {"id": schedule_id, "status": "sent"},
                "held": False,
            },
        )
    if path.startswith("/api/message-schedules/") and request.method == "DELETE":
        schedule_id = path.rsplit("/", 1)[-1]
        return httpx.Response(200, json={"message_schedule": {"id": schedule_id}})
    if path == "/api/message-schedules/clear-history" and request.method == "POST":
        return httpx.Response(200, json={"removed": 2})
    return httpx.Response(404, json={"detail": f"unexpected {path}"})


def test_schedule_message_list(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(
            transport=httpx.MockTransport(_message_schedule_handler),
            base_url="http://t",
        )
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        ["--config", str(_config(tmp_path)), "schedule", "message", "list"],
    )
    assert result.exit_code == 0
    out = json.loads(result.stdout)
    assert out["message_schedules"] == [
        {"id": "ms1", "session_id": "s1", "text": "hello"}
    ]


def test_schedule_message_list_with_session_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/message-schedules" and request.method == "GET":
            state["params"] = dict(request.url.params)
            return httpx.Response(
                200, json={"message_schedules": [{"id": "ms1", "session_id": "s1"}]}
            )
        return httpx.Response(404, json={"detail": "unexpected"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "schedule",
            "message",
            "list",
            "--session-id",
            "s1",
        ],
    )
    assert result.exit_code == 0
    assert state["params"]["session_id"] == "s1"


def test_schedule_message_create(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(
            transport=httpx.MockTransport(_message_schedule_handler),
            base_url="http://t",
        )
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "schedule",
            "message",
            "create",
            "s1",
            "hello world",
            "--delay-seconds",
            "30",
        ],
    )
    assert result.exit_code == 0
    out = json.loads(result.stdout)
    assert out["message_schedule"]["id"] == "ms1"
    assert out["message_schedule"]["text"] == "hello world"
    assert out["message_schedule"]["delay_seconds"] == 30


def test_schedule_message_send_now(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(
            transport=httpx.MockTransport(_message_schedule_handler),
            base_url="http://t",
        )
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        ["--config", str(_config(tmp_path)), "schedule", "message", "send-now", "ms1"],
    )
    assert result.exit_code == 0
    out = json.loads(result.stdout)
    assert out == {"message_schedule": {"id": "ms1", "status": "sent"}, "held": False}


def test_schedule_message_create_with_scheduled_at(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(
            transport=httpx.MockTransport(_message_schedule_handler),
            base_url="http://t",
        )
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "schedule",
            "message",
            "create",
            "s1",
            "hello",
            "--scheduled-at",
            "2026-07-01T12:00:00Z",
        ],
    )
    assert result.exit_code == 0
    out = json.loads(result.stdout)
    assert out["message_schedule"]["scheduled_at"] == "2026-07-01T12:00:00Z"


def test_schedule_message_create_no_submit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if (
            request.url.path == "/api/sessions/s1/message-schedules"
            and request.method == "POST"
        ):
            state["body"] = json.loads(request.content)
            return httpx.Response(
                200, json={"message_schedule": {"id": "ms1", **state["body"]}}
            )
        return httpx.Response(404, json={"detail": "unexpected"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "schedule",
            "message",
            "create",
            "s1",
            "hello",
            "--no-submit",
        ],
    )
    assert result.exit_code == 0
    assert state["body"]["submit"] is False


def test_schedule_message_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(
            transport=httpx.MockTransport(_message_schedule_handler),
            base_url="http://t",
        )
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "schedule",
            "message",
            "delete",
            "ms1",
        ],
    )
    assert result.exit_code == 0
    out = json.loads(result.stdout)
    assert out["message_schedule"] == {"id": "ms1"}


def test_schedule_message_clear_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(
            transport=httpx.MockTransport(_message_schedule_handler),
            base_url="http://t",
        )
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "schedule",
            "message",
            "clear-history",
        ],
    )
    assert result.exit_code == 0
    out = json.loads(result.stdout)
    assert out == {"removed": 2}


def test_schedule_message_clear_history_with_session_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if (
            request.url.path == "/api/message-schedules/clear-history"
            and request.method == "POST"
        ):
            state["params"] = dict(request.url.params)
            return httpx.Response(200, json={"removed": 1})
        return httpx.Response(404, json={"detail": "unexpected"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "schedule",
            "message",
            "clear-history",
            "--session-id",
            "s1",
        ],
    )
    assert result.exit_code == 0
    assert state["params"]["session_id"] == "s1"


# ── account-profile launch surfaces ───────────────────────────────────────────


def test_sessions_start_account_profile_sends_request_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/sessions" and request.method == "POST":
            body = json.loads(request.content)
            state["create_body"] = body
            return httpx.Response(200, json={"session": {"id": "new", **body}})
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    monkeypatch.setattr("waypoint.cli.WaypointClient", _fake_client_factory(handler))
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "start",
            "--backend",
            "codex",
            "--cwd",
            "/tmp/repo",
            "--account-profile",
            "work",
        ],
    )
    assert result.exit_code == 0, result.output
    body = state["create_body"]
    assert isinstance(body, dict)
    assert body["account_profile_id"] == "work"


def test_sessions_start_omits_account_profile_when_unset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/sessions" and request.method == "POST":
            body = json.loads(request.content)
            state["create_body"] = body
            return httpx.Response(200, json={"session": {"id": "new", **body}})
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    monkeypatch.setattr("waypoint.cli.WaypointClient", _fake_client_factory(handler))
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "start",
            "--backend",
            "codex",
            "--cwd",
            "/tmp/repo",
        ],
    )
    assert result.exit_code == 0, result.output
    body = state["create_body"]
    assert isinstance(body, dict)
    # Omitted, not sent as null, so the preset/server default still applies.
    assert "account_profile_id" not in body


def test_schedule_create_account_profile_sends_request_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/schedules" and request.method == "POST":
            body = json.loads(request.content)
            state["schedule_body"] = body
            return httpx.Response(200, json={"schedule": {"id": "sc1", **body}})
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    monkeypatch.setattr("waypoint.cli.WaypointClient", _fake_client_factory(handler))
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "schedule",
            "create",
            "--backend",
            "codex",
            "--cwd",
            "/tmp/repo",
            "--delay-seconds",
            "60",
            "--account-profile",
            "work",
        ],
    )
    assert result.exit_code == 0, result.output
    body = state["schedule_body"]
    assert isinstance(body, dict)
    assert body["account_profile_id"] == "work"


def test_presets_create_account_profile_in_spec(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/session-presets" and request.method == "POST":
            body = json.loads(request.content)
            state["preset_body"] = body
            return httpx.Response(200, json={"preset": {"id": "p1", **body}})
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    monkeypatch.setattr("waypoint.cli.WaypointClient", _fake_client_factory(handler))
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "presets",
            "create",
            "--name",
            "work-preset",
            "--backend",
            "codex",
            "--account-profile",
            "work",
        ],
    )
    assert result.exit_code == 0, result.output
    body = state["preset_body"]
    assert isinstance(body, dict)
    assert body["spec"]["account_profile_id"] == "work"


def _capture_preset_writes(
    monkeypatch: pytest.MonkeyPatch, state: dict[str, object]
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/api/session-presets") and request.method in {
            "POST",
            "PATCH",
        }:
            body = json.loads(request.content)
            state["preset_body"] = body
            return httpx.Response(200, json={"preset": {"id": "p1", **body}})
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    monkeypatch.setattr("waypoint.cli.WaypointClient", _fake_client_factory(handler))


def test_presets_create_usage_provider_in_spec(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, object] = {}
    _capture_preset_writes(monkeypatch, state)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "presets",
            "create",
            "--name",
            "lumid-preset",
            "--usage-limit-source",
            "usage_provider",
            "--usage-provider",
            "lumid",
            "--usage-provider-account",
            "hmac:v1:abc",
        ],
    )
    assert result.exit_code == 0, result.output
    body = state["preset_body"]
    assert isinstance(body, dict)
    assert body["spec"]["usage_limit_source"] == "usage_provider"
    assert body["spec"]["usage_provider_id"] == "lumid"
    assert body["spec"]["usage_provider_account_key"] == "hmac:v1:abc"


def test_presets_update_plugin_source_clears_provider_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, object] = {}
    _capture_preset_writes(monkeypatch, state)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "presets",
            "update",
            "p1",
            "--usage-limit-source",
            "plugin",
        ],
    )
    assert result.exit_code == 0, result.output
    body = state["preset_body"]
    assert isinstance(body, dict)
    assert body["spec"] == {
        "usage_limit_source": "plugin",
        "usage_provider_id": None,
        "usage_provider_account_key": None,
    }


def test_presets_update_without_usage_flags_omits_usage_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, object] = {}
    _capture_preset_writes(monkeypatch, state)
    result = runner.invoke(
        app,
        ["--config", str(_config(tmp_path)), "presets", "update", "p1", "--model", "m"],
    )
    assert result.exit_code == 0, result.output
    body = state["preset_body"]
    assert isinstance(body, dict)
    assert body["spec"] == {"model": "m"}


def test_presets_create_rejects_incomplete_usage_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, object] = {}
    _capture_preset_writes(monkeypatch, state)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "presets",
            "create",
            "--name",
            "broken",
            "--usage-limit-source",
            "usage_provider",
            "--usage-provider",
            "lumid",
        ],
    )
    assert result.exit_code != 0
    assert "preset_body" not in state


def test_sessions_import_account_profile_in_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/backends/codex/sessions/import":
            body = json.loads(request.content)
            state["import_body"] = body
            return httpx.Response(200, json={"session": {"id": "new", **body}})
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    monkeypatch.setattr("waypoint.cli.WaypointClient", _fake_client_factory(handler))
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "import",
            "codex",
            "--thread-id",
            "11111111-1111-1111-1111-111111111111",
            "--account-profile",
            "work",
        ],
    )
    assert result.exit_code == 0, result.output
    body = state["import_body"]
    assert isinstance(body, dict)
    assert body["account_profile_id"] == "work"


def _launch_capable_handler(
    state: dict[str, Any],
    *,
    backend: str = "codex",
    transport: str = "codex_app_server",
    account_profile_id: str | None = None,
    status: str = "idle",
    supports_launch: bool = True,
    supports_account_profile: bool = True,
    transport_options: list[dict[str, Any]] | None = None,
    extra_caps: dict[str, Any] | None = None,
    launch_view: dict[str, Any] | None = None,
    session_fields: dict[str, Any] | None = None,
) -> Any:
    """Handler serving the fetch trio + mutation endpoints `sessions settings`
    (and its `set-account`/`mode` shims) drive against a launch-capable session.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/sessions/s1" and request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "session": {
                        "id": "s1",
                        "backend": backend,
                        "transport": transport,
                        "source": "managed",
                        "status": status,
                        "account_profile_id": account_profile_id,
                        "permission_mode": "default",
                        "model": None,
                        "effort": None,
                        "title": "t",
                        "usage_limit_source": "plugin",
                        **(session_fields or {}),
                    }
                },
            )
        if path == "/api/backends":
            return httpx.Response(
                200,
                json={
                    "backends": [
                        {
                            "id": backend,
                            "transport_id": transport,
                            "agent_capabilities": {"permission_modes": []},
                            "transport_capabilities": {**(extra_caps or {})},
                        }
                    ]
                },
            )
        if path == "/api/sessions/s1/launch-settings" and request.method == "GET":
            return httpx.Response(
                200,
                json=launch_view
                or {
                    "backend": backend,
                    "transport": transport,
                    "account_profile_id": account_profile_id,
                    "args": [],
                    "config_overrides": [],
                    "launch_env_keys": [],
                    "protected_launch_env_keys": [],
                    "supports_launch_settings_with_restart": supports_launch,
                    "supports_account_profile_with_restart": supports_account_profile,
                    "transport_options": transport_options or [],
                },
            )
        if path == "/api/sessions/s1/launch-settings" and request.method == "PATCH":
            body = json.loads(request.content)
            state["patch_body"] = body
            # The real API returns a redacted SessionRecord — env values never
            # round-trip back to the client.
            echoed = {
                k: v
                for k, v in body.items()
                if k not in ("env_set", "env_unset", "restart")
            }
            return httpx.Response(
                200,
                json={"session": {"id": "s1", **echoed}},
            )
        if path == "/api/sessions/s1/title":
            state["title_body"] = json.loads(request.content)
            return httpx.Response(200, json={"session": {"id": "s1", "title": "new"}})
        if path == "/api/sessions/s1/model":
            state["model_body"] = json.loads(request.content)
            return httpx.Response(200, json={"session": {"id": "s1", "model": "m"}})
        if path == "/api/sessions/s1/effort":
            state["effort_body"] = json.loads(request.content)
            return httpx.Response(200, json={"session": {"id": "s1", "effort": "high"}})
        if path == "/api/sessions/s1/usage-limit-source":
            state["usage_body"] = json.loads(request.content)
            return httpx.Response(
                200, json={"session": {"id": "s1", "usage_limit_source": "plugin"}}
            )
        return httpx.Response(404, json={"detail": f"unexpected {path}"})

    return handler


def test_sessions_set_account_patches_launch_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, Any] = {}
    monkeypatch.setattr(
        "waypoint.cli.WaypointClient",
        _fake_client_factory(_launch_capable_handler(state)),
    )
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "set-account",
            "s1",
            "work",
            "--restart",
        ],
    )
    assert result.exit_code == 0, result.output
    assert state["patch_body"] == {"restart": True, "account_profile_id": "work"}
    assert json.loads(result.stdout)["session"]["account_profile_id"] == "work"


@pytest.mark.parametrize(
    "usage_flags",
    [
        ["--usage-limit-source", "plugin"],
        [
            "--usage-limit-source",
            "usage_provider",
            "--usage-provider",
            "lumid",
            "--usage-provider-account",
            "acct",
        ],
    ],
    ids=["agent-kept-on-purpose", "provider"],
)
def test_sessions_settings_sends_a_chosen_source_with_the_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, usage_flags: list[str]
) -> None:
    # The session already reads the agent's own numbers, so "plugin" matches it;
    # sent apart or not at all, the new profile's default would replace it.
    state: dict[str, Any] = {}
    monkeypatch.setattr(
        "waypoint.cli.WaypointClient",
        _fake_client_factory(_launch_capable_handler(state)),
    )
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "settings",
            "s1",
            "--account-profile",
            "work",
            *usage_flags,
            "--restart",
        ],
    )
    assert result.exit_code == 0, result.output
    body = state["patch_body"]
    assert body["account_profile_id"] == "work"
    assert body["usage_limit_source"] == usage_flags[1]
    assert "usage_body" not in state


def test_sessions_set_account_without_restart_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, Any] = {}
    monkeypatch.setattr(
        "waypoint.cli.WaypointClient",
        _fake_client_factory(_launch_capable_handler(state)),
    )
    result = runner.invoke(
        app,
        ["--config", str(_config(tmp_path)), "sessions", "set-account", "s1", "work"],
    )
    # A profile switch always restarts, so without --restart it is refused.
    assert result.exit_code == 4
    payload = json.loads(result.stdout)
    assert payload["confirmation_required"] is True
    assert "patch_body" not in state


def test_sessions_set_account_no_restart_flag_is_deprecated_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, Any] = {}
    monkeypatch.setattr(
        "waypoint.cli.WaypointClient",
        _fake_client_factory(_launch_capable_handler(state)),
    )
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "set-account",
            "s1",
            "work",
            "--no-restart",
        ],
    )
    assert result.exit_code == 4
    assert "deprecated" in result.output
    assert "patch_body" not in state


def _settings_invoke(tmp_path: Path, *args: str) -> Any:
    return runner.invoke(
        app,
        ["--config", str(_config(tmp_path)), "sessions", "settings", "s1", *args],
    )


def test_sessions_settings_requires_a_mutation_option(tmp_path: Path) -> None:
    result = _settings_invoke(tmp_path)
    assert result.exit_code == 2
    assert "no settings to change" in error_text(result.output)


@pytest.mark.parametrize(
    "fallback, applied", [("claude-opus-5", ["model"]), (None, [])]
)
def test_sessions_settings_naming_the_chosen_model_switches_back(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fallback: str | None,
    applied: list[str],
) -> None:
    state: dict[str, Any] = {}
    monkeypatch.setattr(
        "waypoint.cli.WaypointClient",
        _fake_client_factory(
            _launch_capable_handler(
                state,
                extra_caps={"supports_set_model_inline": True},
                session_fields={"model": "opus", "fallback_model": fallback},
            )
        ),
    )
    result = _settings_invoke(tmp_path, "--model", "opus")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["applied"] == applied
    assert state.get("model_body") == ({"model": "opus"} if fallback else None)


def test_sessions_settings_title_only_applies_inline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, Any] = {}
    monkeypatch.setattr(
        "waypoint.cli.WaypointClient",
        _fake_client_factory(_launch_capable_handler(state)),
    )
    result = _settings_invoke(tmp_path, "--title", "renamed")
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["applied"] == ["title"]
    assert payload["plan"]["restart_count"] == 0
    assert state["title_body"] == {"title": "renamed"}


def test_sessions_settings_dry_run_never_mutates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, Any] = {}
    monkeypatch.setattr(
        "waypoint.cli.WaypointClient",
        _fake_client_factory(_launch_capable_handler(state)),
    )
    result = _settings_invoke(tmp_path, "--account-profile", "work", "--dry-run")
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["dry_run"] is True
    assert payload["plan"]["restart_count"] == 1
    assert "session" not in payload
    assert "patch_body" not in state


@pytest.mark.parametrize(
    "chosen, noted", [((), True), (("--usage-limit-source", "plugin"), False)]
)
def test_sessions_settings_profile_switch_says_where_the_source_goes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    chosen: tuple[str, ...],
    noted: bool,
) -> None:
    monkeypatch.setattr(
        "waypoint.cli.WaypointClient",
        _fake_client_factory(_launch_capable_handler({})),
    )
    result = _settings_invoke(
        tmp_path, "--account-profile", "work", *chosen, "--dry-run"
    )
    assert result.exit_code == 0, result.output
    warnings = json.loads(result.stdout)["plan"]["warnings"]
    assert any("usage limit source can change" in w for w in warnings) is noted


def test_sessions_settings_restart_required_refused_without_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, Any] = {}
    monkeypatch.setattr(
        "waypoint.cli.WaypointClient",
        _fake_client_factory(_launch_capable_handler(state)),
    )
    result = _settings_invoke(tmp_path, "--account-profile", "work")
    assert result.exit_code == 4
    payload = json.loads(result.stdout)
    assert payload["confirmation_required"] is True
    assert payload["remediation"] == "rerun with --restart"
    assert "session" not in payload
    assert "patch_body" not in state


def test_sessions_settings_batches_restart_scoped_edits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, Any] = {}
    monkeypatch.setattr(
        "waypoint.cli.WaypointClient",
        _fake_client_factory(_launch_capable_handler(state)),
    )
    result = _settings_invoke(
        tmp_path,
        "--account-profile",
        "work",
        "--arg",
        "--foo",
        "--env",
        "SECRET=topsecret",
        "--restart",
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["applied"] == ["launch_settings"]
    # One batched PATCH carries every restart-scoped edit.
    assert state["patch_body"] == {
        "restart": True,
        "account_profile_id": "work",
        "args": ["--foo"],
        "env_set": {"SECRET": "topsecret"},
    }
    # The env VALUE never appears in the emitted JSON (plan/session/applied).
    assert "topsecret" not in result.stdout


def test_sessions_settings_rejects_transport_with_tuning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, Any] = {}
    monkeypatch.setattr(
        "waypoint.cli.WaypointClient",
        _fake_client_factory(_launch_capable_handler(state)),
    )
    result = _settings_invoke(
        tmp_path, "--transport", "tmux", "--model", "m", "--restart"
    )
    assert result.exit_code == 2
    assert "cannot combine --transport" in error_text(result.output)


def test_sessions_settings_rejects_contradictory_model_flags(tmp_path: Path) -> None:
    result = _settings_invoke(tmp_path, "--model", "m", "--clear-model")
    assert result.exit_code == 2
    assert "only one of" in error_text(result.output)


def test_sessions_settings_inline_model_change_no_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, Any] = {}
    handler = _launch_capable_handler(
        state, extra_caps={"supports_set_model_inline": True}
    )
    monkeypatch.setattr("waypoint.cli.WaypointClient", _fake_client_factory(handler))
    result = _settings_invoke(tmp_path, "--model", "gpt-5.4")
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["applied"] == ["model"]
    assert payload["plan"]["restart_count"] == 0
    assert state["model_body"] == {"model": "gpt-5.4"}


def test_sessions_settings_interrupting_pair_model_needs_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, Any] = {}
    handler = _launch_capable_handler(
        state,
        status="running",
        extra_caps={
            "supports_set_model_with_restart": True,
            "settings_change_interrupts_turn": True,
        },
    )
    monkeypatch.setattr("waypoint.cli.WaypointClient", _fake_client_factory(handler))
    refused = _settings_invoke(tmp_path, "--model", "gpt-5.4")
    assert refused.exit_code == 4
    refused_payload = json.loads(refused.stdout)
    assert refused_payload["plan"]["will_interrupt_turn"] is True
    assert "model_body" not in state

    applied = _settings_invoke(tmp_path, "--model", "gpt-5.4", "--restart")
    assert applied.exit_code == 0, applied.output
    assert state["model_body"] == {"model": "gpt-5.4"}


def test_sessions_settings_partial_success_reports_applied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, Any] = {}
    base = _launch_capable_handler(
        state, extra_caps={"supports_set_model_inline": True}
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/sessions/s1/model":
            return httpx.Response(400, json={"detail": "model rejected"})
        return base(request)

    monkeypatch.setattr("waypoint.cli.WaypointClient", _fake_client_factory(handler))
    result = _settings_invoke(tmp_path, "--title", "renamed", "--model", "bad")
    # Title succeeded, model failed; earlier success is preserved, no rollback.
    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["applied"] == ["title"]
    assert "error" in payload
    assert state["title_body"] == {"title": "renamed"}


def test_sessions_settings_rejects_attached_tmux_launch_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, Any] = {}
    handler = _launch_capable_handler(
        state,
        supports_launch=False,
        launch_view={
            "backend": "codex",
            "transport": "tmux",
            "supports_launch_settings_with_restart": False,
            "transport_options": [],
        },
    )

    def attached(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/sessions/s1" and request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "session": {
                        "id": "s1",
                        "backend": "codex",
                        "transport": "tmux",
                        "source": "attached_tmux",
                        "status": "idle",
                        "account_profile_id": None,
                        "title": "t",
                    }
                },
            )
        return handler(request)

    monkeypatch.setattr("waypoint.cli.WaypointClient", _fake_client_factory(attached))
    result = _settings_invoke(tmp_path, "--arg", "--foo", "--restart")
    assert result.exit_code == 2
    assert "attached tmux" in error_text(result.output)


def test_sessions_settings_rejects_assistant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/sessions/s1" and request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "session": {
                        "id": "s1",
                        "backend": "claude_code",
                        "transport": "claude_code",
                        "source": "assistant",
                        "status": "idle",
                        "title": "t",
                    }
                },
            )
        if request.url.path == "/api/backends":
            return httpx.Response(200, json={"backends": []})
        if request.url.path == "/api/sessions/s1/launch-settings":
            return httpx.Response(200, json={"transport_options": []})
        return httpx.Response(404, json={"detail": "x"})

    monkeypatch.setattr("waypoint.cli.WaypointClient", _fake_client_factory(handler))
    result = _settings_invoke(tmp_path, "--title", "x")
    assert result.exit_code == 2
    assert "personal assistant" in error_text(result.output)


def test_sessions_launch_settings_emits_get(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if (
            request.url.path == "/api/sessions/s1/launch-settings"
            and request.method == "GET"
        ):
            return httpx.Response(
                200,
                json={
                    "backend": "codex",
                    "transport": "codex_app_server",
                    "account_profile_id": "work",
                    "launch_env_keys": ["CODEX_HOME"],
                },
            )
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    monkeypatch.setattr("waypoint.cli.WaypointClient", _fake_client_factory(handler))
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "sessions",
            "launch-settings",
            "s1",
        ],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["account_profile_id"] == "work"
    assert payload["launch_env_keys"] == ["CODEX_HOME"]


def test_accounts_list_from_backends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/backends":
            return httpx.Response(
                200,
                json={
                    "backends": [
                        {
                            "id": "codex",
                            "account_profiles": [
                                {
                                    "id": "work",
                                    "label": "Work",
                                    "config_dir_key": "CODEX_HOME",
                                }
                            ],
                        },
                        {"id": "opencode", "account_profiles": []},
                    ]
                },
            )
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    monkeypatch.setattr("waypoint.cli.WaypointClient", _fake_client_factory(handler))
    result = runner.invoke(
        app,
        ["--config", str(_config(tmp_path)), "accounts", "list"],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    # Backends without profiles are dropped.
    assert payload == {
        "accounts": [
            {
                "backend": "codex",
                "profiles": [
                    {"id": "work", "label": "Work", "config_dir_key": "CODEX_HOME"}
                ],
            }
        ]
    }


def test_accounts_list_filter_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/backends":
            return httpx.Response(
                200,
                json={
                    "backends": [
                        {
                            "id": "codex",
                            "account_profiles": [
                                {
                                    "id": "work",
                                    "label": "W",
                                    "config_dir_key": "CODEX_HOME",
                                }
                            ],
                        },
                        {
                            "id": "claude_code",
                            "account_profiles": [
                                {
                                    "id": "personal",
                                    "label": "P",
                                    "config_dir_key": "CLAUDE_CONFIG_DIR",
                                }
                            ],
                        },
                    ]
                },
            )
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    monkeypatch.setattr("waypoint.cli.WaypointClient", _fake_client_factory(handler))
    result = runner.invoke(
        app,
        ["--config", str(_config(tmp_path)), "accounts", "list", "--backend", "codex"],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert [a["backend"] for a in payload["accounts"]] == ["codex"]


def test_accounts_list_launch_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/me":
            return httpx.Response(
                200,
                json={
                    "launch_targets": [
                        {
                            "id": "ssh-box",
                            "account_profiles_by_backend": {
                                "codex": [
                                    {
                                        "id": "work",
                                        "label": "Work",
                                        "config_dir_key": "CODEX_HOME",
                                    }
                                ]
                            },
                        }
                    ]
                },
            )
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    monkeypatch.setattr("waypoint.cli.WaypointClient", _fake_client_factory(handler))
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "accounts",
            "list",
            "--launch-target-id",
            "ssh-box",
        ],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["accounts"] == [
        {
            "backend": "codex",
            "profiles": [
                {"id": "work", "label": "Work", "config_dir_key": "CODEX_HOME"}
            ],
        }
    ]


def test_accounts_list_unknown_launch_target_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/me":
            return httpx.Response(200, json={"launch_targets": []})
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    monkeypatch.setattr("waypoint.cli.WaypointClient", _fake_client_factory(handler))
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "accounts",
            "list",
            "--launch-target-id",
            "nope",
        ],
    )
    assert result.exit_code != 0
    assert "unknown launch target" in result.output


# ── maintenance rebuild-telemetry ────────────────────────────────────────────


def _seed_telemetry_source(db_path: Path) -> None:
    """Seed one session + a user-input event so a backfill derives real facts."""
    storage = Storage(db_path)
    try:
        now = datetime.now(UTC)
        storage.create_session(
            SessionRecord(
                id="s1",
                backend="codex",
                source=SessionSource.MANAGED,
                transport="tmux",
                title="t",
                cwd="/home/user/projects/waypoint",
                repo_name="/home/user/projects/waypoint",
                status=SessionStatus.IDLE,
                created_at=now,
                updated_at=now,
                last_event_at=now,
                raw_log_path="/tmp/raw.log",
                structured_log_path="/tmp/events.jsonl",
                resolved_model="gpt-5-codex",
                spawner_session_id=None,
                tags={},
            )
        )
        storage.append_event(
            EventRecord(
                session_id="s1",
                ts=now,
                kind=EventKind.USER_INPUT,
                text="hello",
                sequence=1,
            )
        )
    finally:
        storage.close()


def _mark_backfilled(db_path: Path) -> None:
    storage = Storage(db_path)
    try:
        asyncio.run(TelemetryIngester(storage).backfill())
    finally:
        storage.close()


def _fact_count(db_path: Path) -> int:
    storage = Storage(db_path)
    try:
        return storage.connection.execute(
            "SELECT COUNT(*) AS n FROM telemetry_facts"
        ).fetchone()["n"]
    finally:
        storage.close()


@pytest.fixture(autouse=True)
def _stub_probes(monkeypatch: pytest.MonkeyPatch) -> None:
    # Default to "no live backend" so tests exercise the command body; the two
    # refusal tests override these explicitly.
    monkeypatch.setattr("waypoint.cli._backend_reachable", lambda _s: False)
    monkeypatch.setattr("waypoint.cli._database_write_locked", lambda _s: False)


def test_rebuild_telemetry_initial_import_needs_no_force(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    db_path = _settings_from_arg(str(cfg)).database_path
    _seed_telemetry_source(db_path)

    result = runner.invoke(
        app, ["--config", str(cfg), "maintenance", "rebuild-telemetry"]
    )

    assert result.exit_code == 0, result.output
    assert _fact_count(db_path) > 0
    summary = json.loads(result.output)
    assert summary["telemetry_facts"] > 0
    assert summary["backfill_through"] is not None


def test_rebuild_telemetry_refuses_when_done_without_force(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    db_path = _settings_from_arg(str(cfg)).database_path
    _seed_telemetry_source(db_path)
    _mark_backfilled(db_path)

    result = runner.invoke(
        app, ["--config", str(cfg), "maintenance", "rebuild-telemetry"]
    )

    assert result.exit_code == 1
    assert "--force" in result.output


def test_rebuild_telemetry_force_yes_re_derives(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    db_path = _settings_from_arg(str(cfg)).database_path
    _seed_telemetry_source(db_path)
    _mark_backfilled(db_path)

    storage = Storage(db_path)
    try:
        storage.connection.execute("DELETE FROM telemetry_facts")
        storage.connection.commit()
    finally:
        storage.close()
    assert _fact_count(db_path) == 0

    result = runner.invoke(
        app,
        ["--config", str(cfg), "maintenance", "rebuild-telemetry", "--force", "--yes"],
    )

    assert result.exit_code == 0, result.output
    assert _fact_count(db_path) > 0


def test_rebuild_telemetry_refuses_when_backend_reachable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _config(tmp_path)
    db_path = _settings_from_arg(str(cfg)).database_path
    _seed_telemetry_source(db_path)
    monkeypatch.setattr("waypoint.cli._backend_reachable", lambda _s: True)

    result = runner.invoke(
        app,
        ["--config", str(cfg), "maintenance", "rebuild-telemetry", "--force", "--yes"],
    )

    assert result.exit_code == 1
    assert "Stop it first" in result.output


def test_rebuild_telemetry_refuses_when_database_write_locked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _config(tmp_path)
    db_path = _settings_from_arg(str(cfg)).database_path
    _seed_telemetry_source(db_path)
    # Real lock probe against a sibling connection holding an open write txn.
    monkeypatch.setattr("waypoint.cli._database_write_locked", _database_write_locked)

    holder = sqlite3.connect(str(db_path))
    try:
        holder.execute("BEGIN IMMEDIATE")
        result = runner.invoke(
            app,
            [
                "--config",
                str(cfg),
                "maintenance",
                "rebuild-telemetry",
                "--force",
                "--yes",
            ],
        )
    finally:
        holder.rollback()
        holder.close()

    assert result.exit_code == 1
    assert "Stop it first" in result.output


def test_maintenance_stats_reports_backfill_state(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    db_path = _settings_from_arg(str(cfg)).database_path
    _seed_telemetry_source(db_path)

    before = json.loads(
        runner.invoke(app, ["--config", str(cfg), "maintenance", "stats"]).output
    )
    assert before["telemetry_backfill"] == {"done": False, "through": None}

    _mark_backfilled(db_path)

    after = json.loads(
        runner.invoke(app, ["--config", str(cfg), "maintenance", "stats"]).output
    )
    assert after["telemetry_backfill"]["done"] is True
    assert after["telemetry_backfill"]["through"] is not None


def test_rebuild_telemetry_real_lock_probe_passes_when_unlocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _config(tmp_path)
    db_path = _settings_from_arg(str(cfg)).database_path
    _seed_telemetry_source(db_path)
    # Exercise the real _database_write_locked against an unlocked DB; keep the
    # network probe stubbed so the test never depends on a live host backend.
    monkeypatch.setattr("waypoint.cli._database_write_locked", _database_write_locked)

    result = runner.invoke(
        app, ["--config", str(cfg), "maintenance", "rebuild-telemetry"]
    )

    assert result.exit_code == 0, result.output
    assert _fact_count(db_path) > 0


def test_rebuild_telemetry_confirm_prompt_proceeds_on_yes(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    db_path = _settings_from_arg(str(cfg)).database_path
    _seed_telemetry_source(db_path)
    _mark_backfilled(db_path)

    storage = Storage(db_path)
    try:
        storage.connection.execute("DELETE FROM telemetry_facts")
        storage.connection.commit()
    finally:
        storage.close()

    result = runner.invoke(
        app,
        ["--config", str(cfg), "maintenance", "rebuild-telemetry", "--force"],
        input="y\n",
    )

    assert result.exit_code == 0, result.output
    assert _fact_count(db_path) > 0


def test_rebuild_telemetry_confirm_prompt_aborts_on_no(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    db_path = _settings_from_arg(str(cfg)).database_path
    _seed_telemetry_source(db_path)
    _mark_backfilled(db_path)

    storage = Storage(db_path)
    try:
        storage.connection.execute("DELETE FROM telemetry_facts")
        storage.connection.commit()
    finally:
        storage.close()

    result = runner.invoke(
        app,
        ["--config", str(cfg), "maintenance", "rebuild-telemetry", "--force"],
        input="n\n",
    )

    assert result.exit_code != 0
    assert _fact_count(db_path) == 0


def _inbox_attach_client(
    captured: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Wire ``waypoint.cli.WaypointClient`` to a mock transport that records the
    attachment upload and the inbox post body."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/attachments") and request.method == "POST":
            captured.setdefault("uploads", []).append(request.url.path)
            return httpx.Response(200, json={"id": "a" * 32, "filename": "rfc.md"})
        if request.url.path == "/api/inbox" and request.method == "POST":
            captured["post_body"] = json.loads(request.content)
            return httpx.Response(200, json={"item": {"id": "item-1", "blocks": []}})
        return httpx.Response(404, json={"detail": f"unexpected {request.url.path}"})

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)


def test_inbox_post_attach_uploads_and_splices_before_interactive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec_file = tmp_path / "rfc.md"
    spec_file.write_text("# spec", encoding="utf-8")
    body = {
        "subject": "chan: title — spec review",
        "blocks": [
            {"type": "markdown", "text": "summary"},
            {
                "type": "approval",
                "prompt": "Approve?",
                "options": ["approve", "reject"],
                "required": True,
            },
        ],
    }
    body_file = tmp_path / "body.json"
    body_file.write_text(json.dumps(body), encoding="utf-8")

    captured: dict[str, Any] = {}
    _inbox_attach_client(captured, monkeypatch)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "inbox",
            "post",
            "--json",
            str(body_file),
            "--from-session-id",
            "sess-x",
            "--attach",
            str(spec_file),
        ],
    )
    assert result.exit_code == 0, result.stdout
    assert captured["uploads"] == ["/api/sessions/sess-x/attachments"]
    posted = captured["post_body"]
    assert posted["from_session_id"] == "sess-x"
    types = [block["type"] for block in posted["blocks"]]
    # Attachment spliced immediately before the first interactive (approval) block.
    assert types == ["markdown", "attachment", "approval"]
    ref = posted["blocks"][1]["ref"]
    assert ref == {"session_id": "sess-x", "attachment_id": "a" * 32}


def test_inbox_post_attach_appends_when_non_interactive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec_file = tmp_path / "rfc.md"
    spec_file.write_text("# spec", encoding="utf-8")
    body_file = tmp_path / "body.json"
    body_file.write_text(
        json.dumps({"subject": "s", "blocks": [{"type": "markdown", "text": "fyi"}]}),
        encoding="utf-8",
    )
    captured: dict[str, Any] = {}
    _inbox_attach_client(captured, monkeypatch)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "inbox",
            "post",
            "--json",
            str(body_file),
            "--from-session-id",
            "sess-x",
            "--attach",
            str(spec_file),
        ],
    )
    assert result.exit_code == 0, result.stdout
    types = [block["type"] for block in captured["post_body"]["blocks"]]
    assert types == ["markdown", "attachment"]


def test_inbox_post_attach_requires_sender(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("WAYPOINT_SESSION_ID", raising=False)
    spec_file = tmp_path / "rfc.md"
    spec_file.write_text("# spec", encoding="utf-8")
    body_file = tmp_path / "body.json"
    body_file.write_text(json.dumps({"subject": "s", "blocks": []}), encoding="utf-8")
    captured: dict[str, Any] = {}
    _inbox_attach_client(captured, monkeypatch)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "inbox",
            "post",
            "--json",
            str(body_file),
            "--attach",
            str(spec_file),
        ],
    )
    assert result.exit_code != 0
    assert "sender session" in result.output
    assert "uploads" not in captured  # failed before any upload/post


def test_inbox_post_attach_missing_file_fails_before_upload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body_file = tmp_path / "body.json"
    body_file.write_text(json.dumps({"subject": "s", "blocks": []}), encoding="utf-8")
    captured: dict[str, Any] = {}
    _inbox_attach_client(captured, monkeypatch)
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "inbox",
            "post",
            "--json",
            str(body_file),
            "--from-session-id",
            "sess-x",
            "--attach",
            str(tmp_path / "does-not-exist.md"),
        ],
    )
    assert result.exit_code != 0
    assert "not a readable file" in result.output
    assert "uploads" not in captured


_TTY_CAPS = {
    "supports_set_model_with_restart": True,
    "supports_set_effort_with_restart": True,
    "supports_set_permission_mode_with_restart": True,
    "settings_change_interrupts_turn": True,
}


def _switch_back_handler(
    state: dict[str, Any],
    *,
    status: str = "idle",
    in_place: bool = True,
    refuses: bool = False,
) -> Any:
    base = _launch_capable_handler(
        state,
        backend="claude_code",
        transport="claude_tty",
        status=status,
        extra_caps={**_TTY_CAPS, "supports_switch_back_in_place": in_place},
        session_fields={"model": "opus", "fallback_model": "claude-opus-5"},
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if refuses and request.url.path == "/api/sessions/s1/model":
            state["model_body"] = json.loads(request.content)
            return httpx.Response(409, json={"detail": "restart-required"})
        if request.url.path == "/api/sessions/s1/mode":
            return httpx.Response(200, json={"session": {"id": "s1"}})
        return base(request)

    return handler


def _switch_back(
    monkeypatch: pytest.MonkeyPatch, handler: Any, tmp_path: Path, *args: str
) -> Any:
    monkeypatch.setattr("waypoint.cli.WaypointClient", _fake_client_factory(handler))
    return _settings_invoke(tmp_path, "--model", "opus", *args)


def test_sessions_settings_switches_back_without_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, Any] = {}

    result = _switch_back(monkeypatch, _switch_back_handler(state), tmp_path)

    assert result.exit_code == 0, result.output
    assert state["model_body"] == {"model": "opus", "allow_restart": False}
    assert json.loads(result.stdout)["plan"]["restart_count"] == 0
    assert json.loads(result.stdout)["plan"]["warnings"] == []


def test_sessions_settings_asks_when_the_switch_back_needs_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, Any] = {}
    handler = _switch_back_handler(state, refuses=True)

    refused = _switch_back(monkeypatch, handler, tmp_path)

    assert refused.exit_code == 4, refused.output
    payload = json.loads(refused.stdout)
    assert payload["remediation"] == "rerun with --restart"
    assert payload["plan"]["restart_count"] == 1
    assert payload["applied"] == []


def test_sessions_settings_another_conflict_is_not_a_consent_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = _switch_back_handler({})

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/sessions/s1/model":
            return httpx.Response(409, json={"detail": "session is not running"})
        return base(request)

    result = _switch_back(monkeypatch, handler, tmp_path)

    assert result.exit_code == 1, result.output
    assert "session is not running" in json.loads(result.stdout)["error"]


def test_sessions_settings_restart_allows_the_switch_back_to_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, Any] = {}

    result = _switch_back(
        monkeypatch, _switch_back_handler(state), tmp_path, "--restart"
    )

    assert result.exit_code == 0, result.output
    # The server's default allows the restart.
    assert state["model_body"] == {"model": "opus"}


def test_sessions_settings_does_not_switch_back_over_a_running_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, Any] = {}

    result = _switch_back(
        monkeypatch, _switch_back_handler(state, status="running"), tmp_path
    )

    assert result.exit_code == 4, result.output
    assert json.loads(result.stdout)["plan"]["will_interrupt_turn"] is True
    assert "model_body" not in state


@pytest.mark.parametrize(
    "change, covering",
    [
        (("--effort", "high"), "effort"),
        (("--permission-mode", "plan"), "permission_mode"),
        (("--arg", "--foo"), "launch_settings"),
    ],
)
def test_sessions_settings_another_restart_covers_the_switch_back(
    change: tuple[str, str],
    covering: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state: dict[str, Any] = {}

    result = _switch_back(
        monkeypatch, _switch_back_handler(state), tmp_path, *change, "--restart"
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["plan"]["restart_count"] == 1
    # Listed once the restart that switches back has been made.
    assert payload["applied"] == [covering, "model"]
    assert "model_body" not in state


def test_sessions_settings_lists_no_model_where_the_covering_restart_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, Any] = {}
    base = _switch_back_handler(state)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/sessions/s1/effort":
            return httpx.Response(500, json={"detail": "no pane"})
        return base(request)

    result = _switch_back(
        monkeypatch, handler, tmp_path, "--effort", "high", "--restart"
    )

    assert result.exit_code == 1, result.output
    assert json.loads(result.stdout)["applied"] == []


def test_sessions_settings_switches_back_beside_a_change_that_keeps_the_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, Any] = {}
    base = _launch_capable_handler(
        state,
        backend="claude_code",
        transport="claude_tty",
        status="idle",
        extra_caps={
            "supports_set_model_with_restart": True,
            "supports_switch_back_in_place": True,
            # Effort applies to the running process.
            "supports_set_effort_inline": True,
        },
        session_fields={"model": "opus", "fallback_model": "claude-opus-5"},
    )

    result = _switch_back(monkeypatch, base, tmp_path, "--effort", "high")

    assert result.exit_code == 0, result.output
    assert state["model_body"] == {"model": "opus", "allow_restart": False}
    assert json.loads(result.stdout)["applied"] == ["model", "effort"]


def test_sessions_settings_without_in_place_switch_back_needs_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, Any] = {}
    handler = _switch_back_handler(state, in_place=False)

    refused = _switch_back(monkeypatch, handler, tmp_path)
    assert refused.exit_code == 4, refused.output

    applied = _switch_back(monkeypatch, handler, tmp_path, "--restart")
    assert applied.exit_code == 0, applied.output
    assert state["model_body"] == {"model": "opus"}
