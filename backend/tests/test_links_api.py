"""Making, changing and ending links between two servers, and what a half-done one
leaves."""

import asyncio
import threading
from pathlib import Path
from typing import Any

import pytest

from link_pair import Network, Server, invite, link, views
from waypoint.links.client import Refused


@pytest.fixture
def network() -> Network:
    return Network()


@pytest.fixture
def alpha(network: Network, tmp_path: Path) -> Server:
    return Server(network, "alpha", tmp_path / "alpha")


@pytest.fixture
def beta(network: Network, tmp_path: Path) -> Server:
    return Server(network, "beta", tmp_path / "beta")


async def sessions_of(from_server: Server, name: str) -> Any:
    return await from_server.request("GET", f"/api/linked/{name}/sessions", "cli")


def stored_rows(server: Server) -> list[str]:
    """Every link table's rows, to show that a linking left nothing."""
    connection = server.context.storage.connection
    tables = ("links", "link_invites", "link_attempts", "link_ends")
    return [
        f"{table}: {tuple(row)}"
        for table in tables
        for row in connection.execute(f"SELECT * FROM {table}")
    ]


async def test_one_request_links_both_ways(alpha: Server, beta: Server) -> None:
    response = await link(alpha, beta)

    assert response.status_code == 200, response.text
    to_beta = (await views(alpha))["beta"]
    to_alpha = (await views(beta))["alpha"]
    assert to_beta["outgoing"]["address"] == beta.url
    assert to_alpha["outgoing"]["address"] == alpha.url
    assert to_beta["incoming"]["read"] and to_alpha["incoming"]["read"]
    assert not to_beta["unfinished"] and not to_alpha["unfinished"]
    beta.session("b1")
    alpha.session("a1")
    assert [s["id"] for s in (await sessions_of(alpha, "beta")).json()["sessions"]] == [
        "b1"
    ]
    assert [s["id"] for s in (await sessions_of(beta, "Alpha")).json()["sessions"]] == [
        "a1"
    ]


async def test_one_way_gives_the_other_server_nothing(
    alpha: Server, beta: Server
) -> None:
    assert (await link(alpha, beta, both=False)).status_code == 200

    assert (await views(alpha))["beta"]["incoming"] is None
    assert (await views(beta))["alpha"]["outgoing"] is None
    refused = await sessions_of(beta, "alpha")
    assert refused.status_code == 409 and refused.json()["code"] == "link-no-way"


async def test_the_reached_side_keeps_only_a_hash(alpha: Server, beta: Server) -> None:
    await link(alpha, beta)

    out = alpha.context.storage.links.get(beta.id)
    assert out is not None and out.outgoing is not None
    key = out.outgoing.key.get_secret_value()
    assert key not in "".join(stored_rows(beta))
    assert key in "".join(stored_rows(alpha))


async def test_making_and_changing_links_takes_the_apps_sign_in(
    alpha: Server, beta: Server
) -> None:
    await link(alpha, beta)
    body = {"server": beta.ref, "address": beta.url}
    routes: list[tuple[str, str, dict[str, Any] | None]] = [
        ("POST", "/api/links/probe", body),
        ("POST", "/api/links/invites", {"server": beta.ref}),
        ("POST", "/api/links/check", None),
        ("POST", "/api/links", {**body, "key": "wpl_made-up"}),
        ("PATCH", f"/api/links/{beta.id}", {"read": False}),
        ("DELETE", f"/api/links/{beta.id}", None),
    ]
    for method, path, payload in routes:
        for token, expected in (("cli", 403), (None, 401), ("wpl_made-up", 401)):
            response = await alpha.request(method, path, token, json=payload)
            assert response.status_code == expected, (method, path, token)
    assert (await alpha.request("GET", "/api/links", "cli")).status_code == 200
    assert (await views(alpha))["beta"]["incoming"]["read"] is True


