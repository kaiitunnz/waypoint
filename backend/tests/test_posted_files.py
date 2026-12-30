"""Files an agent posts into its conversation (``waypoint sessions post-files``)."""

import asyncio
import errno
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from typer.testing import CliRunner

from claude_tty_transcripts import FedSource, jsonl, use
from cli_output import error_text
from picture_files import picture
from waypoint import attachments as attachments_module
from waypoint import runtime as runtime_module
from waypoint.api import MAX_CAPTION_CHARS, MAX_POSTED_FILES, create_app
from waypoint.backends.claude_tty import tailer as tailer_module
from waypoint.backends.claude_tty.byte_source import TranscriptRead
from waypoint.backends.claude_tty.plugin import (
    ClaudeTtyPlugin,
    _run_tailer_after,
    _TailerRun,
)
from waypoint.backends.claude_tty.tailer import TranscriptTailer
from waypoint.backends.opencode.plugin import OpenCodePlugin
from waypoint.cli import app as cli_app
from waypoint.client import WaypointClient
from waypoint.runtime import SessionRuntime
from waypoint.schemas import EventRecord, SessionRecord, SessionSource, SessionStatus
from waypoint.settings import Settings

PNG = picture(40, 30)
# The stored event, which web-core's tests classify.
FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "packages/web-core/src/session/postedFiles.fixtures.json"
)


def _app(tmp_path: Path, **settings: Any) -> tuple[Any, SessionRuntime, str]:
    app = create_app(Settings(data_dir=tmp_path / "data", **settings))
    context = app.state.context
    return app, context.runtime, context.tokens.issue().token


def _session(
    runtime: SessionRuntime,
    tmp_path: Path,
    session_id: str = "s1",
    backend: str = "claude_code",
    **fields: Any,
) -> str:
    now = datetime.now(UTC)
    runtime.storage.create_session(
        SessionRecord(
            id=session_id,
            backend=backend,
            source=SessionSource.MANAGED,
            title="t",
            cwd=str(tmp_path),
            created_at=now,
            updated_at=now,
            last_event_at=now,
            raw_log_path=str(tmp_path / f"{session_id}.log"),
            structured_log_path=str(tmp_path / f"{session_id}.jsonl"),
            **{
                "status": SessionStatus.IDLE,
                "transport": runtime.registry.get(backend).transport_id,
                **fields,
            },
        )
    )
    return session_id


@asynccontextmanager
async def _client(app: Any, token: str) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={"Authorization": f"Bearer {token}"},
    ) as client:
        yield client


def _parts(*files: tuple[str, bytes]) -> list[tuple[str, tuple[str, bytes]]]:
    return [("files", (name, data)) for name, data in files]


async def _post(
    app: Any,
    token: str,
    *files: tuple[str, bytes],
    session_id: str = "s1",
    caption: str | None = None,
) -> httpx.Response:
    async with _client(app, token) as client:
        return await client.post(
            f"/api/sessions/{session_id}/posted-files",
            files=_parts(*files),
            data={"caption": caption} if caption is not None else None,
        )


def _events(runtime: SessionRuntime, session_id: str = "s1") -> list[EventRecord]:
    return runtime.storage.list_events(session_id)


def _files(runtime: SessionRuntime, session_id: str = "s1") -> list[str]:
    return sorted(spec.filename for spec, _ in runtime.attachments.entries(session_id))


async def test_one_post_is_one_sent_files_event_in_the_order_given(
    tmp_path: Path,
) -> None:
    app, runtime, token = _app(tmp_path)
    _session(runtime, tmp_path)

    response = await _post(
        app, token, ("chart.png", PNG), ("notes.txt", b"hello"), ("chart.png", PNG)
    )

    assert response.status_code == 200, response.text
    assert response.json()["shown_in_chat"] is True
    (event,) = _events(runtime)
    names = ["chart.png", "notes.txt", "chart (1).png"]
    assert [spec["filename"] for spec in response.json()["attachments"]] == names
    assert [spec["filename"] for spec in event.metadata["attachments"]] == names
    assert event.metadata["payload"]["input"] == {"files": names}


