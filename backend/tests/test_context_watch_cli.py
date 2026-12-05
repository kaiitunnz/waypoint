"""``waypoint sessions watch …`` and ``sessions start --watch-context``."""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from waypoint.cli import app
from waypoint.client import WaypointClient
from waypoint.settings import Settings

runner = CliRunner()
pytestmark = pytest.mark.usefixtures("isolate_waypoint_env")


class Server:
    """A fake Waypoint server that records what the CLI sent."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, Any]] = []
        self.queries: list[dict[str, str]] = []
        self.status = 200
        self.responses: dict[tuple[str, str], Any] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        key = (request.method, request.url.path)
        self.requests.append((request.method, request.url.path, body))
        self.queries.append(dict(request.url.params))
        if key in self.responses:
            reply = self.responses[key]
            if isinstance(reply, httpx.Response):
                return reply
            return httpx.Response(200, json=reply)
        if request.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(200, json={})

    def sent(self) -> list[tuple[str, str, Any]]:
        return self.requests


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Server:
    srv = Server()

    def fake_client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(
            transport=httpx.MockTransport(srv.handler), base_url="http://t"
        )
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", fake_client)
    return srv


def run(tmp_path: Path, *args: str, env: dict[str, str] | None = None) -> Any:
    cfg = tmp_path / "waypoint.yaml"
    cfg.write_text(
        f"default_backend: codex\ndata_dir: {tmp_path / 'data'}\n", encoding="utf-8"
    )
    return runner.invoke(app, ["--config", str(cfg), "sessions", *args], env=env or {})


def test_start_defaults_the_lead_to_the_callers_session(
    tmp_path: Path, server: Server
) -> None:
    server.responses[("POST", "/api/sessions/t1/context-watch")] = {
        "target_id": "t1",
        "usage": None,
    }
    result = run(
        tmp_path,
        "watch",
        "start",
        "t1",
        "--first",
        "0.5",
        "--handoff",
        "n.md",
        env={"WAYPOINT_SESSION_ID": "me"},
    )
    assert result.exit_code == 0, result.output
    assert server.sent() == [
        (
            "POST",
            "/api/sessions/t1/context-watch",
            {
                "lead_id": "me",
                "first": 0.5,
                "second": None,
                "handoff": "n.md",
                "prompts": {},
            },
        )
    ]
    out = json.loads(result.stdout)
    assert "no context usage yet" in out["warning"]
    assert "self_compact_command" not in out


def test_start_without_a_lead_is_an_error(tmp_path: Path, server: Server) -> None:
    result = run(tmp_path, "watch", "start", "t1")
    assert result.exit_code == 2 and server.sent() == []


def test_a_watch_on_the_callers_own_session_carries_the_self_compact_hint(
    tmp_path: Path, server: Server
) -> None:
    server.responses[("GET", "/api/sessions/me/context-watch")] = {
        "target_id": "me",
        "usage": {"pct": 0.1},
        "compaction": {"self_compact_allow_rule": "Bash({command}:*)"},
    }
    result = run(tmp_path, "watch", "status", "me", env={"WAYPOINT_SESSION_ID": "me"})
    out = json.loads(result.stdout)
    assert (
        out["self_compact_command"]
        == "waypoint sessions watch self-compact --grounding proceed"
    )
    assert out["allow_rule"] == "Bash(waypoint sessions watch self-compact:*)"


def test_an_agent_without_permission_rules_gets_the_command_and_no_rule(
    tmp_path: Path, server: Server
) -> None:
    server.responses[("GET", "/api/sessions/me/context-watch")] = {
        "target_id": "me",
        "compaction": {"self_compact_allow_rule": None},
    }
    result = run(tmp_path, "watch", "status", "me", env={"WAYPOINT_SESSION_ID": "me"})
    out = json.loads(result.stdout)
    assert out["self_compact_command"] and "allow_rule" not in out


def test_status_without_a_session_lists_the_watches_the_caller_leads(
    tmp_path: Path, server: Server
) -> None:
    server.responses[("GET", "/api/context-watches")] = {
        "watches": [
            {"target_id": "a"},
            {
                "target_id": "me",
                "compaction": {"self_compact_allow_rule": "R {command}"},
            },
        ]
    }
    result = run(tmp_path, "watch", "status", env={"WAYPOINT_SESSION_ID": "me"})
    out = json.loads(result.stdout)
    assert [w["target_id"] for w in out] == ["a", "me"]
    assert "allow_rule" in out[1] and "allow_rule" not in out[0]
    run(tmp_path, "watch", "status", "--all-leads", env={"WAYPOINT_SESSION_ID": "me"})
    paths = [(r[0], r[1]) for r in server.sent()]
    assert paths == [("GET", "/api/context-watches")] * 2
    assert [q.get("lead") for q in server.queries] == ["me", None]


def test_listing_every_lead_needs_the_flag_outside_a_session(
    tmp_path: Path, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("WAYPOINT_SESSION_ID", raising=False)
    server.responses[("GET", "/api/context-watches")] = {
        "watches": [{"target_id": "a"}, {"target_id": "b"}]
    }
    for args in (("watch", "status"), ("watch", "stop", "--all")):
        assert run(tmp_path, *args).exit_code == 2
    assert server.sent() == []
    out = json.loads(run(tmp_path, "watch", "stop", "--all", "--all-leads").stdout)
    assert out == {"stopped": ["a", "b"]}
    assert server.queries[0] == {}


def test_set_sends_only_what_changed(tmp_path: Path, server: Server) -> None:
    result = run(
        tmp_path,
        "watch",
        "set",
        "t1",
        "--second",
        "0.9",
        "--no-handoff",
        "--clear-prompt",
        "alert",
        "--prompt",
        "grounding=go {action}",
    )
    assert result.exit_code == 0, result.output
    method, path, body = server.sent()[0]
    assert (method, path) == ("PATCH", "/api/sessions/t1/context-watch")
    assert body == {
        "second": 0.9,
        "handoff": None,
        "prompts": {"grounding": "go {action}", "alert": None},
    }
    assert run(tmp_path, "watch", "set", "t1").exit_code == 2
    assert (
        run(tmp_path, "watch", "set", "t1", "--handoff", "a", "--no-handoff").exit_code
        == 2
    )


def test_a_prompt_can_be_read_from_a_file(tmp_path: Path, server: Server) -> None:
    text = tmp_path / "park.txt"
    text.write_text("Park now: {notes}\n")
    run(tmp_path, "watch", "set", "t1", "--prompt", f"park_first=@{text}")
    assert server.sent()[0][2] == {"prompts": {"park_first": "Park now: {notes}"}}
    bad = run(tmp_path, "watch", "set", "t1", "--prompt", "no-equals")
    assert bad.exit_code == 2
    missing = run(tmp_path, "watch", "set", "t1", "--prompt", "alert=@/no/such/file")
    assert missing.exit_code == 2


def test_phase_and_park_post_what_they_were_given(
    tmp_path: Path, server: Server
) -> None:
    run(tmp_path, "watch", "phase", "t1", "parking", "--grounding", "park")
    run(tmp_path, "watch", "park", "t1", "--level", "redrive")
    run(tmp_path, "watch", "park", "t1", "--level", "first", "--force")
    assert [(m, p, b) for m, p, b in server.sent()] == [
        (
            "PUT",
            "/api/sessions/t1/context-watch/phase",
            {"phase": "parking", "grounding": "park"},
        ),
        (
            "POST",
            "/api/sessions/t1/context-watch/park",
            {"level": "redrive", "force": False},
        ),
        (
            "POST",
            "/api/sessions/t1/context-watch/park",
            {"level": "first", "force": True},
        ),
    ]
    assert run(tmp_path, "watch", "phase", "t1", "nope").exit_code == 2
    assert run(tmp_path, "watch", "park", "t1", "--level", "third").exit_code == 2


def test_compact_refuses_the_callers_own_session_and_self_compact_uses_it(
    tmp_path: Path, server: Server
) -> None:
    own = {"WAYPOINT_SESSION_ID": "me"}
    refused = run(tmp_path, "watch", "compact", "me", "--grounding", "proceed", env=own)
    assert refused.exit_code == 2 and server.sent() == []
    run(
        tmp_path,
        "watch",
        "compact",
        "t1",
        "--grounding",
        "park",
        "--grounding-only",
        env=own,
    )
    run(tmp_path, "watch", "compact", "t1", "--grounding", "proceed", "--force")
    run(tmp_path, "watch", "self-compact", "--grounding", "proceed", env=own)
    assert [(p, b) for _, p, b in server.sent()] == [
        (
            "/api/sessions/t1/context-watch/compact",
            {
                "grounding": "park",
                "grounding_only": True,
                "own_turn": False,
                "force": False,
            },
        ),
        (
            "/api/sessions/t1/context-watch/compact",
            {
                "grounding": "proceed",
                "grounding_only": False,
                "own_turn": False,
                "force": True,
            },
        ),
        (
            "/api/sessions/me/context-watch/compact",
            {
                "grounding": "proceed",
                "grounding_only": False,
                "own_turn": True,
                "force": False,
            },
        ),
    ]
    assert (
        run(tmp_path, "watch", "self-compact", "--grounding", "proceed").exit_code == 2
    )


def test_stop_one_or_all(tmp_path: Path, server: Server) -> None:
    out = json.loads(run(tmp_path, "watch", "stop", "t1").stdout)
    assert out == {"stopped": ["t1"]}
    server.responses[("GET", "/api/context-watches")] = {
        "watches": [{"target_id": "a"}, {"target_id": "b"}]
    }
    out = json.loads(
        run(
            tmp_path, "watch", "stop", "--all", env={"WAYPOINT_SESSION_ID": "me"}
        ).stdout
    )
    assert out == {"stopped": ["a", "b"]}
    assert [(m, p) for m, p, _ in server.sent() if m == "DELETE"] == [
        ("DELETE", "/api/sessions/t1/context-watch"),
        ("DELETE", "/api/sessions/a/context-watch"),
        ("DELETE", "/api/sessions/b/context-watch"),
    ]
    assert ("GET", "/api/context-watches", None) in server.sent()
    assert {"lead": "me"} in server.queries
    assert run(tmp_path, "watch", "stop").exit_code == 2
    assert run(tmp_path, "watch", "stop", "t1", "--all").exit_code == 2


def test_a_server_error_is_one_line_and_exit_1(tmp_path: Path, server: Server) -> None:
    server.responses[("POST", "/api/sessions/t1/context-watch/park")] = httpx.Response(
        409, json={"detail": "t1 is compacting"}
    )
    result = run(tmp_path, "watch", "park", "t1", "--level", "first")
    assert result.exit_code == 1 and "409" in result.output


# ---- sessions start --watch-context -------------------------------------------------


def start_server(server: Server, cwd: str = "/work/tree") -> None:
    server.responses[("POST", "/api/sessions")] = {
        "session": {"id": "new-1", "cwd": cwd}
    }
    server.responses[("POST", "/api/sessions/new-1/context-watch")] = {
        "target_id": "new-1"
    }


def test_start_with_a_watch_arms_it_with_the_spawner_as_lead(
    tmp_path: Path, server: Server
) -> None:
    start_server(server)
    result = run(
        tmp_path,
        "start",
        "--backend",
        "codex",
        "--watch-context",
        "--watch-first",
        "0.5",
        "--watch-handoff",
        "notes/handoff.md",
        env={"WAYPOINT_SESSION_ID": "spawner"},
    )
    assert result.exit_code == 0, result.output
    out = json.loads(result.stdout)
    assert (
        out["session"]["id"] == "new-1" and out["context_watch"]["target_id"] == "new-1"
    )
    watch = [b for m, p, b in server.sent() if p.endswith("/context-watch")][0]
    assert watch == {
        "lead_id": "spawner",
        "first": 0.5,
        "second": None,
        "handoff": "/work/tree/notes/handoff.md",
    }


def test_an_absolute_handoff_is_kept(tmp_path: Path, server: Server) -> None:
    start_server(server)
    run(
        tmp_path,
        "start",
        "--backend",
        "codex",
        "--watch-context",
        "--watch-handoff",
        "/abs/n.md",
        env={"WAYPOINT_SESSION_ID": "spawner"},
    )
    watch = [b for m, p, b in server.sent() if p.endswith("/context-watch")][0]
    assert watch["handoff"] == "/abs/n.md"


def test_a_watch_that_cannot_start_leaves_the_session_and_exits_non_zero(
    tmp_path: Path, server: Server
) -> None:
    start_server(server)
    server.responses[("POST", "/api/sessions/new-1/context-watch")] = httpx.Response(
        422, json={"detail": "bad thresholds"}
    )
    result = run(
        tmp_path,
        "start",
        "--backend",
        "codex",
        "--watch-context",
        env={"WAYPOINT_SESSION_ID": "spawner"},
    )
    assert result.exit_code == 1
    out = json.loads(result.stdout)
    assert out["session"]["id"] == "new-1" and "bad thresholds" in out["watch_error"]
    assert "session new-1 started without its context watch" in result.output


def test_watch_flags_need_the_watch_and_a_spawner(
    tmp_path: Path, server: Server
) -> None:
    start_server(server)
    no_spawner = run(tmp_path, "start", "--backend", "codex", "--watch-context")
    assert no_spawner.exit_code == 2
    orphan = run(
        tmp_path,
        "start",
        "--backend",
        "codex",
        "--watch-first",
        "0.5",
        env={"WAYPOINT_SESSION_ID": "spawner"},
    )
    assert orphan.exit_code == 2
    assert server.sent() == []


def test_thresholds_that_cannot_work_are_refused_before_the_session_starts(
    tmp_path: Path, server: Server
) -> None:
    start_server(server)
    result = run(
        tmp_path,
        "start",
        "--backend",
        "codex",
        "--watch-context",
        "--watch-first",
        "0.8",
        env={"WAYPOINT_SESSION_ID": "spawner"},
    )
    assert result.exit_code == 2
    assert server.sent() == []
