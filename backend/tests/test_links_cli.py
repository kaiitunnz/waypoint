"""The ``waypoint`` commands that reach a linked server, and the ones that never
do."""

import asyncio
import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner, Result

from link_pair import Network, Server, link
from waypoint.cli import app
from waypoint.client import WaypointClient
from waypoint.settings import Settings
from waypoint.transports import InputNotSubmittedError, Leftover

runner = CliRunner()


class _Loop(httpx.BaseTransport):
    """Carries the CLI's blocking calls to a server running on one event loop."""

    def __init__(self, server: Server, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self._inside = httpx.ASGITransport(app=server.app)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        async def send() -> httpx.Response:
            response = await self._inside.handle_async_request(
                httpx.Request(
                    request.method,
                    request.url,
                    headers=request.headers,
                    content=request.read(),
                )
            )
            return httpx.Response(
                response.status_code,
                headers=response.headers,
                content=await response.aread(),
            )

        return asyncio.run_coroutine_threadsafe(send(), self._loop).result(30)


@pytest.fixture
def loop() -> Iterator[asyncio.AbstractEventLoop]:
    running = asyncio.new_event_loop()
    thread = threading.Thread(target=running.run_forever, daemon=True)
    thread.start()
    yield running
    running.call_soon_threadsafe(running.stop)
    thread.join(5)
    running.close()


@pytest.fixture
def network() -> Network:
    return Network()


@pytest.fixture
def servers(
    network: Network,
    tmp_path: Path,
    loop: asyncio.AbstractEventLoop,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Server, Server]:
    alpha = Server(network, "alpha", tmp_path / "alpha")
    beta = Server(network, "beta", tmp_path / "beta")
    alpha.session("a1", title="Lead")
    # Each server has a session of the same id, which no command may confuse.
    alpha.session("w1", title="Local")
    beta.session("w1", title="Remote")

    async def make() -> None:
        assert (await link(alpha, beta)).status_code == 200

    asyncio.run_coroutine_threadsafe(make(), loop).result(30)

    def client(settings: Settings, **_: Any) -> WaypointClient:
        http = httpx.Client(transport=_Loop(alpha, loop), base_url=alpha.url)
        return WaypointClient(settings, token=alpha.cli_token, client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", client)
    return alpha, beta


def run(tmp_path: Path, *arguments: str) -> Result:
    config = tmp_path / "waypoint.yaml"
    config.write_text(f"data_dir: {tmp_path / 'cli'}\n", encoding="utf-8")
    return runner.invoke(
        app,
        ["--config", str(config), *arguments],
        env={"WAYPOINT_SESSION_ID": "a1"},
    )


def test_servers_list_shows_the_links_and_no_key(
    servers: tuple[Server, Server], tmp_path: Path
) -> None:
    result = run(tmp_path, "servers", "list")

    assert result.exit_code == 0, result.output
    (entry,) = json.loads(result.stdout)["links"]
    assert entry["name"] == "beta" and entry["outgoing"] and entry["incoming"]
    assert "wpl_" not in result.stdout


def test_reading_a_linked_server(
    servers: tuple[Server, Server], tmp_path: Path
) -> None:
    listed = run(tmp_path, "sessions", "list", "--server", "beta")
    shown = run(tmp_path, "sessions", "show", "w1@beta")
    read = run(tmp_path, "sessions", "output", "w1@beta")
    events = run(tmp_path, "sessions", "events", "w1@beta", "--compact")

    assert [s["id"] for s in json.loads(listed.stdout)["sessions"]] == ["w1@beta"]
    assert json.loads(shown.stdout)["session"]["title"] == "Remote"
    assert read.exit_code == 0, read.output
    assert events.exit_code == 0, events.output


def test_a_send_over_a_link_says_what_became_of_it(
    network: Network, servers: tuple[Server, Server], tmp_path: Path
) -> None:
    _, beta = servers
    delivered = run(tmp_path, "sessions", "send", "w1@beta", "hello")

    assert delivered.exit_code == 0, delivered.output
    session = json.loads(delivered.stdout)["session"]
    assert session["id"] == "w1@beta" and session["send"] == "delivered"
    assert session["can_reply"] is True and session["message_id"]
    assert beta.agent.handed == [
        ("w1", "[wp-msg from=a1@alpha reply-to=a1@alpha]\nhello")
    ]

    path = "/api/peer/sessions/w1/messages"
    network.lose[(beta.host, "POST", path)] = "after"
    lost = run(tmp_path, "sessions", "send", "w1@beta", "again")
    network.lose.clear()
    assert lost.exit_code == 3, lost.output
    message_id = json.loads(lost.stdout)["session"]["message_id"]
    assert f"--message-id {message_id}" in lost.stderr
    repeat = run(
        tmp_path,
        "sessions",
        "send",
        "w1@beta",
        "again",
        "--message-id",
        message_id,
    )
    assert repeat.exit_code == 0, repeat.output
    assert len(beta.agent.handed) == 2

    beta.agent.fail = InputNotSubmittedError("the input is busy", Leftover.REMOVED)
    failed = run(tmp_path, "sessions", "send", "w1@beta", "busy")
    assert failed.exit_code == 1
    assert json.loads(failed.stdout)["session"]["send"] == "failed"


def test_a_refused_send_did_not_arrive(
    network: Network, servers: tuple[Server, Server], tmp_path: Path
) -> None:
    _, beta = servers
    network.away.add(beta.host)
    away = run(tmp_path, "sessions", "send", "w1@beta", "hello")
    network.away.clear()
    nobody = run(tmp_path, "sessions", "send", "none@beta", "hello")

    assert away.exit_code == 1 and "cannot reach beta" in away.stderr
    assert nobody.exit_code == 1 and "session not found" in nobody.stderr


# Every other ``sessions`` command that names a session, as it would be given one.
OTHER_COMMANDS = [
    "answer-question {} --answer x",
    "approve {} accept",
    "approve-plan {} --plan-item-id p",
    "attachments delete {} f",
    "attachments delete-all {} --yes",
    "attachments get {} f",
    "attachments list {}",
    "attachments pin {} f",
    "attachments unpin {} f",
    "cancel-question {}",
    "clone {} again",
    "delete {}",
    "events {} --follow",
    "fork {} again",
    "held cancel-all {}",
    "held list {}",
    "held release-all {}",
    "interrupt {}",
    "launch-settings {}",
    "mode {} plan",
    "reattach {}",
    "resume {}",
    "set-account {} work",
    "set-permission-mode {} plan",
    "settings {} --title renamed",
    "shell {} ls",
    "tag {} --set a=b",
    "terminate {}",
    "tree {}",
    "upload {} FILE",
    "wait {}",
    "wake-off {} --all",
    "wake-on-board {} --channels c",
    "watch compact {} --grounding proceed",
    "watch park {} --level first",
    "watch phase {} parking",
    "watch set {} --first 50",
    "watch start {}",
    "watch status {}",
    "watch stop {}",
]


@pytest.mark.parametrize("command", OTHER_COMMANDS)
def test_a_link_does_nothing_else(
    network: Network,
    servers: tuple[Server, Server],
    tmp_path: Path,
    command: str,
) -> None:
    alpha, beta = servers
    (tmp_path / "file.txt").write_text("x")
    calls = len(network.sent)
    words = command.replace("FILE", str(tmp_path / "file.txt")).split()

    result = run(tmp_path, "sessions", *[w.replace("{}", "w1@beta") for w in words])

    assert result.exit_code == 1, result.output
    assert "A link cannot do that" in result.stderr
    assert len(network.sent) == calls
    for server, title in ((alpha, "Local"), (beta, "Remote")):
        session = server.context.storage.get_session("w1")
        assert session is not None and session.title == title
        assert session.status == "idle" and not session.tags


def test_what_only_a_linked_server_takes(
    servers: tuple[Server, Server], tmp_path: Path
) -> None:
    attached = tmp_path / "file.txt"
    attached.write_text("x")

    carries = run(
        tmp_path, "sessions", "send", "w1@beta", "hi", "--attach", str(attached)
    )
    local = run(tmp_path, "sessions", "send", "w1", "hi", "--no-reply")

    assert carries.exit_code == 2 and "carries no files" in carries.output
    assert local.exit_code == 2 and "linked server" in local.output
