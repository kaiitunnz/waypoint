"""Commands that default to the caller's own session find it in any agent's shell."""

import json
from pathlib import Path
from typing import Any, get_args, get_type_hints

import httpx
import pytest
import typer
from typer.testing import CliRunner

from waypoint.cli import app
from waypoint.client import WaypointClient
from waypoint.settings import Settings

_SHELL = {"OPENCODE_SESSION_ID": "ses_root"}


class _Server:
    def __init__(self) -> None:
        self.requests: list[tuple[str, str, dict[str, str], Any]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        path = request.url.path
        self.requests.append((request.method, path, dict(request.url.params), body))
        if path == "/api/backends/opencode/shell-sessions/ses_root":
            return httpx.Response(200, json={"session_id": "mine"})
        return httpx.Response(
            200,
            json={"session": {"id": "t1"}, "sessions": [], "watches": [], "entry": {}},
        )


def _run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *args: str,
    env: dict[str, str],
) -> _Server:
    server = _Server()

    def client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(
            transport=httpx.MockTransport(server.handler), base_url="http://t"
        )
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", client)
    monkeypatch.delenv("OPENCODE_SESSION_ID", raising=False)
    config = tmp_path / "waypoint.yaml"
    config.write_text(f"data_dir: {tmp_path / 'data'}\n")
    result = CliRunner().invoke(app, ["--config", str(config), *args], env=env)
    assert result.exit_code == 0, result.output
    return server


@pytest.mark.parametrize(
    ("args", "sent"),
    [
        (("sessions", "send", "t1", "hi"), ("body", "sender_session_id")),
        (("board", "post", "topic:x", "hi"), ("body", "author_session_id")),
        (("sessions", "list", "--mine"), ("query", "spawned_by")),
        (("sessions", "watch", "status"), ("query", "lead")),
    ],
)
def test_a_command_takes_an_opencode_shell_s_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    args: tuple[str, ...],
    sent: tuple[str, str],
) -> None:
    server = _run(tmp_path, monkeypatch, *args, env=_SHELL)

    _, _, query, body = server.requests[-1]
    where, name = sent
    assert (query if where == "query" else body)[name] == "mine"


def test_self_compact_compacts_an_opencode_shell_s_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _run(
        tmp_path,
        monkeypatch,
        *("sessions", "watch", "self-compact", "--grounding", "proceed"),
        env=_SHELL,
    )

    assert server.requests[-1][1] == "/api/sessions/mine/context-watch/compact"


def test_a_session_given_by_hand_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _run(
        tmp_path,
        monkeypatch,
        *("sessions", "send", "t1", "hi", "--sender-session-id", "other"),
        env=_SHELL,
    )

    assert server.requests[-1][3]["sender_session_id"] == "other"


def test_a_person_s_shell_asks_nothing_more(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _run(tmp_path, monkeypatch, "sessions", "send", "t1", "hi", env={})

    ((_, path, _, body),) = server.requests
    assert path == "/api/sessions/t1/input"
    assert "sender_session_id" not in body


def _commands(group: typer.Typer) -> list[Any]:
    found = [command.callback for command in group.registered_commands]
    for child in group.registered_groups:
        assert child.typer_instance is not None
        found += _commands(child.typer_instance)
    return found


def test_every_session_option_reads_an_opencode_shell_too() -> None:
    plain = [
        f"{command.__name__}: {name}"
        for command in _commands(app)
        for name, hint in get_type_hints(command, include_extras=True).items()
        for option in get_args(hint)[1:]
        if getattr(option, "envvar", None) == "WAYPOINT_SESSION_ID"
        and option.callback is None
    ]
    assert plain == []