async def test_a_server_that_cannot_call_back_leaves_nothing(
    network: Network, alpha: Server, beta: Server
) -> None:
    key = await invite(beta, alpha)
    network.away.add(alpha.host)

    response = await alpha.request(
        "POST",
        "/api/links",
        json={"server": beta.ref, "address": beta.url, "key": key, "back": alpha.url},
    )

    assert response.status_code == 409, response.text
    assert response.json()["detail"] == f"beta cannot reach alpha at {alpha.url}"
    assert stored_rows(alpha) == []
    # The key beta minted is left to run out.
    assert [row.split(":")[0] for row in stored_rows(beta)] == ["link_invites"]


@pytest.mark.parametrize(
    ("lost", "linked"), [("after", True), ("before", False)], ids=["taken", "not"]
)
async def test_a_lost_answer_is_settled_by_revoking(
    network: Network, alpha: Server, beta: Server, lost: str, linked: bool
) -> None:
    network.lose[(beta.host, "POST", "/api/peer/link")] = lost

    response = await link(alpha, beta)

    assert response.json()["code"] == "link-unfinished"
    assert (await views(alpha))["beta"]["unfinished"] is True
    network.lose.clear()
    assert (await alpha.request("POST", "/api/links/check")).status_code == 200
    if linked:
        to_beta = (await views(alpha))["beta"]
        assert to_beta["outgoing"] and to_beta["incoming"]
        assert not to_beta["unfinished"]
        assert (await views(beta))["alpha"]["outgoing"]
    else:
        assert await views(alpha) == {}
        assert await views(beta) == {}
        assert stored_rows(alpha) == stored_rows(beta) == []


async def test_a_half_made_link_the_other_side_uses_is_finished(
    network: Network, alpha: Server, beta: Server
) -> None:
    network.lose[(beta.host, "POST", "/api/peer/link")] = "after"
    await link(alpha, beta)
    network.lose.clear()
    alpha.session("a1")

    response = await sessions_of(beta, "alpha")

    assert response.status_code == 200, response.text
    assert (await views(alpha))["beta"]["unfinished"] is False


async def test_a_half_made_link_can_be_removed_while_the_other_side_is_away(
    network: Network, alpha: Server, beta: Server
) -> None:
    network.lose[(beta.host, "POST", "/api/peer/link")] = "after"
    await link(alpha, beta)
    network.lose.clear()
    network.away.add(beta.host)

    removed = await alpha.request("DELETE", f"/api/links/{beta.id}")

    assert removed.status_code == 204, removed.text
    assert (await views(alpha))["beta"]["unheard"] is True
    network.away.clear()
    await alpha.request("POST", "/api/links/check")
    assert await views(alpha) == {}
    ended = (await views(beta))["alpha"]
    assert ended["ended_at"] and not ended["outgoing"] and not ended["incoming"]


async def test_a_removed_row_taken_off_the_list_still_tells_the_other_server(
    network: Network, alpha: Server, beta: Server
) -> None:
    await link(alpha, beta)
    network.away.add(beta.host)
    await alpha.request("DELETE", f"/api/links/{beta.id}")
    assert (await views(alpha))["beta"]["unheard"] is True

    hidden = await alpha.request("DELETE", f"/api/links/{beta.id}")

    assert hidden.status_code == 204, hidden.text
    assert await views(alpha) == {}
    assert (await views(beta))["alpha"]["ended_at"] is None
    network.away.clear()
    await alpha.request("POST", "/api/links/check")
    assert (await views(beta))["alpha"]["ended_at"]
    assert await views(alpha) == {}


async def test_two_linkings_that_cross_leave_no_half(
    alpha: Server, beta: Server
) -> None:
    first, second = await asyncio.gather(link(alpha, beta), link(beta, alpha))

    codes = {first.status_code, second.status_code}
    assert 409 in codes
    ours, theirs = await views(alpha), await views(beta)
    assert all(not entry["unfinished"] for entry in [*ours.values(), *theirs.values()])
    for entry, other in (
        (ours.get("beta"), theirs.get("alpha")),
        (theirs.get("alpha"), ours.get("beta")),
    ):
        if entry and entry["outgoing"]:
            assert other and other["incoming"]


