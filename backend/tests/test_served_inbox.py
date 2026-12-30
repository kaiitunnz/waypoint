"""Inbox items are served with the sizes of their pictures: recorded when an item
is posted or replied to, and read on the way out for one stored without them."""

import asyncio
import json
import threading
from pathlib import Path
from typing import Any, NamedTuple

import httpx
import pytest
from starlette.testclient import TestClient

from picture_files import drop_size, picture
from waypoint.api import create_app
from waypoint.attachments import AttachmentStore, PictureSize
from waypoint.schemas import (
    AttachmentKind,
    InboxAttachmentBlockInput,
    InboxAttachmentRef,
)
from waypoint.settings import Settings


def _app(tmp_path: Path) -> tuple[Any, str]:
    app = create_app(Settings(data_dir=tmp_path / "data"))
    return app, app.state.context.tokens.issue().token


def _client(app: Any, token: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={"Authorization": f"Bearer {token}"},
    )


def _save(app: Any, session_id: str, data: bytes, name: str = "a.png") -> str:
    store = app.state.context.runtime.attachments
    return store.save(session_id, data=data, filename=name, content_type=None).id


def _sidecar(app: Any, session_id: str, attachment_id: str) -> Path:
    root = app.state.context.runtime.settings.attachments_dir
    return root / session_id / f"{attachment_id}.json"


def _rows(app: Any) -> list[str]:
    storage = app.state.context.runtime.storage
    cursor = storage.connection.execute("SELECT blocks FROM inbox_items ORDER BY id")
    return [row[0] for row in cursor.fetchall()]


def _block(session_id: str, attachment_id: str, **extra: Any) -> dict[str, Any]:
    ref = {"session_id": session_id, "attachment_id": attachment_id, **extra}
    return {"type": "attachment", "ref": ref}


def _stored(store: AttachmentStore, attachment_id: str) -> Path:
    resolved = store.resolve("s1", attachment_id)
    assert resolved is not None
    return resolved[1]


def _size(ref: dict[str, Any]) -> tuple[int | None, int | None]:
    return ref["width"], ref["height"]


def _make_old(app: Any, item_id: str, blocks: list[dict[str, Any]]) -> None:
    """Store ``blocks`` as the item's with no sizes, in its rows or its uploads."""
    refs = [block["ref"] for block in blocks if block["type"] == "attachment"]
    refs += [
        ref
        for block in blocks
        if block.get("reply")
        for ref in block["reply"]["attachments"]
    ]
    for ref in refs:
        del ref["width"], ref["height"]
        drop_size(_sidecar(app, ref["session_id"], ref["attachment_id"]))
    storage = app.state.context.runtime.storage
    storage.connection.execute(
        "UPDATE inbox_items SET blocks = ? WHERE id = ?",
        (json.dumps(blocks), item_id),
    )
    storage.connection.commit()


async def _post(client: httpx.AsyncClient, *blocks: dict[str, Any]) -> Any:
    response = await client.post(
        "/api/inbox",
        json={"subject": "s", "from_session_id": "s1", "blocks": list(blocks)},
    )
    assert response.status_code == 200, response.text
    return response.json()["item"]


async def _old_item(app: Any, client: httpx.AsyncClient, *refs: tuple[str, str]) -> Any:
    """An item whose rows and uploads hold no sizes."""
    item = await _post(client, *(_block(*ref) for ref in refs))
    _make_old(app, item["id"], item["blocks"])
    return item


async def test_post_records_sizes_over_what_the_client_sent(tmp_path: Path) -> None:
    app, token = _app(tmp_path)
    shot = _save(app, "s1", picture(40, 20))
    note = _save(app, "s1", b"hello", "note.txt")
    async with _client(app, token) as client:
        item = await _post(
            client,
            _block("s1", shot, width=1, height=1),
            _block("s1", note, width=9, height=9),
        )
    assert _size(item["blocks"][0]["ref"]) == (40, 20)
    assert _size(item["blocks"][1]["ref"]) == (None, None)
    assert '"width":40' in _rows(app)[0].replace(" ", "")


async def test_reply_records_sizes(tmp_path: Path) -> None:
    app, token = _app(tmp_path)
    shot = _save(app, "s1", picture(30, 60))
    async with _client(app, token) as client:
        item = await _post(client, {"type": "markdown", "text": "t"})
        sent = {"session_id": "s1", "attachment_id": shot, "width": 1, "height": 1}
        response = await client.post(
            f"/api/inbox/{item['id']}/blocks/{item['blocks'][0]['id']}",
            json={"reply": {"attachments": [sent]}},
        )
    (ref,) = response.json()["item"]["blocks"][0]["reply"]["attachments"]
    assert _size(ref) == (30, 60)
    (stored,) = json.loads(_rows(app)[0])[0]["reply"]["attachments"]
    assert _size(stored) == (30, 60)


