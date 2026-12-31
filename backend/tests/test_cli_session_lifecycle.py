import json
import re
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from waypoint.cli import app
from waypoint.client import WaypointClient
from waypoint.events import FORK_FAILED_METHOD, FORK_SUMMARY_METHOD
from waypoint.settings import Settings

runner = CliRunner()

type Route = tuple[str, str]


def _server(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    routes: dict[Route, tuple[int, Any]],
) -> tuple[list[str], list[dict[str, Any]]]:
    """Point the CLI at a mock server; returns ``(cli_prefix, calls)``."""
    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(
            {
                "route": (request.method, request.url.path),
                "params": list(request.url.params.multi_items()),
                "body": json.loads(request.content) if request.content else None,
            }
        )
        key = (request.method, request.url.path)
        if key not in routes:
            return httpx.Response(404, json={"detail": f"unexpected {key}"})
        code, payload = routes[key]
        if payload is None:
            return httpx.Response(code)
        return httpx.Response(code, json=payload)

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    cfg = tmp_path / "waypoint.yaml"
    cfg.write_text(f"data_dir: {tmp_path / 'data'}\n", encoding="utf-8")
    return ["--config", str(cfg)], calls


def _routes(calls: list[dict[str, Any]]) -> list[Route]:
    return [call["route"] for call in calls]


@pytest.mark.parametrize("action", ["fork", "clone"])
def test_derive_sends_overrides_and_follow_up_as_spawner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    monkeypatch.setenv("WAYPOINT_SESSION_ID", "lead")
    prefix, calls = _server(
        tmp_path,
        monkeypatch,
        {
            ("POST", f"/api/sessions/src/{action}"): (200, {"session": {"id": "new"}}),
            ("POST", "/api/sessions/new/input"): (
                200,
                {"session": {"id": "new", "status": "running"}},
            ),
        },
    )
    result = runner.invoke(
        app,
        [
            *prefix,
            "sessions",
            action,
            "src",
            "carry on",
            "--title",
            "child",
            "--tag",
            "role=worker",
        ],
    )
    assert result.exit_code == 0, result.output
    assert calls[0]["body"] == {
        "spawner_session_id": "lead",
        "title": "child",
        "tags": {"role": "worker"},
    }
    assert calls[1]["body"]["text"] == "carry on"
    assert calls[1]["body"]["sender_session_id"] == "lead"
    assert json.loads(result.output) == {"session": {"id": "new", "status": "running"}}


def test_fork_without_message_or_spawner_sends_empty_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prefix, calls = _server(
        tmp_path,
        monkeypatch,
        {("POST", "/api/sessions/src/fork"): (200, {"session": {"id": "new"}})},
    )
    result = runner.invoke(app, [*prefix, "sessions", "fork", "src"])
    assert result.exit_code == 0, result.output
    assert _routes(calls) == [("POST", "/api/sessions/src/fork")]
    assert calls[0]["body"] == {}


def test_fork_follow_up_held_exits_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYPOINT_SESSION_ID", "lead")
    prefix, _ = _server(
        tmp_path,
        monkeypatch,
        {
            ("POST", "/api/sessions/src/fork"): (200, {"session": {"id": "new"}}),
            ("POST", "/api/sessions/new/input"): (
                200,
                {"session": {"id": "new"}, "held_message": {"id": "h1"}},
            ),
        },
    )
    result = runner.invoke(app, [*prefix, "sessions", "fork", "src", "hi"])
    assert result.exit_code == 0, result.output
    session = json.loads(result.output)["session"]
    assert session["send"] == "held"
    assert session["held_message_id"] == "h1"


def test_fork_follow_up_failure_keeps_new_session_and_exits_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prefix, _ = _server(
        tmp_path,
        monkeypatch,
        {
            ("POST", "/api/sessions/src/fork"): (200, {"session": {"id": "new"}}),
            ("POST", "/api/sessions/new/input"): (409, {"detail": "starting"}),
        },
    )
    result = runner.invoke(app, [*prefix, "sessions", "fork", "src", "hi"])
    assert result.exit_code == 1
    payload = json.loads(result.output)
    assert payload["session"] == {"id": "new", "send": "failed"}
    assert "409" in payload["error"]