@pytest.mark.parametrize("way", ["out", "in", "both"])
async def test_ending_is_at_once_here_and_told_to_the_other(
    alpha: Server, beta: Server, way: str
) -> None:
    await link(alpha, beta)

    response = await alpha.request("DELETE", f"/api/links/{beta.id}?way={way}")

    assert response.status_code == 204, response.text
    here, there = (await views(alpha)).get("beta"), (await views(beta))["alpha"]
    if way == "out":
        assert here and not here["outgoing"] and here["incoming"]
        assert there["outgoing"] and not there["incoming"]
    elif way == "in":
        assert here and here["outgoing"] and not here["incoming"]
        assert there["incoming"] and not there["outgoing"]
    else:
        assert here is None
        assert there["ended_at"] and not there["outgoing"] and not there["incoming"]
    assert not there["unheard"]


async def test_a_server_that_was_away_learns_of_the_ending_when_it_next_calls(
    network: Network, alpha: Server, beta: Server
) -> None:
    await link(alpha, beta, both=False)
    # Beta takes no calls from alpha any more, and has no way to tell it.
    await beta.request("DELETE", f"/api/links/{alpha.id}")

    refused = await sessions_of(alpha, "beta")

    assert refused.status_code == 409 and refused.json()["code"] == "link-ended"
    ended = (await views(alpha))["beta"]
    assert ended["ended_at"] and not ended["outgoing"]
    assert (await sessions_of(alpha, "beta")).json()["code"] == "link-ended"


async def test_ending_at_both_sides_at_once(alpha: Server, beta: Server) -> None:
    await link(alpha, beta)

    first, second = await asyncio.gather(
        alpha.request("DELETE", f"/api/links/{beta.id}"),
        beta.request("DELETE", f"/api/links/{alpha.id}"),
    )

    assert {first.status_code, second.status_code} <= {204, 404}
    for entry in [*(await views(alpha)).values(), *(await views(beta)).values()]:
        assert not entry["outgoing"] and not entry["incoming"]
    await alpha.request("POST", "/api/links/check")
    await beta.request("POST", "/api/links/check")
    for entry in [*(await views(alpha)).values(), *(await views(beta)).values()]:
        assert not entry["unheard"]


async def test_a_one_way_link_grows_and_shrinks_by_one_way_at_a_time(
    alpha: Server, beta: Server
) -> None:
    await link(alpha, beta, both=False)
    alpha.session("a1")
    beta.session("b1")

    # The other way is made the same way round the other server, over the link there is.
    assert (await link(beta, alpha, both=False)).status_code == 200
    for entry in [*(await views(alpha)).values(), *(await views(beta)).values()]:
        assert entry["outgoing"] and entry["incoming"] and not entry["unfinished"]
    assert (await sessions_of(alpha, "beta")).status_code == 200
    assert (await sessions_of(beta, "alpha")).status_code == 200

    # What alpha may read on beta is beta's to say, and leaves the other way's alone.
    await beta.request("PATCH", f"/api/links/{alpha.id}", json={"read": False})
    off = await alpha.request("GET", "/api/linked/beta/sessions/b1/events", "cli")
    assert off.json()["code"] == "link-read-off"
    on = await beta.request("GET", "/api/linked/alpha/sessions/a1/events", "cli")
    assert on.status_code == 200

    await alpha.request("DELETE", f"/api/links/{beta.id}?way=in")
    assert (await sessions_of(alpha, "beta")).status_code == 200
    assert (await sessions_of(beta, "alpha")).json()["code"] == "link-no-way"