async def test_a_reply_ref_that_does_not_resolve_keeps_nothing_sent(
    tmp_path: Path,
) -> None:
    app, token = _app(tmp_path)
    sent = {
        "session_id": "s1",
        "attachment_id": "0" * 32,
        "filename": "a.png",
        "kind": "image",
        "width": 1,
        "height": 1,
    }
    async with _client(app, token) as client:
        item = await _post(client, {"type": "markdown", "text": "t"})
        response = await client.post(
            f"/api/inbox/{item['id']}/blocks/{item['blocks'][0]['id']}",
            json={"reply": {"attachments": [sent]}},
        )
    (ref,) = response.json()["item"]["blocks"][0]["reply"]["attachments"]
    assert (ref["filename"], ref["kind"], *_size(ref)) == (None, None, None, None)
    (stored,) = json.loads(_rows(app)[0])[0]["reply"]["attachments"]
    assert _size(stored) == (None, None)


async def test_shown_pictures_are_sized_before_replied_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, token = _app(tmp_path)
    replied = _save(app, "s1", picture(30, 60), "replied.png")
    shown = _save(app, "s1", picture(40, 20), "shown.png")
    async with _client(app, token) as client:
        item = await _post(
            client, {"type": "markdown", "text": "t"}, _block("s1", shown)
        )
        url = f"/api/inbox/{item['id']}"
        response = await client.post(
            f"{url}/blocks/{item['blocks'][0]['id']}",
            json={
                "reply": {
                    "attachments": [{"session_id": "s1", "attachment_id": replied}]
                }
            },
        )
        _make_old(app, item["id"], response.json()["item"]["blocks"])
        monkeypatch.setattr("waypoint.served_inbox.MAX_HEADER_READS", 1)
        served = (await client.get(url)).json()["item"]["blocks"]
    assert _size(served[1]["ref"]) == (40, 20)
    (ref,) = served[0]["reply"]["attachments"]
    assert _size(ref) == (None, None)


async def test_old_reply_is_served_sized_and_left_as_stored(tmp_path: Path) -> None:
    app, token = _app(tmp_path)
    shot = _save(app, "s1", picture(30, 60))
    async with _client(app, token) as client:
        item = await _post(client, {"type": "markdown", "text": "t"})
        url = f"/api/inbox/{item['id']}"
        replied = await client.post(
            f"{url}/blocks/{item['blocks'][0]['id']}",
            json={
                "reply": {"attachments": [{"session_id": "s1", "attachment_id": shot}]}
            },
        )
        _make_old(app, item["id"], replied.json()["item"]["blocks"])
        before = _rows(app)
        served = (await client.get(url)).json()["item"]
    (ref,) = served["blocks"][0]["reply"]["attachments"]
    assert _size(ref) == (30, 60)
    assert _rows(app) == before


@pytest.mark.parametrize("route", ["get", "list", "read", "submit"])
async def test_old_item_is_served_sized_and_left_as_stored(
    tmp_path: Path, route: str
) -> None:
    app, token = _app(tmp_path)
    shot = _save(app, "s1", picture(40, 20))
    async with _client(app, token) as client:
        item = await _old_item(app, client, ("s1", shot))
        before = _rows(app)
        if route == "get":
            response = await client.get(f"/api/inbox/{item['id']}")
            served = response.json()["item"]
        elif route == "list":
            served = (await client.get("/api/inbox")).json()["items"][0]
        elif route == "read":
            response = await client.post(f"/api/inbox/{item['id']}/read")
            served = response.json()["item"]
        else:
            response = await client.post(
                f"/api/inbox/{item['id']}/blocks/{item['blocks'][0]['id']}", json={}
            )
            served = response.json()["item"]
    assert _size(served["blocks"][0]["ref"]) == (40, 20)
    assert _rows(app) == before


def test_socket_frames_are_served_sized(tmp_path: Path) -> None:
    app, token = _app(tmp_path)
    shot = _save(app, "s1", picture(40, 20))
    runtime = app.state.context.runtime
    item = runtime.storage.create_inbox_item(
        from_session_id="s1",
        from_label=None,
        subject="s",
        blocks=[
            InboxAttachmentBlockInput(
                ref=InboxAttachmentRef(
                    session_id="s1",
                    attachment_id=shot,
                    filename="a.png",
                    kind=AttachmentKind.IMAGE,
                )
            )
        ],
    )
    drop_size(_sidecar(app, "s1", shot))
    with TestClient(app) as client:
        with client.websocket_connect(f"/ws/inbox/{item.id}?token={token}") as ws:
            hydrated = ws.receive_json()
    assert _size(hydrated["payload"]["item"]["blocks"][0]["ref"]) == (40, 20)


async def test_missing_and_unreadable_pictures_keep_no_size(tmp_path: Path) -> None:
    app, token = _app(tmp_path)
    gone = _save(app, "s1", picture(40, 20), "gone.png")
    broken = _save(app, "s1", picture(40, 20), "broken.png")
    async with _client(app, token) as client:
        item = await _old_item(app, client, ("s1", gone), ("s1", broken))
        store = app.state.context.runtime.attachments
        _stored(store, gone).unlink()
        _stored(store, broken).write_bytes(b"not a picture")
        response = await client.get(f"/api/inbox/{item['id']}")
    assert response.status_code == 200
    refs = [block["ref"] for block in response.json()["item"]["blocks"]]
    assert [_size(ref) for ref in refs] == [(None, None), (None, None)]