async def test_the_stored_event_is_the_one_web_core_is_tested_with(
    tmp_path: Path,
) -> None:
    app, runtime, token = _app(tmp_path)
    _session(runtime, tmp_path)
    await _post(
        app,
        token,
        ("chart.png", PNG),
        ("report.pdf", b"%PDF-1.4"),
        caption="  After the fix  ",
    )

    (event,) = _events(runtime)
    # Ids and sizes differ from run to run.
    metadata = json.loads(
        json.dumps(event.metadata).replace(event.metadata["item_id"], "posted-files-0")
    )
    for n, spec in enumerate(metadata["attachments"]):
        spec.update(id=f"attachment-{n}", size=0)
    expected = json.loads(FIXTURE.read_text())
    assert (event.kind, event.text, metadata) == (
        expected["kind"],
        expected["text"],
        expected["metadata"],
    )


async def test_an_empty_caption_is_left_out(tmp_path: Path) -> None:
    app, runtime, token = _app(tmp_path)
    _session(runtime, tmp_path)

    await _post(app, token, ("a.txt", b"a"), caption="   ")

    (event,) = _events(runtime)
    assert event.metadata["payload"]["input"] == {"files": ["a.txt"]}


@pytest.mark.parametrize("status", [SessionStatus.RUNNING, SessionStatus.IDLE])
async def test_a_post_leaves_the_status_and_counts_as_unread(
    tmp_path: Path, status: SessionStatus
) -> None:
    app, runtime, token = _app(tmp_path)
    _session(runtime, tmp_path, status=status)
    before = runtime.storage.get_session("s1")
    assert before is not None

    await _post(app, token, ("a.txt", b"a"))

    after = runtime.storage.get_session("s1")
    assert after is not None
    assert after.status == status
    assert after.last_event_at > before.last_event_at
    assert after.read_at == before.read_at
    (event,) = _events(runtime)
    assert "status" not in event.metadata


async def test_posted_files_are_kept_and_listed(tmp_path: Path) -> None:
    app, runtime, token = _app(tmp_path, attachment_orphan_ttl_seconds=0)
    _session(runtime, tmp_path)
    await _post(app, token, ("a.txt", b"a"), ("b.png", PNG))

    async with _client(app, token) as client:
        # Listing sweeps the orphans first.
        listed = await client.get("/api/sessions/s1/attachments")

    assert sorted((f["filename"], f["pinned"]) for f in listed.json()) == [
        ("a.txt", True),
        ("b.png", True),
    ]


async def test_a_fork_has_the_event_and_the_files(tmp_path: Path) -> None:
    app, runtime, token = _app(tmp_path)
    _session(runtime, tmp_path, "src")
    _session(runtime, tmp_path, "fork")
    await _post(app, token, ("a.txt", b"a"), session_id="src", caption="c")

    await runtime.clone_transcript("src", "fork")
    await runtime.delete("src", force=True)

    (event,) = _events(runtime, "fork")
    assert event.metadata["payload"]["input"]["caption"] == "c"
    (spec,) = event.metadata["attachments"]
    resolved = runtime.attachments.resolve("fork", spec["id"])
    assert resolved is not None
    assert resolved[1].read_bytes() == b"a"


@pytest.mark.parametrize(
    ("files", "caption", "status", "says"),
    [
        (
            [("ok.txt", b"ok"), ("big.bin", b"x" * 101)],
            None,
            413,
            "big.bin exceeds 100 byte limit",
        ),
        (
            [(f"{n}.txt", b"x") for n in range(MAX_POSTED_FILES + 1)],
            None,
            422,
            f"at most {MAX_POSTED_FILES} files",
        ),
        (
            [("ok.txt", b"ok")],
            "c" * (MAX_CAPTION_CHARS + 1),
            422,
            f"over {MAX_CAPTION_CHARS} characters",
        ),
    ],
)
async def test_a_refused_post_leaves_nothing(
    tmp_path: Path,
    files: list[tuple[str, bytes]],
    caption: str | None,
    status: int,
    says: str,
) -> None:
    app, runtime, token = _app(tmp_path, max_upload_bytes=100)
    _session(runtime, tmp_path)

    response = await _post(app, token, *files, caption=caption)

    assert response.status_code == status
    assert says in response.json()["detail"]
    assert _events(runtime) == []
    assert _files(runtime) == []