async def test_the_reading_switch_and_the_address_change_in_place(
    network: Network, alpha: Server, beta: Server
) -> None:
    await link(alpha, beta)
    alpha.session("a1")

    await alpha.request("PATCH", f"/api/links/{beta.id}", json={"read": False})

    events = await beta.request("GET", "/api/linked/alpha/sessions/a1/events", "cli")
    assert events.status_code == 403 and events.json()["code"] == "link-read-off"
    assert (await sessions_of(beta, "alpha")).status_code == 200
    await beta.request("POST", "/api/links/check")
    assert (await views(beta))["alpha"]["outgoing"]["read"] is False

    moved = "http://beta-moved.test"
    network.servers["beta-moved.test"] = beta
    changed = await alpha.request(
        "PATCH", f"/api/links/{beta.id}", json={"address": moved}
    )
    assert changed.json()["outgoing"]["address"] == moved
    wrong = await alpha.request(
        "PATCH", f"/api/links/{beta.id}", json={"address": alpha.url}
    )
    assert wrong.json()["code"] == "link-wrong-server"
    assert (await views(alpha))["beta"]["outgoing"]["address"] == moved


async def test_each_way_allows_what_its_reached_server_said(
    alpha: Server, beta: Server
) -> None:
    key = await invite(beta, alpha, read=True, reopen=False)
    await alpha.request(
        "POST",
        "/api/links",
        json={
            "server": beta.ref,
            "address": beta.url,
            "key": key,
            "back": alpha.url,
            "read": False,
            "reopen": True,
        },
    )

    def allowed(view: dict[str, Any]) -> tuple[tuple[bool, bool], ...]:
        return tuple(
            (view[way]["read"], view[way]["reopen"])
            for way in ("outgoing", "incoming")
        )

    assert allowed((await views(alpha))["beta"]) == ((True, False), (False, True))
    assert allowed((await views(beta))["alpha"]) == ((False, True), (True, False))

    await beta.request("PATCH", f"/api/links/{alpha.id}", json={"reopen": True})
    await alpha.request("POST", "/api/links/check")
    assert allowed((await views(alpha))["beta"]) == ((True, True), (False, True))
    assert allowed((await views(beta))["alpha"]) == ((False, True), (True, True))


async def test_names_follow_the_other_server_unless_they_clash(
    network: Network, alpha: Server, beta: Server, tmp_path: Path
) -> None:
    gamma = Server(network, "gamma", tmp_path / "gamma")
    await link(alpha, beta)
    await link(alpha, gamma)

    beta.context.storage.rename_server("build-box")
    await alpha.request("POST", "/api/links/check")
    assert set(await views(alpha)) == {"build-box", "gamma"}

    gamma.context.storage.rename_server("Build-Box")
    await alpha.request("POST", "/api/links/check")
    assert set(await views(alpha)) == {"build-box", "gamma"}


async def test_what_cannot_be_linked(
    network: Network, alpha: Server, beta: Server, tmp_path: Path
) -> None:
    async def probe(server: dict[str, str], address: str) -> str:
        response = await alpha.request(
            "POST", "/api/links/probe", json={"server": server, "address": address}
        )
        return response.json().get("code", "ok") if response.content else "ok"

    assert await probe(beta.ref, beta.url) == "ok"
    assert await probe(alpha.ref, alpha.url) == "link-self"
    assert await probe(beta.ref, "http://nowhere.test") == "link-unreachable"
    assert await probe({**beta.ref, "id": "c" * 32}, beta.url) == "link-wrong-server"
    assert await probe({**beta.ref, "name": "alpha"}, beta.url) == "link-name-taken"
    assert await probe(beta.ref, "ftp://beta.test") == "link-unreachable"
    network.untrusted.add("beta.test")
    assert await probe(beta.ref, beta.url) == "link-untrusted"