@pytest.mark.parametrize("command", ["reattach", "resume"])
def test_revive_commands_post_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    prefix, calls = _server(
        tmp_path,
        monkeypatch,
        {("POST", f"/api/sessions/s1/{command}"): (200, {"session": {"id": "s1"}})},
    )
    result = runner.invoke(app, [*prefix, "sessions", command, "s1"])
    assert result.exit_code == 0, result.output
    assert _routes(calls) == [("POST", f"/api/sessions/s1/{command}")]


def test_history_passes_query_and_paging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = {"sessions": [{"id": "old"}], "has_more": True, "cursor": "c2", "total": 3}
    prefix, calls = _server(
        tmp_path, monkeypatch, {("GET", "/api/sessions/history"): (200, page)}
    )
    result = runner.invoke(
        app,
        [
            *prefix,
            "sessions",
            "history",
            "repo:waypoint",
            "--cursor",
            "c1",
            "--limit",
            "1",
            "--exclude-source",
            "assistant",
        ],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == page
    assert calls[0]["params"] == [
        ("q", "repo:waypoint"),
        ("limit", "1"),
        ("cursor", "c1"),
        ("exclude_source", "assistant"),
    ]


def test_approve_plan_sends_decision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prefix, calls = _server(
        tmp_path,
        monkeypatch,
        {("POST", "/api/sessions/s1/approve-plan"): (200, {"session": {"id": "s1"}})},
    )
    result = runner.invoke(
        app,
        [
            *prefix,
            "sessions",
            "approve-plan",
            "s1",
            "--plan-item-id",
            "p1",
            "--decision",
            "acceptForSession",
        ],
    )
    assert result.exit_code == 0, result.output
    assert calls[0]["body"] == {
        "plan_item_id": "p1",
        "decision": "acceptForSession",
        "text": None,
    }


def test_approve_plan_rejects_unknown_decision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prefix, calls = _server(tmp_path, monkeypatch, {})
    result = runner.invoke(
        app,
        [
            *prefix,
            "sessions",
            "approve-plan",
            "s1",
            "--plan-item-id",
            "p1",
            "--decision",
            "yes",
        ],
    )
    assert result.exit_code == 2
    assert calls == []


@pytest.mark.parametrize(
    ("args", "body"),
    [([], {"tool_use_id": None}), (["--tool-use-id", "tu9"], {"tool_use_id": "tu9"})],
)
def test_cancel_question_sends_optional_tool_use_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: list[str], body: Any
) -> None:
    prefix, calls = _server(
        tmp_path,
        monkeypatch,
        {
            ("POST", "/api/sessions/s1/cancel-question"): (
                200,
                {"session": {"id": "s1"}},
            )
        },
    )
    result = runner.invoke(app, [*prefix, "sessions", "cancel-question", "s1", *args])
    assert result.exit_code == 0, result.output
    assert calls[0]["body"] == body