async def test_the_most_files_and_longest_caption_are_accepted(tmp_path: Path) -> None:
    app, runtime, token = _app(tmp_path, max_upload_bytes=100)
    _session(runtime, tmp_path)

    response = await _post(
        app,
        token,
        *[(f"{n}.txt", b"x" * 100) for n in range(MAX_POSTED_FILES)],
        caption="c" * MAX_CAPTION_CHARS,
    )

    assert response.status_code == 200, response.text
    assert len(response.json()["attachments"]) == MAX_POSTED_FILES


def _stored(runtime: SessionRuntime) -> list[str]:
    """Every file kept for ``s1`` but the indexes, listed or not."""
    folder = runtime.attachments._session_dir("s1")
    return sorted(
        path.name for path in folder.iterdir() if not path.name.startswith("_")
    )


def _fill_disk_while_writing(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    opened = Path.open

    def open_(path: Path, *args: Any, **kwargs: Any) -> Any:
        handle = opened(path, *args, **kwargs)
        if path.name == name and args == ("xb",):
            write = handle.write

            def partly(data: bytes) -> None:
                write(data[:1])
                raise OSError(errno.ENOSPC, "No space left on device")

            handle.write = partly
        return handle

    monkeypatch.setattr(Path, "open", open_)


@pytest.mark.parametrize("step", ["write", "sidecar", "pin", "session", "event"])
async def test_a_post_that_fails_leaves_no_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    app, runtime, token = _app(tmp_path)
    _session(runtime, tmp_path)
    full = OSError(errno.ENOSPC, "No space left on device")
    match step:
        case "write":
            _fill_disk_while_writing(monkeypatch, "b.txt")
        case "sidecar":
            replace = attachments_module._write_atomic

            def fail_on_b(path: Path, data: bytes) -> None:
                if b'"b.txt"' in data:
                    raise full
                replace(path, data)

            monkeypatch.setattr(attachments_module, "_write_atomic", fail_on_b)
        case "pin":
            monkeypatch.setattr(
                runtime.attachments, "mark_pinned", MagicMock(side_effect=[None, full])
            )
        case "session":
            save = runtime._save_posted_files

            def save_then_fail(session_id: str, files: Any) -> Any:
                specs = save(session_id, files)
                monkeypatch.setattr(
                    runtime.storage, "get_session", MagicMock(side_effect=full)
                )
                return specs

            monkeypatch.setattr(runtime, "_save_posted_files", save_then_fail)
        case "event":
            monkeypatch.setattr(
                runtime.storage, "append_event", MagicMock(side_effect=full)
            )

    with pytest.raises(OSError):
        await _post(app, token, ("a.txt", b"a"), ("b.txt", b"bb"))

    assert _events(runtime) == []
    assert _stored(runtime) == []


async def test_a_stored_post_keeps_its_files_when_publishing_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, runtime, token = _app(tmp_path)
    _session(runtime, tmp_path)
    monkeypatch.setattr(
        runtime, "_publish_event", AsyncMock(side_effect=RuntimeError("no socket"))
    )

    with pytest.raises(RuntimeError):
        await _post(app, token, ("a.txt", b"a"))

    (event,) = _events(runtime)
    (spec,) = event.metadata["attachments"]
    assert runtime.attachments.resolve("s1", spec["id"]) is not None


async def test_a_session_that_does_not_exist_takes_nothing(tmp_path: Path) -> None:
    app, runtime, token = _app(tmp_path)

    response = await _post(app, token, ("a.txt", b"a"), session_id="nope")

    assert response.status_code == 404
    assert response.json()["detail"] == "session not found"
    assert _files(runtime, "nope") == []


async def test_a_session_deleted_during_a_post_keeps_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, runtime, token = _app(tmp_path)
    _session(runtime, tmp_path)
    save = runtime._save_posted_files

    def save_then_delete(session_id: str, files: Any) -> Any:
        specs = save(session_id, files)
        runtime.storage.delete_session(session_id)
        return specs

    monkeypatch.setattr(runtime, "_save_posted_files", save_then_delete)

    response = await _post(app, token, ("a.txt", b"a"))

    assert response.status_code == 404
    assert _events(runtime) == []
    assert _files(runtime) == []


async def test_a_terminal_only_session_is_told_apart(tmp_path: Path) -> None:
    app, runtime, token = _app(tmp_path)
    _session(runtime, tmp_path, transport="tmux")

    response = await _post(app, token, ("a.txt", b"a"))

    assert response.json()["shown_in_chat"] is False
    assert _files(runtime) == ["a.txt"]


# ─── claude_tty: the transcript is read after the fact ───


def _record(call_id: str, command: str) -> bytes:
    return jsonl(use(call_id, "Bash", {"command": command}, msg=f"msg-{call_id}"))


def _tailer(runtime: SessionRuntime, source: Any) -> TranscriptTailer:
    """A tailer with no pane to look at."""
    tailer = TranscriptTailer(
        session_id="s1", source=source, runtime=runtime, plugin=MagicMock()
    )
    tailer.dialogs = MagicMock(
        adopt_open_cards=MagicMock(), poll=AsyncMock(), close=AsyncMock()
    )
    tailer._switch_back = MagicMock()
    return tailer


def _plugin(runtime: SessionRuntime) -> ClaudeTtyPlugin:
    plugin = runtime.registry.resolve("claude_code", "claude_tty")
    assert isinstance(plugin, ClaudeTtyPlugin)
    return plugin


@asynccontextmanager
async def _running(
    runtime: SessionRuntime,
    tailer: TranscriptTailer,
    after: asyncio.Task[None] | None = None,
) -> AsyncIterator[asyncio.Task[None]]:
    """Run ``tailer`` as the plugin's tailer of ``s1``."""
    run = tailer.run() if after is None else _run_tailer_after(after, tailer)
    task = asyncio.create_task(run)
    tailers = _plugin(runtime)._tailers
    tailers["s1"] = _TailerRun(tailer, task)
    try:
        yield task
    finally:
        del tailers["s1"]
        task.cancel()
        await asyncio.wait({task})


def _tty_session(runtime: SessionRuntime, tmp_path: Path) -> None:
    _session(
        runtime,
        tmp_path,
        backend="claude_code",
        transport="claude_tty",
        status=SessionStatus.RUNNING,
        transport_state={"thread_id": "th", "tmux_pane": "%0"},
    )


async def _wait_until_primed(tailer: TranscriptTailer) -> None:
    async with asyncio.timeout(5):
        while not tailer._primed:
            await asyncio.sleep(0)


async def _finish(event: asyncio.Event) -> None:
    await event.wait()


def _commands(runtime: SessionRuntime) -> list[str]:
    return [
        (
            event.metadata["tool_name"]
            if event.metadata["tool_name"] != "Bash"
            else json.loads(event.text.partition("\n")[2])["command"]
        )
        for event in _events(runtime)
    ]


async def test_a_post_waits_for_the_tty_transcript(tmp_path: Path) -> None:
    app, runtime, token = _app(tmp_path)
    _tty_session(runtime, tmp_path)
    source = FedSource()
    tailer = _tailer(runtime, source)
    async with _running(runtime, tailer):
        await _wait_until_primed(tailer)
        # Written after the loop's last read, as the shell call that runs the
        # command is.
        source.feed(_record("t1", "waypoint sessions post-files a.txt"))

        response = await _post(app, token, ("a.txt", b"a"))

    assert response.json()["shown_in_chat"] is True
    assert _commands(runtime) == [
        "waypoint sessions post-files a.txt",
        "SendUserFile",
    ]


class _SlowSource(FedSource):
    """A source whose next read waits for ``go``."""

    def __init__(self) -> None:
        super().__init__()
        self.go = asyncio.Event()
        self.go.set()
        self.reading = asyncio.Event()
        self.loop = asyncio.get_running_loop()

    def read_from(
        self, offset: int, *, metadata_only: bool = False, force: bool = False
    ) -> TranscriptRead:
        read = super().read_from(offset, metadata_only=metadata_only, force=force)
        self.loop.call_soon_threadsafe(self.reading.set)
        asyncio.run_coroutine_threadsafe(self.go.wait(), self.loop).result(timeout=5)
        return read


async def test_settling_during_a_read_waits_for_the_next_one(tmp_path: Path) -> None:
    app, runtime, _ = _app(tmp_path)
    _tty_session(runtime, tmp_path)
    source = _SlowSource()
    tailer = _tailer(runtime, source)
    async with _running(runtime, tailer):
        await _wait_until_primed(tailer)
        source.go.clear()
        source.reading.clear()
        source.feed(_record("t1", "first"))
        async with asyncio.timeout(5):
            await source.reading.wait()
        # The read in progress took the file as it was before this record.
        source.feed(_record("t2", "second"))
        settled = asyncio.create_task(_plugin(runtime).settle_transcript("s1"))
        await asyncio.sleep(0)
        source.go.set()
        async with asyncio.timeout(5):
            await settled

    # Each record once, and both by the time settle returned.
    assert _commands(runtime) == ["first", "second"]


class _FailingSource(FedSource):
    def __init__(self) -> None:
        super().__init__()
        self.fail = False

    def read_from(
        self, offset: int, *, metadata_only: bool = False, force: bool = False
    ) -> TranscriptRead:
        if self.fail:
            raise RuntimeError("read failed")
        return super().read_from(offset, metadata_only=metadata_only, force=force)


async def test_settle_returns_when_the_read_raises(tmp_path: Path) -> None:
    app, runtime, _ = _app(tmp_path)
    _tty_session(runtime, tmp_path)
    source = _FailingSource()
    tailer = _tailer(runtime, source)
    async with _running(runtime, tailer) as task:
        await _wait_until_primed(tailer)
        source.fail = True
        async with asyncio.timeout(5):
            await _plugin(runtime).settle_transcript("s1")
            await task
            # A finished tailer keeps nobody waiting.
            await _plugin(runtime).settle_transcript("s1")


async def test_settle_returns_when_the_tailer_is_torn_down(tmp_path: Path) -> None:
    app, runtime, _ = _app(tmp_path)
    _tty_session(runtime, tmp_path)
    source = _SlowSource()
    tailer = _tailer(runtime, source)
    async with _running(runtime, tailer) as task:
        await _wait_until_primed(tailer)
        source.go.clear()
        source.reading.clear()
        async with asyncio.timeout(5):
            await source.reading.wait()
        settled = asyncio.create_task(_plugin(runtime).settle_transcript("s1"))
        await asyncio.sleep(0)

        task.cancel()
        source.go.set()

        async with asyncio.timeout(5):
            await settled


class _UnforcedSource(FedSource):
    """Once primed, a source that reads only when forced, as a remote one does
    between its polls."""

    def __init__(self) -> None:
        super().__init__()
        self.primed = False

    def read_from(
        self, offset: int, *, metadata_only: bool = False, force: bool = False
    ) -> TranscriptRead:
        if self.primed and not force:
            return TranscriptRead(observed=False)
        self.primed = True
        return super().read_from(offset, metadata_only=metadata_only, force=force)


async def test_settle_forces_a_read_past_a_sources_cadence(tmp_path: Path) -> None:
    app, runtime, _ = _app(tmp_path)
    _tty_session(runtime, tmp_path)
    source = _UnforcedSource()
    tailer = _tailer(runtime, source)
    async with _running(runtime, tailer):
        await _wait_until_primed(tailer)
        source.feed(_record("t1", "first"))
        async with asyncio.timeout(5):
            await _plugin(runtime).settle_transcript("s1")
        assert _commands(runtime) == ["first"]


class _ChunkedSource(FedSource):
    """A backlog handed over one chunk per read."""

    def __init__(self) -> None:
        super().__init__()
        self.chunks: list[bytes] = []
        self.size = 0

    def read_from(
        self, offset: int, *, metadata_only: bool = False, force: bool = False
    ) -> TranscriptRead:
        data = self.chunks.pop(0) if self.chunks and not metadata_only else b""
        self.size += len(data)
        return TranscriptRead(observed=True, data=data, size=self.size, identity=(1, 1))


async def test_settle_waits_for_a_backlog_to_be_read_to_its_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, runtime, _ = _app(tmp_path)
    _tty_session(runtime, tmp_path)
    source = _ChunkedSource()
    tailer = _tailer(runtime, source)
    async with _running(runtime, tailer):
        await _wait_until_primed(tailer)
        # Every read is now a full one, so more may wait.
        monkeypatch.setattr(tailer_module, "READ_LIMIT", 1)
        source.chunks = [_record("t1", "first"), _record("t2", "second")]
        async with asyncio.timeout(5):
            await _plugin(runtime).settle_transcript("s1")
        assert _commands(runtime) == ["first", "second"]


async def test_settling_a_tailer_that_follows_another_waits_for_both(
    tmp_path: Path,
) -> None:
    app, runtime, _ = _app(tmp_path)
    _tty_session(runtime, tmp_path)
    old_done = asyncio.Event()
    previous = asyncio.create_task(_finish(old_done))
    source = FedSource()
    source.feed(_record("t1", "first"))
    tailer = _tailer(runtime, source)
    async with _running(runtime, tailer, previous):
        settled = asyncio.create_task(_plugin(runtime).settle_transcript("s1"))
        await asyncio.sleep(0.05)
        assert not settled.done()
        old_done.set()
        async with asyncio.timeout(5):
            await settled
        assert _commands(runtime) == ["first"]


async def test_a_silent_transcript_holds_neither_the_post_nor_the_tailer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, runtime, token = _app(tmp_path)
    _tty_session(runtime, tmp_path)
    source = _SlowSource()
    tailer = _tailer(runtime, source)
    monkeypatch.setattr(runtime_module, "_SETTLE_TRANSCRIPT_TIMEOUT_SECONDS", 0.05)
    async with _running(runtime, tailer) as task:
        await _wait_until_primed(tailer)
        source.go.clear()
        source.reading.clear()
        async with asyncio.timeout(5):
            await source.reading.wait()
            response = await _post(app, token, ("a.txt", b"a"))
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(tailer.next_read(), 0.05)
        source.go.set()
        source.feed(_record("t1", "first"))
        async with asyncio.timeout(5):
            await _plugin(runtime).settle_transcript("s1")
        assert not task.done()

    assert response.status_code == 200
    assert _commands(runtime) == ["SendUserFile", "first"]


# ─── which session a shell is in ───


async def test_a_shell_of_opencode_names_its_session(tmp_path: Path) -> None:
    app, runtime, token = _app(tmp_path)
    plugin = runtime.registry.get("opencode")
    assert isinstance(plugin, OpenCodePlugin)
    adapter = MagicMock()
    adapter.waypoint_session_id = {"ses_root": "s1"}.get
    plugin._adapters[(None, "/w", (), ())] = adapter
    try:
        async with _client(app, token) as client:
            found = await client.get("/api/backends/opencode/shell-sessions/ses_root")
            assert found.json() == {"session_id": "s1"}
            for path in ("opencode/shell-sessions/ses_other", "codex/shell-sessions/x"):
                missing = await client.get(f"/api/backends/{path}")
                assert missing.status_code == 404
    finally:
        plugin._adapters.clear()


# ─── the CLI ───


class _Server:
    def __init__(self, *, shown_in_chat: bool = True) -> None:
        self.shown_in_chat = shown_in_chat
        self.requests: list[tuple[str, str, bytes]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = request.read()
        self.requests.append((request.method, request.url.path, body))
        match request.url.path:
            case "/api/backends":
                return httpx.Response(
                    200,
                    json={
                        "backends": [
                            {"id": "codex", "capabilities": {}},
                            {
                                "id": "opencode",
                                "capabilities": {
                                    "shell_session_env_var": "OPENCODE_SESSION_ID"
                                },
                            },
                        ]
                    },
                )
            case "/api/backends/opencode/shell-sessions/ses_root":
                return httpx.Response(200, json={"session_id": "from-opencode"})
            case path if path.endswith("/posted-files"):
                return httpx.Response(
                    200,
                    json={"attachments": [], "shown_in_chat": self.shown_in_chat},
                )
        return httpx.Response(404, json={"detail": "no session runs that shell"})

    def posted_to(self) -> list[str]:
        return [
            path for method, path, _ in self.requests if path.endswith("posted-files")
        ]


def _run_cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    server: _Server,
    *args: str,
    env: dict[str, str] | None = None,
) -> Any:
    def client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(
            transport=httpx.MockTransport(server.handler), base_url="http://t"
        )
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", client)
    monkeypatch.delenv("OPENCODE_SESSION_ID", raising=False)
    for name, value in (env or {}).items():
        monkeypatch.setenv(name, value)
    config = tmp_path / "waypoint.yaml"
    config.write_text(f"data_dir: {tmp_path / 'cli-data'}\n")
    return CliRunner().invoke(
        cli_app, ["--config", str(config), "sessions", "post-files", *args]
    )


@pytest.fixture
def two_files(tmp_path: Path) -> tuple[str, str]:
    (tmp_path / "b.txt").write_text("b")
    (tmp_path / "a.png").write_bytes(PNG)
    return str(tmp_path / "b.txt"), str(tmp_path / "a.png")


def test_cli_posts_every_file_at_once_to_its_own_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, two_files: tuple[str, str]
) -> None:
    server = _Server()

    result = _run_cli(
        tmp_path,
        monkeypatch,
        server,
        *two_files,
        "--caption",
        "look",
        env={"WAYPOINT_SESSION_ID": "s1", "OPENCODE_SESSION_ID": "ses_root"},
    )

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {"attachments": [], "shown_in_chat": True}
    assert server.posted_to() == ["/api/sessions/s1/posted-files"]
    ((method, _, body),) = server.requests
    assert method == "POST"
    assert body.index(b'filename="b.txt"') < body.index(b'filename="a.png"')
    assert b"look" in body