async def test_the_secret_of_a_request_is_never_echoed(alpha: Server) -> None:
    response = await alpha.request(
        "POST",
        "/api/links",
        json={"server": {"id": "bad"}, "key": "wpl_made-up-secret"},
    )

    assert response.status_code == 422
    assert "made-up-secret" not in response.text


async def test_following_a_name_never_brings_back_a_removed_link(
    monkeypatch: pytest.MonkeyPatch, alpha: Server, beta: Server
) -> None:
    await link(alpha, beta)
    store = beta.context.storage.links
    read = store.get

    def read_then_removed(server_id: str) -> Any:
        found = read(server_id)
        store.delete(server_id)
        return found

    monkeypatch.setattr(store, "get", read_then_removed)
    beta.context.links.follow_name(alpha.id, "renamed")

    assert read(alpha.id) is None


async def test_a_linked_servers_call_changes_links_on_the_event_loop_only(
    monkeypatch: pytest.MonkeyPatch, alpha: Server, beta: Server
) -> None:
    await link(alpha, beta)
    service = beta.context.links
    follow = service.follow_name
    threads: list[int] = []

    def followed(server_id: str, name: str | None) -> None:
        threads.append(threading.get_ident())
        follow(server_id, name)

    monkeypatch.setattr(service, "follow_name", followed)
    await sessions_of(alpha, "beta")

    assert threads == [threading.get_ident()]


async def test_a_linked_servers_list_is_read_with_the_other_stored_reads(
    monkeypatch: pytest.MonkeyPatch, alpha: Server, beta: Server
) -> None:
    await link(alpha, beta)
    storage = beta.context.storage
    read = storage.iter_sessions
    threads: list[str] = []

    def read_here(*args: Any, **kwargs: Any) -> Any:
        threads.append(threading.current_thread().name)
        return read(*args, **kwargs)

    monkeypatch.setattr(storage, "iter_sessions", read_here)
    await sessions_of(alpha, "beta")

    assert threads and all(name.startswith("waypoint-read") for name in threads)


async def test_a_late_ending_forgets_only_the_key_the_call_was_made_with(
    monkeypatch: pytest.MonkeyPatch, alpha: Server, beta: Server
) -> None:
    await link(alpha, beta)
    client = alpha.context.links.client
    call = client.call

    async def ended_after_a_new_link(
        address: str, server_id: str, key: Any, method: str, path: str, **kwargs: Any
    ) -> Any:
        if path != "/api/peer/sessions":
            return await call(address, server_id, key, method, path, **kwargs)
        assert (await link(alpha, beta)).status_code == 200
        raise Refused(401, "This link was ended", "link-ended")

    monkeypatch.setattr(client, "call", ended_after_a_new_link)
    await sessions_of(alpha, "beta")

    assert (await views(alpha))["beta"]["outgoing"]


async def told(server: Server) -> None:
    async with asyncio.timeout(5):
        while await views(server):
            await asyncio.sleep(0.01)


@pytest.mark.parametrize("checking", [False, True])
async def test_removing_does_not_wait_for_a_server_that_hangs(
    monkeypatch: pytest.MonkeyPatch,
    network: Network,
    alpha: Server,
    beta: Server,
    checking: bool,
) -> None:
    await link(alpha, beta)
    monkeypatch.setattr("waypoint.links.service.TELL_WAIT_SECONDS", 0.1, raising=False)
    network.hang.add(beta.host)
    check = None
    if checking:
        # A check under way holds the link while it calls.
        check = asyncio.create_task(alpha.request("POST", "/api/links/check"))
        await asyncio.sleep(0.05)

    async with asyncio.timeout(5):
        removed = await alpha.request("DELETE", f"/api/links/{beta.id}")

    assert removed.status_code == 204, removed.text
    view = (await views(alpha))["beta"]
    assert not view["outgoing"] and not view["incoming"] and view["unheard"]
    network.released.set()
    if check is not None:
        assert (await check).status_code == 200
    await told(alpha)
    assert (await views(beta))["alpha"]["ended_at"]
