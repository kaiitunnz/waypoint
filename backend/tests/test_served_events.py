"""A picture stored before sizes were recorded is served with its size, read from
its file once."""

import errno
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from picture_files import SVG, picture, rotated
from waypoint.api import create_app
from waypoint.attachments import AttachmentStore, PictureSize
from waypoint.pictures import PictureInfo, read_picture_info, replacing
from waypoint.runtime import SessionRuntime
from waypoint.schemas import (
    EventKind,
    EventRecord,
    SessionRecord,
    SessionSource,
    SessionStatus,
)
from waypoint.settings import Settings

UPLOADED = 1_000_000


def _app(tmp_path: Path) -> tuple[Any, SessionRuntime, str]:
    app = create_app(Settings(data_dir=tmp_path / "data"))
    context = app.state.context
    _session(context.runtime, tmp_path, "s1")
    return app, context.runtime, context.tokens.issue().token


def _session(runtime: SessionRuntime, tmp_path: Path, session_id: str) -> None:
    now = datetime.now(UTC)
    runtime.storage.create_session(
        SessionRecord(
            id=session_id,
            backend="claude_code",
            source=SessionSource.MANAGED,
            title="t",
            cwd=str(tmp_path),
            status=SessionStatus.IDLE,
            created_at=now,
            updated_at=now,
            last_event_at=now,
            raw_log_path=str(tmp_path / f"{session_id}.log"),
            structured_log_path=str(tmp_path / f"{session_id}.jsonl"),
        )
    )


def _folder(runtime: SessionRuntime, session_id: str = "s1") -> Path:
    return runtime.settings.attachments_dir / session_id


def _sidecar(runtime: SessionRuntime, attachment_id: str) -> dict[str, Any]:
    return json.loads((_folder(runtime) / f"{attachment_id}.json").read_text())


def _old_upload(
    runtime: SessionRuntime, data: bytes, name: str = "a.png", mime: str = "image/png"
) -> dict[str, Any]:
    """The spec of an upload as it was stored before pictures were sized."""
    spec = runtime.attachments.save("s1", data=data, filename=name, content_type=mime)
    path = _folder(runtime) / f"{spec.id}.json"
    recorded = _sidecar(runtime, spec.id)
    del recorded["width"], recorded["height"]
    path.write_text(json.dumps(recorded))
    os.utime(path, (UPLOADED, UPLOADED))
    return {
        key: value
        for key, value in spec.model_dump(mode="json").items()
        if key not in ("width", "height")
    }


def _post(runtime: SessionRuntime, *specs: dict[str, Any]) -> EventRecord:
    return runtime.storage.append_event(
        EventRecord(
            session_id="s1",
            ts=datetime.now(UTC),
            kind=EventKind.USER_INPUT,
            text="look",
            metadata={"attachments": list(specs)},
            sequence=runtime.storage.next_sequence("s1"),
        )
    )


async def _served(
    app: Any, token: str, session_id: str = "s1", query: str = ""
) -> list[list[dict[str, Any]]]:
    """Each served event's attachments."""
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(
            f"/api/sessions/{session_id}/events{query}",
            headers={"Authorization": f"Bearer {token}"},
        )
    assert response.status_code == 200
    return [event["metadata"]["attachments"] for event in response.json()["events"]]


def _sizes(served: list[list[dict[str, Any]]]) -> list[tuple[Any, Any]]:
    return [
        (spec.get("width"), spec.get("height")) for specs in served for spec in specs
    ]


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> list[PictureInfo | None]:
    """What each header read from here on gave."""
    seen: list[PictureInfo | None] = []

    def reading(source: Any) -> PictureInfo | None:
        seen.append(read_picture_info(source))
        return seen[-1]

    monkeypatch.setattr("waypoint.attachments.read_picture_info", reading)
    return seen


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["", "?cursor=0"])
async def test_an_old_picture_is_served_with_its_size(
    tmp_path: Path, query: str
) -> None:
    app, runtime, token = _app(tmp_path)
    spec = _old_upload(runtime, rotated(40, 20, 6), "photo.jpg", "image/jpeg")
    row = _post(runtime, spec)

    served = await _served(app, token, query=query)

    assert served == [[{**spec, "width": 20, "height": 40}]]
    # The stored row is not rewritten, and the upload keeps its time.
    assert runtime.storage.list_events("s1") == [row]
    ((listed, uploaded),) = runtime.attachments.entries("s1")
    assert (listed.width, listed.height, uploaded) == (20, 40, UPLOADED)


@pytest.mark.asyncio
async def test_each_file_is_read_once(
    tmp_path: Path, reads: list[PictureInfo | None]
) -> None:
    app, runtime, token = _app(tmp_path)
    shot = _old_upload(runtime, picture(30, 20))
    drawing = _old_upload(runtime, SVG, "a.svg", "image/svg+xml")
    reads.clear()
    _post(runtime, shot, drawing)
    _post(runtime, shot)

    first = await _served(app, token)
    again = await _served(app, token)

    assert len(reads) == 2
    assert first == again
    assert _sizes(first) == [(30, 20), (None, None), (30, 20)]
    # One with no size to give keeps its spec, and is not read again.
    assert first[0][1] == drawing
    assert _sidecar(runtime, drawing["id"])["width"] is None


@pytest.mark.asyncio
async def test_a_spec_that_needs_no_size_is_served_as_stored(
    tmp_path: Path, reads: list[PictureInfo | None]
) -> None:
    app, runtime, token = _app(tmp_path)
    sized = runtime.attachments.save(
        "s1", data=picture(30, 20), filename="a.png", content_type="image/png"
    ).model_dump(mode="json")
    notes = runtime.attachments.save(
        "s1", data=b"x", filename="a.txt", content_type="text/plain"
    ).model_dump(mode="json")
    reads.clear()
    _post(runtime, sized, notes)

    assert await _served(app, token) == [[sized, notes]]
    assert reads == []