def test_cli_finds_an_opencode_shell_s_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, two_files: tuple[str, str]
) -> None:
    server = _Server()

    result = _run_cli(
        tmp_path,
        monkeypatch,
        server,
        *two_files,
        env={"OPENCODE_SESSION_ID": "ses_root"},
    )

    assert result.exit_code == 0, result.output
    assert server.posted_to() == ["/api/sessions/from-opencode/posted-files"]


def test_cli_says_where_the_files_are_without_a_chat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, two_files: tuple[str, str]
) -> None:
    result = _run_cli(
        tmp_path,
        monkeypatch,
        _Server(shown_in_chat=False),
        *two_files,
        env={"WAYPOINT_SESSION_ID": "s1"},
    )

    assert "Session files" in json.loads(result.stdout)["note"]


@pytest.mark.parametrize("env", [{}, {"OPENCODE_SESSION_ID": "ses_elsewhere"}])
def test_cli_outside_a_session_says_so_and_sends_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    two_files: tuple[str, str],
    env: dict[str, str],
) -> None:
    server = _Server()

    result = _run_cli(tmp_path, monkeypatch, server, *two_files, env=env)

    assert result.exit_code == 1
    assert "no Waypoint session found for this shell" in result.output
    assert server.posted_to() == []


@pytest.mark.parametrize(
    ("bad", "says"),
    [
        ("missing.txt", "does not exist"),
        (".", "is a directory"),
        ("/dev/null", "is not a regular file"),
    ],
)
def test_cli_refuses_the_whole_post_for_one_bad_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    two_files: tuple[str, str],
    bad: str,
    says: str,
) -> None:
    server = _Server()

    result = _run_cli(
        tmp_path,
        monkeypatch,
        server,
        two_files[0],
        str(tmp_path / bad),
        env={"WAYPOINT_SESSION_ID": "s1"},
    )

    assert result.exit_code == 2
    assert says in error_text(result.output)
    assert server.requests == []