def test_held_list_prints_messages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prefix, _ = _server(
        tmp_path,
        monkeypatch,
        {
            ("GET", "/api/sessions/s1/held-messages"): (
                200,
                {"session_id": "s1", "held_messages": [{"id": "h1"}]},
            )
        },
    )
    result = runner.invoke(app, [*prefix, "sessions", "held", "list", "s1"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {"held_messages": [{"id": "h1"}]}


@pytest.mark.parametrize(
    ("args", "route", "output"),
    [
        (["release", "h1"], ("POST", "/api/held-messages/h1/release"), None),
        (
            ["release-all", "s1"],
            ("POST", "/api/sessions/s1/held-messages/release"),
            None,
        ),
        (["cancel", "h1"], ("DELETE", "/api/held-messages/h1"), {"cancelled": "h1"}),
        (
            ["cancel-all", "s1"],
            ("DELETE", "/api/sessions/s1/held-messages"),
            {"session_id": "s1", "cancelled": "all"},
        ),
    ],
)
def test_held_commands_hit_their_routes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    args: list[str],
    route: Route,
    output: dict[str, Any] | None,
) -> None:
    response = (204, None) if output else (200, {"session": {"id": "s1"}})
    prefix, calls = _server(tmp_path, monkeypatch, {route: response})
    result = runner.invoke(app, [*prefix, "sessions", "held", *args])
    assert result.exit_code == 0, result.output
    assert _routes(calls) == [route]
    if output:
        assert json.loads(result.output) == output


def test_attach_tmux_posts_target_and_stamps_spawner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYPOINT_SESSION_ID", "lead")
    prefix, calls = _server(
        tmp_path,
        monkeypatch,
        {("POST", "/api/sessions/attach-tmux"): (200, {"session": {"id": "att"}})},
    )
    result = runner.invoke(
        app,
        [
            *prefix,
            "sessions",
            "attach-tmux",
            "--tmux",
            "work:1.0",
            "--backend-hint",
            "codex",
            "--title",
            "Pane",
        ],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {"session": {"id": "att"}}
    assert calls[0]["body"] == {
        "tmux_target": "work:1.0",
        "backend_hint": "codex",
        "title": "Pane",
        "spawner_session_id": "lead",
    }


def test_attach_tmux_omits_unset_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prefix, calls = _server(
        tmp_path,
        monkeypatch,
        {("POST", "/api/sessions/attach-tmux"): (200, {"session": {"id": "att"}})},
    )
    result = runner.invoke(app, [*prefix, "sessions", "attach-tmux", "--tmux", "%3"])
    assert result.exit_code == 0, result.output
    assert calls[0]["body"] == {"tmux_target": "%3"}


def test_attach_tmux_rejects_unknown_backend_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prefix, calls = _server(tmp_path, monkeypatch, {})
    result = runner.invoke(
        app,
        [*prefix, "sessions", "attach-tmux", "--tmux", "%3", "--backend-hint", "bogus"],
    )
    assert result.exit_code != 0
    assert "unknown backend" in result.output
    assert calls == []


_OPTIONS = ("GET", "/api/sessions/src/fork-options")
_FORK = ("POST", "/api/sessions/src/fork")
_OFFERS = {
    "messages": {"from_sequence": 1},
    "compaction": None,
    "summary": {"focus": True},
}


def _fork_routes() -> dict[Route, tuple[int, Any]]:
    return {
        _OPTIONS: (200, _OFFERS),
        _FORK: (200, {"session": {"id": "new"}}),
        ("POST", "/api/sessions/new/input"): (200, {"session": {"id": "new"}}),
    }


@pytest.mark.parametrize(
    ("flags", "points"),
    [
        (["--through", "5"], {"end": {"kind": "through", "sequence": 5}}),
        (["--before", "5"], {"end": {"kind": "before", "sequence": 5}}),
        (["--through", "compaction"], {"end": {"kind": "compaction"}}),
        (["--from", "compaction"], {"start": {"kind": "compaction"}}),
        (["--from", "nothing"], {"start": {"kind": "nothing"}}),
        (["--from", "3"], {"start": {"kind": "message", "sequence": 3}}),
        (
            ["--from", "3", "--before", "9"],
            {
                "start": {"kind": "message", "sequence": 3},
                "end": {"kind": "before", "sequence": 9},
            },
        ),
        (["--from", "summary"], {"start": {"kind": "summary", "focus": ""}}),
        (
            ["--from", "summary", "--focus", "the tests", "--through", "5"],
            {
                "start": {"kind": "summary", "focus": "the tests"},
                "end": {"kind": "through", "sequence": 5},
            },
        ),
    ],
)
def test_fork_sends_the_points_the_server_offers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    flags: list[str],
    points: dict[str, Any],
) -> None:
    offers = {
        **_OFFERS,
        "messages": {"from_sequence": 1, "start": True},
        "compaction": {"at": None, "ends": True},
    }
    prefix, calls = _server(
        tmp_path, monkeypatch, {**_fork_routes(), _OPTIONS: (200, offers)}
    )
    result = runner.invoke(app, [*prefix, "sessions", "fork", "src", *flags])
    assert result.exit_code == 0, result.output
    assert _routes(calls) == [_OPTIONS, _FORK]
    assert calls[1]["body"] == points


@pytest.mark.parametrize(
    ("answer", "flags", "error"),
    [
        ((200, _OFFERS), ["--from", "compaction"], "no compaction to fork from"),
        ((200, _OFFERS), ["--from", "3"], "cannot start a fork at a message"),
        (
            (200, {**_OFFERS, "compaction": {"at": None, "ends": False}}),
            ["--through", "compaction"],
            "cannot end a fork at its last compaction",
        ),
        (
            (200, {**_OFFERS, "messages": None}),
            ["--before", "5"],
            "cannot end a fork at a message",
        ),
        (
            (200, {**_OFFERS, "summary": {"focus": False}}),
            ["--from", "summary", "--focus", "x"],
            "takes no focus",
        ),
        # A server without the choices would fork everything.
        ((404, {"detail": "Not Found"}), ["--through", "5"], "upgrade it"),
    ],
)
def test_fork_makes_nothing_it_was_not_offered(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    answer: tuple[int, Any],
    flags: list[str],
    error: str,
) -> None:
    prefix, calls = _server(tmp_path, monkeypatch, {_OPTIONS: answer})
    result = runner.invoke(app, [*prefix, "sessions", "fork", "src", *flags])
    assert result.exit_code != 0
    assert error in result.output
    assert _routes(calls) == [_OPTIONS]


@pytest.mark.parametrize(
    "flags",
    [
        ["--through", "5", "--before", "5"],
        ["--through", "latest"],
        ["--focus", "x"],
        ["--from", "compaction", "--focus", "x"],
        ["--from", "latest"],
    ],
)
def test_fork_rejects_flags_that_cannot_be_combined(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flags: list[str]
) -> None:
    prefix, calls = _server(tmp_path, monkeypatch, {})
    result = runner.invoke(app, [*prefix, "sessions", "fork", "src", *flags])
    assert result.exit_code == 2
    assert calls == []


@pytest.mark.parametrize(
    "point", [["--through", "5"], ["--before", "5"], ["--focus", "x"]]
)
def test_fork_of_nothing_takes_no_other_point(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, point: list[str]
) -> None:
    prefix, calls = _server(tmp_path, monkeypatch, {})
    result = runner.invoke(
        app, [*prefix, "sessions", "fork", "src", "--from", "nothing", *point]
    )
    assert result.exit_code == 2
    # The message is boxed and wrapped, and coloured on CI: the codes fall inside words.
    plain = re.sub(r"\x1b\[[0-9;]*m", "", result.output)
    said = " ".join(re.sub(r"[│╭╮╰╯─]", " ", plain).split())
    assert f"--from nothing and {point[0]} cannot be combined" in said
    assert calls == []


def _summary_server(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    notes: list[dict[str, Any]],
    status: str = "idle",
) -> tuple[list[str], list[dict[str, Any]]]:
    monkeypatch.setattr("waypoint.cli._SUMMARY_POLL_SECONDS", 0)
    return _server(
        tmp_path,
        monkeypatch,
        _fork_routes()
        | {
            ("GET", "/api/sessions/new/events"): (200, {"events": notes}),
            ("GET", "/api/sessions/new"): (
                200,
                {"session": {"id": "new", "status": status}},
            ),
        },
    )


def _note(method: str, text: str) -> dict[str, Any]:
    return {"text": text, "metadata": {"method": method}}


def test_fork_message_follows_the_new_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prefix, calls = _summary_server(
        tmp_path, monkeypatch, [_note(FORK_SUMMARY_METHOD, "The summary.")]
    )
    result = runner.invoke(
        app, [*prefix, "sessions", "fork", "src", "go on", "--from", "summary"]
    )
    assert result.exit_code == 0, result.output
    assert _routes(calls)[-1] == ("POST", "/api/sessions/new/input")
    assert ("GET", "/api/sessions/new/events") in _routes(calls)


@pytest.mark.parametrize(
    ("notes", "error"),
    [
        ([_note(FORK_FAILED_METHOD, "The summary could not be made.")], "could not be"),
        # A server restarted in the middle notes nothing.
        ([], "did not report the summary"),
    ],
)
def test_fork_keeps_the_message_when_there_is_no_summary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    notes: list[dict[str, Any]],
    error: str,
) -> None:
    monkeypatch.setattr("waypoint.cli._SUMMARY_NOTE_WAIT_SECONDS", 0)
    prefix, calls = _summary_server(tmp_path, monkeypatch, notes)
    result = runner.invoke(
        app, [*prefix, "sessions", "fork", "src", "go on", "--from", "summary"]
    )
    assert result.exit_code == 1
    payload = json.loads(result.output)
    assert payload["session"]["send"] == "failed"
    assert error in payload["error"]
    assert ("POST", "/api/sessions/new/input") not in _routes(calls)