@pytest.mark.asyncio
async def test_a_missing_file_leaves_its_spec(tmp_path: Path) -> None:
    app, runtime, token = _app(tmp_path)
    gone = _old_upload(runtime, picture(30, 20), "gone.png")
    unknown = {**gone, "id": "0" * 32}
    blob = _folder(runtime) / "gone.png"
    data = blob.read_bytes()
    blob.unlink()
    _post(runtime, gone, unknown)

    assert await _served(app, token) == [[gone, unknown]]

    # A file that was not there is not taken to have no size.
    blob.write_bytes(data)
    assert _sizes(await _served(app, token)) == [(30, 20), (None, None)]


@pytest.mark.asyncio
async def test_a_read_that_fails_is_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, runtime, token = _app(tmp_path)
    spec = _old_upload(runtime, picture(30, 20))
    _post(runtime, spec)

    def failing(_source: Any) -> PictureInfo | None:
        raise OSError(errno.EIO, "read failed")

    with monkeypatch.context() as patch:
        patch.setattr("waypoint.attachments.read_picture_info", failing)
        assert await _served(app, token) == [[spec]]

    assert _sizes(await _served(app, token)) == [(30, 20)]


def test_deleting_all_files_takes_each_sidecar_after_its_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = AttachmentStore(tmp_path)
    specs = [
        store.save("s1", data=b"x", filename=f"{at}.png", content_type="image/png")
        for at in range(2)
    ]
    blobs = {f"{spec.id}.json": tmp_path / "s1" / spec.filename for spec in specs}
    left_behind: list[bool] = []
    unlink = Path.unlink

    def watching(path: Path, missing_ok: bool = False) -> None:
        if blob := blobs.get(path.name):
            left_behind.append(blob.exists())
        unlink(path, missing_ok)

    iterdir = Path.iterdir

    def sidecars_first(path: Path) -> Iterator[Path]:
        # The order a file system may list them in, at its worst.
        return iter(sorted(iterdir(path), key=lambda child: child.suffix != ".json"))

    monkeypatch.setattr(Path, "unlink", watching)
    monkeypatch.setattr(Path, "iterdir", sidecars_first)
    store.discard_files("s1")

    assert left_behind == [False] * len(specs)


@pytest.mark.asyncio
async def test_a_missing_file_costs_none_of_the_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, runtime, token = _app(tmp_path)
    monkeypatch.setattr("waypoint.served_events.MAX_HEADER_READS", 1)
    there = _old_upload(runtime, picture(30, 20), "there.png")
    gone = _old_upload(runtime, picture(30, 20), "gone.png")
    (_folder(runtime) / "gone.png").unlink()
    _post(runtime, there)
    _post(runtime, gone)

    assert _sizes(await _served(app, token)) == [(30, 20), (None, None)]


@pytest.mark.asyncio
async def test_a_page_of_many_reads_a_bounded_number(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reads: list[PictureInfo | None],
) -> None:
    app, runtime, token = _app(tmp_path)
    monkeypatch.setattr("waypoint.served_events.MAX_HEADER_READS", 3)
    specs = [_old_upload(runtime, picture(10 + at, 10), f"{at}.png") for at in range(5)]
    reads.clear()
    for spec in specs:
        _post(runtime, spec)

    first = _sizes(await _served(app, token))
    assert len(reads) == 3
    # The newest first.
    assert first == [(None, None), (None, None), (12, 10), (13, 10), (14, 10)]

    second = _sizes(await _served(app, token))
    assert len(reads) == 5
    assert second == [(10 + at, 10) for at in range(5)]


@pytest.mark.asyncio
async def test_a_fork_is_served_the_sizes_after_the_source_goes(
    tmp_path: Path,
) -> None:
    app, runtime, token = _app(tmp_path)
    _session(runtime, tmp_path, "fork")
    _post(runtime, _old_upload(runtime, picture(30, 20)))
    await runtime.clone_transcript("s1", "fork")
    await runtime.delete("s1", force=True)

    assert _sizes(await _served(app, token, "fork")) == [(30, 20)]


@pytest.mark.asyncio
async def test_a_picture_deleted_while_it_is_read_leaves_no_sidecar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, runtime, token = _app(tmp_path)
    spec = _old_upload(runtime, picture(30, 20))
    _post(runtime, spec)

    @contextmanager
    def deleting(path: Path) -> Iterator[Path]:
        # The delete lands once the new sidecar is written and not yet in place.
        with replacing(path) as partial:
            yield partial
            runtime.attachments.delete("s1", spec["id"])

    monkeypatch.setattr("waypoint.attachments.replacing", deleting)
    await _served(app, token)

    assert list(_folder(runtime).iterdir()) == []


@pytest.mark.asyncio
async def test_a_session_deleted_while_it_is_sized_leaves_no_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, runtime, _ = _app(tmp_path)
    _post(runtime, _old_upload(runtime, picture(30, 20)))
    events = runtime.storage.list_events("s1")
    sizes = runtime.attachments.picture_sizes

    def then_delete(*args: Any) -> dict[str, PictureSize]:
        runtime.storage.delete_session("s1")
        return sizes(*args)

    monkeypatch.setattr(runtime.attachments, "picture_sizes", then_delete)
    await runtime.served_events.serve("s1", events)

    assert not _folder(runtime).exists()