async def test_reads_are_bounded_across_sessions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, token = _app(tmp_path)
    refs = [
        (session_id, _save(app, session_id, picture(40, 20), f"{n}.png"))
        for n, session_id in enumerate(["s1", "s2", "s1"])
    ]
    async with _client(app, token) as client:
        item = await _old_item(app, client, *refs)
        monkeypatch.setattr("waypoint.served_inbox.MAX_HEADER_READS", 2)
        first = (await client.get(f"/api/inbox/{item['id']}")).json()["item"]
        second = (await client.get(f"/api/inbox/{item['id']}")).json()["item"]
    sizes = [_size(block["ref"]) for block in first["blocks"]]
    assert sizes == [(40, 20), (40, 20), (None, None)]
    # The first response recorded what it read, so the second reads the rest.
    assert [_size(block["ref"]) for block in second["blocks"]] == [(40, 20)] * 3


def test_store_sizes_refs_of_several_sessions(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    one = _save(app, "s1", picture(40, 20))
    two = _save(app, "s2", picture(8, 16))
    store = app.state.context.runtime.attachments
    assert store.picture_sizes_of([("s1", one), ("s2", two), ("s2", "0" * 32)], 0) == {
        ("s1", one): PictureSize(40, 20),
        ("s2", two): PictureSize(8, 16),
    }


class _Held(NamedTuple):
    # Set once the first sizing read is under way.
    entered: threading.Event
    # Set to let that read go on.
    release: threading.Event


def _hold_sizing(app: Any, monkeypatch: pytest.MonkeyPatch) -> _Held:
    """Keep the first sizing read in its thread until ``release`` is set."""
    store = app.state.context.runtime.attachments
    read = store.picture_sizes_of
    held = _Held(threading.Event(), threading.Event())

    def slow(*args: Any) -> Any:
        if not held.entered.is_set():
            held.entered.set()
            assert held.release.wait(10)
        return read(*args)

    monkeypatch.setattr(store, "picture_sizes_of", slow)
    return held


async def _reached(event: threading.Event) -> None:
    assert await asyncio.to_thread(event.wait, 10)


def _frames(queue: "asyncio.Queue[dict[str, Any]]") -> list[dict[str, Any]]:
    return [queue.get_nowait()["payload"] for _ in range(queue.qsize())]


async def test_a_newer_submit_is_never_followed_by_an_older_frame(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, token = _app(tmp_path)
    shot = _save(app, "s1", picture(40, 20))
    runtime = app.state.context.runtime
    async with _client(app, token) as client:
        item = await _old_item(app, client, ("s1", shot))
        queue = runtime.broadcast.subscribe_inbox(item["id"])
        url = f"/api/inbox/{item['id']}/blocks/{item['blocks'][0]['id']}"
        held = _hold_sizing(app, monkeypatch)
        first = asyncio.create_task(
            client.post(url, json={"reply": {"notes": "first"}})
        )
        await _reached(held.entered)
        await client.post(url, json={"reply": {"notes": "second"}})
        held.release.set()
        await first
    notes = [f["item"]["blocks"][0]["reply"]["notes"] for f in _frames(queue)]
    assert notes == ["second", "second"]


@pytest.mark.parametrize("route", ["list", "get"])
async def test_a_read_held_on_sizing_returns_what_is_stored_after_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    app, token = _app(tmp_path)
    shot = _save(app, "s1", picture(40, 20))
    async with _client(app, token) as client:
        item = await _old_item(app, client, ("s1", shot))
        url = "/api/inbox" if route == "list" else f"/api/inbox/{item['id']}"
        held = _hold_sizing(app, monkeypatch)
        read = asyncio.create_task(client.get(url))
        await _reached(held.entered)
        await client.delete(f"/api/inbox/{item['id']}")
        held.release.set()
        response = await read
    if route == "list":
        assert response.json()["items"] == []
    else:
        assert response.status_code == 404


async def test_no_frame_follows_the_deletion_of_an_item(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, token = _app(tmp_path)
    shot = _save(app, "s1", picture(40, 20))
    runtime = app.state.context.runtime
    async with _client(app, token) as client:
        item = await _old_item(app, client, ("s1", shot))
        queue = runtime.broadcast.subscribe_inbox(item["id"])
        held = _hold_sizing(app, monkeypatch)
        submit = asyncio.create_task(
            client.post(
                f"/api/inbox/{item['id']}/blocks/{item['blocks'][0]['id']}",
                json={"reply": {"notes": "n"}},
            )
        )
        await _reached(held.entered)
        await client.delete(f"/api/inbox/{item['id']}")
        held.release.set()
        response = await submit
    assert response.status_code == 200
    assert [frame["deleted"] for frame in _frames(queue)] == [True]
