"""No event a client gets holds a picture's bytes: each agent's tool results, on
every path that produces or serves them."""

import asyncio
import errno
import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
from openai_codex.generated.v2_all import Turn

from picture_files import SVG, b64, picture, rotated
from waypoint.api import create_app
from waypoint.backends.claude_code.adapter import (
    ClaudeCliAdapter,
    ClaudeSessionState,
)
from waypoint.backends.claude_code.history import convert_transcript_records
from waypoint.backends.claude_code.normalize import split_result_pictures
from waypoint.backends.claude_tty.normalize import TranscriptNormalizer
from waypoint.backends.codex.adapter import (
    CodexAppServerAdapter,
    CodexSessionState,
)
from waypoint.backends.codex.history import turns_to_events
from waypoint.backends.codex.pictures import split_result_pictures as split_codex
from waypoint.backends.opencode import normalize as opencode
from waypoint.backends.pictures import InlinePicture, data_url_picture
from waypoint.runtime import SessionRuntime
from waypoint.schemas import (
    EventKind,
    EventRecord,
    SessionRecord,
    SessionSource,
    SessionStatus,
)
from waypoint.settings import Settings

SHOT = picture(1200, 800)
OTHER = picture(40, 30, "JPEG")
DATA_URL = f"data:image/png;base64,{b64(SHOT)}"


def _image_block(data: bytes, mime: str = "image/png") -> dict[str, Any]:
    return {
        "type": "image",
        "source": {"type": "base64", "media_type": mime, "data": b64(data)},
    }


MIXED = [
    {"type": "text", "text": "before"},
    _image_block(SHOT),
    {"type": "text", "text": "between"},
    _image_block(OTHER, "image/jpeg"),
    {"type": "text", "text": "after"},
]
MIXED_TEXT = "before\n[image]\nbetween\n[image]\nafter"


def _tool_result(content: list[Any], tool_use_id: str = "toolu_1") -> dict[str, Any]:
    return {"type": "tool_result", "tool_use_id": tool_use_id, "content": content}


def _user_record(content: list[Any]) -> dict[str, Any]:
    return {
        "type": "user",
        "uuid": "u1",
        "timestamp": "2026-12-01T00:00:00.000Z",
        "message": {"role": "user", "content": [_tool_result(content)]},
    }


def _app(tmp_path: Path) -> tuple[Any, SessionRuntime, str]:
    app = create_app(Settings(data_dir=tmp_path / "data"))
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
            status=SessionStatus.IDLE,
            created_at=now,
            updated_at=now,
            last_event_at=now,
            raw_log_path=str(tmp_path / f"{session_id}.log"),
            structured_log_path=str(tmp_path / f"{session_id}.jsonl"),
            **fields,
        )
    )
    return session_id


async def _emit_result(
    runtime: SessionRuntime, content: list[Any], session_id: str = "s1"
) -> None:
    await runtime._emit_adapter_event(
        session_id,
        EventKind.TOOL_RESULT,
        "old",
        {"payload": _tool_result(content)},
        None,
    )


async def _emit_tty(runtime: SessionRuntime, content: list[Any]) -> None:
    """Emit ``content`` as the claude_tty tailer reads it."""
    for read in TranscriptNormalizer().process_record(_user_record(content)):
        await runtime._emit_adapter_event(
            "s1", read.kind, read.text, read.metadata, read.status
        )


def _client(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    )


def _stored(runtime: SessionRuntime, session_id: str = "s1") -> list[EventRecord]:
    return runtime.storage.list_events(session_id)


def _assert_clean(events: list[EventRecord], *data: bytes) -> None:
    dumped = json.dumps([event.model_dump(mode="json") for event in events])
    for blob in data or (SHOT, OTHER):
        assert b64(blob) not in dumped


def _assert_pictures(
    runtime: SessionRuntime, session_id: str, event: EventRecord, *sizes: Any
) -> None:
    specs = event.metadata["attachments"]
    assert [(spec["width"], spec["height"]) for spec in specs] == list(sizes)
    assert {spec["origin"] for spec in specs} == {"tool_result"}
    for spec in specs:
        assert runtime.attachments.resolve(session_id, spec["id"]) is not None
    assert runtime.attachments.entries(session_id) == []


# ─── what each agent's results hold ───


def test_claude_images_give_way_to_placeholders_in_order() -> None:
    block = _tool_result(MIXED)
    split = split_result_pictures({"payload": block, "item_id": "toolu_1"})

    assert split is not None
    assert split.text == MIXED_TEXT
    assert [p.mime for p in split.pictures] == ["image/png", "image/jpeg"]
    assert [p.encoded for p in split.pictures] == [b64(SHOT), b64(OTHER)]
    assert split.metadata["item_id"] == "toolu_1"
    assert [
        c.get("waypoint_picture", False) for c in split.metadata["payload"]["content"]
    ] == [
        False,
        True,
        False,
        True,
        False,
    ]
    # The event it read is left as it was.
    assert block["content"][1]["source"]["data"] == b64(SHOT)


@pytest.mark.parametrize(
    "content",
    [
        "a string result",
        [{"type": "text", "text": "plain"}],
        [{"type": "image", "source": {"type": "url", "url": "https://x/y.png"}}],
        [{"type": "tool_reference", "tool_name": "x"}],
    ],
)
def test_claude_results_without_picture_bytes_are_left_alone(content: Any) -> None:
    assert split_result_pictures({"payload": {"content": content}}) is None


def _codex(item: dict[str, Any]) -> Any:
    return split_codex("text", {"payload": {"item": item}})


def test_codex_mcp_images_resources_and_repeats_are_taken_out() -> None:
    item = {
        "type": "mcpToolCall",
        "result": {
            "content": [
                {"type": "text", "text": "shot"},
                {"type": "image", "data": b64(SHOT), "mimeType": "image/png"},
                {
                    "type": "resource",
                    "resource": {"blob": b64(OTHER), "mimeType": "image/jpeg"},
                },
            ],
            "structuredContent": {
                "result": [{"type": "image", "data": b64(SHOT)}],
                "url": DATA_URL,
                "raw": b64(OTHER),
                "kept": "value",
            },
            "_meta": {"preview": f"data:image/png;base64,{b64(picture(2, 2))}"},
        },
    }
    split = _codex(item)

    dumped = json.dumps(split.metadata)
    for blob in (SHOT, OTHER, picture(2, 2)):
        assert b64(blob) not in dumped
    assert [p.encoded for p in split.pictures] == [
        b64(SHOT),
        b64(OTHER),
        b64(picture(2, 2)),
    ]
    result = split.metadata["payload"]["item"]["result"]
    assert result["structuredContent"]["kept"] == "value"
    assert result["content"][1]["text"] == "[image]"
    assert split.text == "text"


def test_codex_dynamic_function_and_stored_generated_images() -> None:
    dynamic = _codex(
        {
            "type": "dynamicToolCall",
            "contentItems": [
                {"type": "inputText", "text": "one"},
                {"type": "inputImage", "imageUrl": DATA_URL},
                {"type": "inputImage", "imageUrl": "https://x/y.png"},
            ],
        }
    )
    assert [p.encoded for p in dynamic.pictures] == [b64(SHOT)]
    assert dynamic.metadata["payload"]["item"]["contentItems"][1]["text"] == (
        "[inputImage]"
    )

    function = _codex(
        {
            "type": "functionCallOutput",
            "output": [{"type": "input_image", "image_url": DATA_URL}],
        }
    )
    assert b64(SHOT) not in json.dumps(function.metadata)

    generated = _codex({"type": "imageGeneration", "result": b64(SHOT)})
    assert generated.metadata["payload"]["item"]["result"] == ""
    assert [p.encoded for p in generated.pictures] == [b64(SHOT)]
    assert _codex({"type": "imageGeneration", "result": ""}) is None
    assert _codex({"type": "commandExecution", "aggregatedOutput": "x"}) is None


def test_empty_base64_is_no_picture() -> None:
    assert split_result_pictures({"payload": {"content": [_image_block(b"")]}}) is None
    assert data_url_picture("data:image/png;base64,") is None
    empty = {"type": "image", "data": "", "mimeType": "image/png"}
    result = {"content": [empty], "structuredContent": {"note": ""}}
    assert _codex({"type": "mcpToolCall", "result": result}) is None


def test_a_percent_encoded_svg_data_url_is_a_picture() -> None:
    found = data_url_picture("data:image/svg+xml,%3Csvg%2F%3E")
    assert found is not None
    assert (found.encoded, found.mime) == (b64(b"<svg/>"), "image/svg+xml")
    assert data_url_picture("data:text/plain,hello") is None


def test_opencode_file_images_go_to_the_capture_sink() -> None:
    _, text, metadata = opencode.tool_result(
        "c1",
        "read",
        {},
        content=[
            {"type": "text", "text": "Read it"},
            {"type": "file", "uri": DATA_URL, "mime": "image/png", "name": "a.png"},
            {"type": "file", "uri": "data:application/pdf;base64,AAAA", "mime": "x"},
        ],
    )
    assert text == "Result for read:\nRead it"
    assert [(p.encoded, p.filename) for p in metadata["capture_pictures"]] == [
        (b64(SHOT), "a.png")
    ]


# ─── live, imported and stored events ───


@pytest.mark.asyncio
async def test_claude_structured_results_keep_no_picture_bytes(tmp_path: Path) -> None:
    _, runtime, _ = _app(tmp_path)
    _session(runtime, tmp_path)
    adapter = ClaudeCliAdapter(emit_event=runtime._emit_adapter_event)
    state = ClaudeSessionState(
        session_id="s1",
        cwd=str(tmp_path),
        process=MagicMock(),
        claude_session_id="c",
        stdout_task=MagicMock(),
        stderr_task=MagicMock(),
        wait_task=MagicMock(),
    )

    await adapter._handle_user(state, {"message": {"content": [_tool_result(MIXED)]}})

    (event,) = _stored(runtime)
    _assert_clean([event])
    assert event.text == MIXED_TEXT
    _assert_pictures(runtime, "s1", event, (1200, 800), (40, 30))


@pytest.mark.asyncio
async def test_claude_tty_results_keep_no_picture_bytes(tmp_path: Path) -> None:
    _, runtime, _ = _app(tmp_path)
    _session(runtime, tmp_path, transport="claude_tty")

    await _emit_tty(runtime, MIXED)

    (event,) = _stored(runtime)
    _assert_clean([event])
    assert event.text == MIXED_TEXT
    _assert_pictures(runtime, "s1", event, (1200, 800), (40, 30))


@pytest.mark.asyncio
async def test_an_imported_claude_transcript_keeps_no_picture_bytes(
    tmp_path: Path,
) -> None:
    _, runtime, _ = _app(tmp_path)
    _session(runtime, tmp_path)

    async def read() -> list[EventRecord]:
        return convert_transcript_records("s1", [_user_record(MIXED)])

    await runtime.seed_thread_history("s1", read, enabled=True)

    events = _stored(runtime)
    _assert_clean(events)
    (result,) = [e for e in events if e.kind == EventKind.TOOL_RESULT]
    assert result.text == MIXED_TEXT
    _assert_pictures(runtime, "s1", result, (1200, 800), (40, 30))


@pytest.mark.asyncio
async def test_the_same_picture_twice_is_attached_once(tmp_path: Path) -> None:
    _, runtime, _ = _app(tmp_path)
    _session(runtime, tmp_path)
    content = [_image_block(SHOT), _image_block(SHOT)]

    await _emit_result(runtime, content)

    (event,) = _stored(runtime)
    assert event.text == "[image]\n[image]"
    _assert_pictures(runtime, "s1", event, (1200, 800))


@pytest.mark.asyncio
async def test_a_picture_that_cannot_be_kept_leaves_its_event(tmp_path: Path) -> None:
    _, runtime, _ = _app(tmp_path)
    _session(runtime, tmp_path)
    runtime.settings.max_upload_bytes = 1024
    content = [
        {"type": "image", "source": {"type": "base64", "data": "~~~"}},
        _image_block(SHOT),
        {"type": "text", "text": "still here"},
    ]

    await _emit_result(runtime, content)

    (event,) = _stored(runtime)
    assert event.text == "[image]\n[image]\nstill here"
    assert "attachments" not in event.metadata
    _assert_clean([event])


def _mcp_item(data: bytes) -> dict[str, Any]:
    return {
        "type": "mcpToolCall",
        "id": "item-1",
        "server": "browser",
        "tool": "screenshot",
        "status": "completed",
        "arguments": {},
        "result": {
            "content": [{"type": "image", "data": b64(data), "mimeType": "image/png"}]
        },
    }


def _codex_adapter(runtime: SessionRuntime) -> tuple[Any, CodexSessionState]:
    adapter = CodexAppServerAdapter(
        runtime._emit_adapter_event, client_factory=lambda *_: MagicMock()
    )
    state = CodexSessionState(
        session_id="s1",
        cwd="/tmp",
        client=MagicMock(),
        request_lock=asyncio.Lock(),
        thread_id="thread-1",
    )
    return adapter, state


@pytest.mark.asyncio
async def test_codex_live_results_keep_no_picture_bytes(tmp_path: Path) -> None:
    _, runtime, _ = _app(tmp_path)
    _session(runtime, tmp_path, backend="codex")
    adapter, state = _codex_adapter(runtime)

    await adapter._emit_notification(
        state, "item/completed", {"item": _mcp_item(SHOT)}, settle=False
    )

    (event,) = _stored(runtime)
    _assert_clean([event])
    _assert_pictures(runtime, "s1", event, (1200, 800))


@pytest.mark.asyncio
async def test_an_imported_codex_call_and_result_keep_no_picture_bytes(
    tmp_path: Path,
) -> None:
    _, runtime, _ = _app(tmp_path)
    _session(runtime, tmp_path, backend="codex")
    turn = Turn.model_validate(
        {
            "id": "t1",
            "status": "completed",
            "startedAt": 1,
            "completedAt": 2,
            "items": [_mcp_item(SHOT)],
        }
    )

    async def read() -> list[EventRecord]:
        return turns_to_events([turn], "s1")

    await runtime.seed_thread_history("s1", read, enabled=True)

    call, result = _stored(runtime)
    assert (call.kind, result.kind) == (EventKind.TOOL_CALL, EventKind.TOOL_RESULT)
    _assert_clean([call, result])
    assert "attachments" not in call.metadata
    _assert_pictures(runtime, "s1", result, (1200, 800))


@pytest.mark.asyncio
async def test_codex_view_image_keeps_the_file_the_agent_saw(tmp_path: Path) -> None:
    _, runtime, _ = _app(tmp_path)
    _session(runtime, tmp_path, backend="codex")
    (tmp_path / "shot.png").write_bytes(SHOT)
    (tmp_path / "notes.png").write_text("not a picture")
    adapter, state = _codex_adapter(runtime)

    for path in ("shot.png", "notes.png", "gone.png"):
        await adapter._emit_notification(
            state,
            "item/completed",
            {"item": {"type": "imageView", "id": path, "path": path}},
            settle=False,
        )

    seen, not_a_picture, gone = _stored(runtime)
    _assert_pictures(runtime, "s1", seen, (1200, 800))
    assert seen.metadata["attachments"][0]["filename"] == "shot.png"
    assert "attachments" not in not_a_picture.metadata
    assert "attachments" not in gone.metadata
    assert "capture_host_pictures" not in seen.metadata


@pytest.mark.asyncio
async def test_a_viewed_image_is_read_only_as_it_completes_live(
    tmp_path: Path,
) -> None:
    _, runtime, _ = _app(tmp_path)
    _session(runtime, tmp_path, backend="codex")
    (tmp_path / "shot.png").write_bytes(SHOT)
    item = {"type": "imageView", "id": "i1", "path": str(tmp_path / "shot.png")}
    adapter, state = _codex_adapter(runtime)
    turn = Turn.model_validate(
        {
            "id": "t1",
            "status": "completed",
            "startedAt": 1,
            "completedAt": 2,
            "items": [item],
        }
    )

    async def read() -> list[EventRecord]:
        return turns_to_events([turn], "s1")

    await adapter._emit_notification(
        state, "item/started", {"item": item}, settle=False
    )
    await runtime.seed_thread_history("s1", read, enabled=True)

    events = _stored(runtime)
    assert EventKind.TOOL_RESULT in [event.kind for event in events]
    assert not any("attachments" in event.metadata for event in events)
    assert not (runtime.settings.attachments_dir / "s1").exists()


@pytest.mark.asyncio
async def test_codex_view_image_of_a_remote_session_reads_nothing_here(
    tmp_path: Path,
) -> None:
    _, runtime, _ = _app(tmp_path)
    _session(runtime, tmp_path, backend="codex", launch_target_id="far")
    (tmp_path / "shot.png").write_bytes(SHOT)
    adapter, state = _codex_adapter(runtime)

    await adapter._emit_notification(
        state,
        "item/completed",
        {"item": {"type": "imageView", "id": "i", "path": str(tmp_path / "shot.png")}},
        settle=False,
    )

    (event,) = _stored(runtime)
    assert "attachments" not in event.metadata


@pytest.mark.asyncio
async def test_an_opencode_picture_is_attached(tmp_path: Path) -> None:
    _, runtime, _ = _app(tmp_path)
    _session(runtime, tmp_path, backend="opencode")
    kind, text, metadata = opencode.tool_result(
        "c1", "read", {}, content=[{"type": "file", "uri": DATA_URL}]
    )

    await runtime._emit_adapter_event("s1", kind, text, metadata, None)

    (event,) = _stored(runtime)
    _assert_clean([event])
    _assert_pictures(runtime, "s1", event, (1200, 800))


@pytest.mark.asyncio
async def test_an_imported_opencode_history_keeps_no_picture_bytes(
    tmp_path: Path,
) -> None:
    _, runtime, _ = _app(tmp_path)
    _session(runtime, tmp_path, backend="opencode")
    tool = {
        "type": "tool",
        "id": "c1",
        "name": "read",
        "state": {
            "status": "completed",
            "input": {"filePath": "a.png"},
            "content": [{"type": "file", "uri": DATA_URL, "name": "a.png"}],
        },
    }
    message = {"type": "assistant", "id": "msg_1", "content": [tool]}

    async def read() -> list[EventRecord]:
        return [
            EventRecord(
                session_id="s1",
                ts=ts,
                kind=kind,
                text=text,
                metadata=metadata,
                sequence=0,
            )
            for ts, kind, text, metadata in opencode.historical_events_from_messages(
                [message]
            )
        ]

    await runtime.seed_thread_history("s1", read, enabled=True)

    events = _stored(runtime)
    _assert_clean(events)
    (result,) = [e for e in events if e.kind == EventKind.TOOL_RESULT]
    _assert_pictures(runtime, "s1", result, (1200, 800))


@pytest.mark.asyncio
async def test_tagged_pictures_and_payload_pictures_are_both_kept(
    tmp_path: Path,
) -> None:
    _, runtime, _ = _app(tmp_path)
    _session(runtime, tmp_path)
    metadata = {
        "payload": _tool_result([_image_block(SHOT)]),
        "capture_pictures": [InlinePicture(b64(OTHER), "image/jpeg")],
    }

    await runtime._emit_adapter_event(
        "s1", EventKind.TOOL_RESULT, "old", metadata, None
    )

    (event,) = _stored(runtime)
    _assert_pictures(runtime, "s1", event, (40, 30), (1200, 800))


# ─── a session that ends while a picture is saved ───


async def _emit_while_it_ends(
    runtime: SessionRuntime,
    monkeypatch: pytest.MonkeyPatch,
    end: Callable[[str], object],
) -> None:
    """Emit a running tool result with a picture, ``end`` acting as it is saved."""
    save = runtime.tool_pictures.save

    def ending(session_id: str, pictures: list[InlinePicture]) -> Any:
        end(session_id)
        return save(session_id, pictures)

    monkeypatch.setattr(runtime.tool_pictures, "save", ending)
    await runtime._emit_adapter_event(
        "s1",
        EventKind.TOOL_RESULT,
        "old",
        {"payload": _tool_result([_image_block(SHOT)])},
        SessionStatus.RUNNING,
    )


@pytest.mark.asyncio
async def test_a_result_saved_after_its_session_exited_leaves_it_exited(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, runtime, _ = _app(tmp_path)
    _session(runtime, tmp_path)

    await _emit_while_it_ends(
        runtime,
        monkeypatch,
        lambda session_id: runtime.storage.update_session(
            session_id, status=SessionStatus.EXITED
        ),
    )

    assert runtime.get_session("s1").status == SessionStatus.EXITED
    (event,) = _stored(runtime)
    assert "status" not in event.metadata
    _assert_pictures(runtime, "s1", event, (1200, 800))


@pytest.mark.asyncio
async def test_a_result_saved_after_its_session_was_deleted_is_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, runtime, _ = _app(tmp_path)
    _session(runtime, tmp_path)

    await _emit_while_it_ends(runtime, monkeypatch, runtime.storage.delete_session)

    assert _stored(runtime) == []
    assert not (runtime.settings.attachments_dir / "s1").exists()


@pytest.mark.asyncio
async def test_a_history_whose_session_is_deleted_as_it_imports_leaves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, runtime, _ = _app(tmp_path)
    _session(runtime, tmp_path)
    save = runtime.tool_pictures.save

    def deleting(session_id: str, pictures: list[InlinePicture]) -> Any:
        runtime.storage.delete_session(session_id)
        return save(session_id, pictures)

    async def read() -> list[EventRecord]:
        return convert_transcript_records("s1", [_user_record([_image_block(SHOT)])])

    monkeypatch.setattr(runtime.tool_pictures, "save", deleting)

    assert await runtime.seed_thread_history("s1", read, enabled=True) == 0
    # The importing plugin ends with its note.
    await runtime._record_system_event("s1", "Imported stored Claude thread")
    assert _stored(runtime) == []
    assert not (runtime.settings.attachments_dir / "s1").exists()


# ─── what a client gets ───


def _old_event(
    runtime: SessionRuntime, content: list[Any], session_id: str = "s1"
) -> EventRecord:
    """A stored result that holds its images in its text and payload."""
    return _append(
        runtime,
        EventKind.TOOL_RESULT,
        "\n".join(json.dumps(entry) for entry in content),
        {"payload": _tool_result(content), "item_id": "toolu_1"},
        session_id,
    )


def _append(
    runtime: SessionRuntime,
    kind: EventKind,
    text: str,
    metadata: dict[str, Any],
    session_id: str = "s1",
) -> EventRecord:
    return runtime.storage.append_event(
        EventRecord(
            session_id=session_id,
            ts=datetime.now(UTC),
            kind=kind,
            text=text,
            metadata=metadata,
            sequence=runtime.storage.next_sequence(session_id),
        )
    )


async def _served(app: Any, token: str) -> list[EventRecord]:
    async with _client(app) as client:
        response = await client.get(
            "/api/sessions/s1/events", headers={"Authorization": f"Bearer {token}"}
        )
    assert response.status_code == 200
    return [EventRecord.model_validate(e) for e in response.json()["events"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["", "?cursor=0"])
async def test_a_stored_old_picture_is_served_as_an_attachment(
    tmp_path: Path, query: str
) -> None:
    app, runtime, token = _app(tmp_path)
    _session(runtime, tmp_path)
    _old_event(runtime, MIXED)
    row = _stored(runtime)[0]

    async with _client(app) as client:
        response = await client.get(
            f"/api/sessions/s1/events{query}",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert response.status_code == 200
    for blob in (SHOT, OTHER):
        assert b64(blob) not in response.text
    (served,) = [EventRecord.model_validate(e) for e in response.json()["events"]]
    assert served.text == MIXED_TEXT
    _assert_pictures(runtime, "s1", served, (1200, 800), (40, 30))
    # The stored row is not rewritten.
    assert _stored(runtime)[0] == row


@pytest.mark.asyncio
async def test_a_stored_task_list_is_served_without_picture_bytes(
    tmp_path: Path,
) -> None:
    app, runtime, token = _app(tmp_path)
    _session(runtime, tmp_path)
    _append(
        runtime,
        EventKind.TOOL_RESULT,
        "old",
        {"payload": _tool_result([_image_block(SHOT)]), "tool_name": "TodoWrite"},
    )

    async with _client(app) as client:
        response = await client.get(
            "/api/sessions/s1/events", headers={"Authorization": f"Bearer {token}"}
        )

    assert response.json()["latest_todo"] is not None
    assert b64(SHOT) not in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stored",
    [None, "prt_1", ["prt_1"], [{"id": {"not": "hashable"}}]],
    ids=["null", "string", "list-of-string", "odd-id"],
)
async def test_an_odd_stored_attachment_value_does_not_fail_the_page(
    tmp_path: Path, stored: Any
) -> None:
    app, runtime, token = _app(tmp_path)
    _session(runtime, tmp_path)
    _append(
        runtime,
        EventKind.TOOL_RESULT,
        "old",
        {"payload": _tool_result([_image_block(SHOT)]), "attachments": stored},
    )

    (served,) = await _served(app, token)

    _assert_clean([served])
    *kept, added = served.metadata["attachments"]
    # A list keeps its entries; anything else gives way.
    assert kept == (stored if isinstance(stored, list) else [])
    assert added["origin"] == "tool_result"


@pytest.mark.asyncio
async def test_a_fork_keeps_its_pictures_and_files_after_the_source_goes(
    tmp_path: Path,
) -> None:
    app, runtime, token = _app(tmp_path)
    _session(runtime, tmp_path, "src")
    _session(runtime, tmp_path, "fork")
    upload = runtime.attachments.save(
        "src", data=OTHER, filename="photo.jpg", content_type="image/jpeg"
    )
    runtime.attachments.mark_sent("src", [upload.id])
    await runtime._record_user_event("src", "look", True, attachments=[upload])
    await _emit_result(runtime, [_image_block(SHOT)], "src")
    _old_event(runtime, [_image_block(picture(50, 50))], "src")

    await runtime.clone_transcript("src", "fork")
    await runtime.delete("src", force=True)

    headers = {"Authorization": f"Bearer {token}"}
    async with _client(app) as client:
        events = (await client.get("/api/sessions/fork/events", headers=headers)).json()
        ids = [
            spec["id"]
            for event in events["events"]
            for spec in event["metadata"].get("attachments", [])
        ]
        assert len(ids) == 3
        for attachment_id in ids:
            url = f"/api/sessions/fork/attachments/{attachment_id}"
            assert (await client.get(f"{url}?token={token}")).status_code == 200
            thumbnail = await client.get(f"{url}/thumbnail?size=256&token={token}")
            assert thumbnail.status_code == 200
    assert not (runtime.settings.attachments_dir / "src").exists()


@pytest.mark.asyncio
async def test_a_fork_whose_files_cannot_be_copied_still_has_its_transcript(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, runtime, _ = _app(tmp_path)
    _session(runtime, tmp_path, "src")
    _session(runtime, tmp_path, "fork")
    _old_event(runtime, [{"type": "text", "text": "kept"}], "src")

    def fail(*_args: object) -> None:
        raise RuntimeError("disk")

    monkeypatch.setattr(runtime.attachments, "copy_session", fail)
    await runtime.clone_transcript("src", "fork")

    assert len(_stored(runtime, "fork")) == 1


# ─── sessions and rows from older builds ───


@pytest.mark.asyncio
async def test_a_legacy_claude_tty_session_keeps_no_picture_bytes(
    tmp_path: Path,
) -> None:
    app, runtime, token = _app(tmp_path)
    _session(runtime, tmp_path, backend="claude_tty", transport="claude_tty")
    small = picture(50, 50)
    _old_event(runtime, [_image_block(small)])

    await _emit_tty(runtime, MIXED)

    _assert_clean(_stored(runtime)[1:])
    old, live = await _served(app, token)
    _assert_clean([old, live], SHOT, OTHER, small)
    _assert_pictures(runtime, "s1", old, (50, 50))
    _assert_pictures(runtime, "s1", live, (1200, 800), (40, 30))


@pytest.mark.asyncio
async def test_stored_opencode_1_rows_are_served_without_picture_bytes(
    tmp_path: Path,
) -> None:
    app, runtime, token = _app(tmp_path)
    _session(runtime, tmp_path, backend="opencode")
    shot = {"type": "file", "url": DATA_URL, "filename": "a.png", "id": "prt_1"}
    pdf = {
        "type": "file",
        "url": "data:application/pdf;base64,JVBERi0=",
        "filename": "a.pdf",
    }
    part = {
        "type": "tool",
        "tool": "read",
        "callID": "call_1",
        "state": {
            "status": "completed",
            "input": {"filePath": "a.png"},
            "output": "Image read successfully",
            "attachments": [shot, pdf],
        },
    }
    _append(runtime, EventKind.TOOL_CALL, "read({})", {"payload": part})
    _append(
        runtime,
        EventKind.TOOL_RESULT,
        "Result for read:\nImage read successfully",
        {"payload": part, "attachments": [shot, pdf]},
    )

    call, result = await _served(app, token)

    _assert_clean([call, result])
    assert call.metadata["payload"]["state"]["attachments"] == [pdf]
    assert "attachments" not in call.metadata
    assert result.metadata["payload"]["state"]["attachments"] == [pdf]
    kept, spec = result.metadata["attachments"]
    assert kept == pdf
    assert (spec["origin"], spec["filename"]) == ("tool_result", "a.png")
    assert (spec["width"], spec["height"]) == (1200, 800)


@pytest.mark.asyncio
async def test_a_stored_codex_call_loses_its_pictures_and_gains_none(
    tmp_path: Path,
) -> None:
    app, runtime, token = _app(tmp_path)
    _session(runtime, tmp_path, backend="codex")
    _append(
        runtime,
        EventKind.TOOL_CALL,
        "browser.screenshot",
        {"payload": {"item": _mcp_item(SHOT)}},
    )

    (served,) = await _served(app, token)

    _assert_clean([served])
    assert "attachments" not in served.metadata
    assert not (runtime.settings.attachments_dir / "s1").exists()


# ─── when keeping a picture goes wrong ───


@pytest.mark.asyncio
async def test_a_picture_the_disk_refuses_leaves_its_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, runtime, _ = _app(tmp_path)
    _session(runtime, tmp_path)

    def full(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(runtime.attachments, "save_picture", full)
    await _emit_result(
        runtime, [_image_block(SHOT), {"type": "text", "text": "still here"}]
    )

    (event,) = _stored(runtime)
    assert event.text == "[image]\nstill here"
    assert "attachments" not in event.metadata
    _assert_clean([event])


@pytest.mark.asyncio
async def test_an_event_its_agent_cannot_read_is_kept_as_it_came(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, runtime, _ = _app(tmp_path)
    _session(runtime, tmp_path)

    def broken(*_args: object) -> None:
        raise KeyError("shape")

    monkeypatch.setattr(
        runtime.registry.get("claude_code"), "split_result_pictures", broken
    )
    content = [{"type": "text", "text": "x"}]
    await _emit_result(runtime, content)

    (event,) = _stored(runtime)
    assert (event.text, event.metadata["payload"]["content"]) == ("old", content)


@pytest.mark.asyncio
async def test_a_session_deleted_while_its_page_is_read_leaves_no_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, runtime, _ = _app(tmp_path)
    _session(runtime, tmp_path)
    _old_event(runtime, [_image_block(SHOT)])
    save = runtime.tool_pictures.save

    def then_delete(session_id: str, pictures: list[Any]) -> Any:
        specs = save(session_id, pictures)
        runtime.storage.delete_session(session_id)
        return specs

    monkeypatch.setattr(runtime.tool_pictures, "save", then_delete)
    served = await runtime.served_events.serve("s1", _stored(runtime))

    _assert_clean(served)
    assert not (runtime.settings.attachments_dir / "s1").exists()


# ─── the endpoints ───


@pytest.mark.asyncio
async def test_thumbnails_are_served_cached_and_only_with_a_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, runtime, token = _app(tmp_path)
    _session(runtime, tmp_path)
    shot = runtime.attachments.save_picture("s1", encoded=b64(SHOT), mime="image/png")
    url = f"/api/sessions/s1/attachments/{shot.id}/thumbnail"
    written: list[int] = []
    original = runtime.attachments.thumbnail

    def counting(*args: Any) -> Any:
        written.append(1)
        return original(*args)

    monkeypatch.setattr(runtime.attachments, "thumbnail", counting)

    async with _client(app) as client:
        responses = await asyncio.gather(
            *[client.get(f"{url}?size=640&token={token}") for _ in range(4)]
        )
        again = await client.get(f"{url}?size=640&token={token}")
        no_token = await client.get(f"{url}?size=640")
        bad_token = await client.get(f"{url}?size=640&token=nope")
        bad_size = await client.get(f"{url}?size=300&token={token}")

    assert {response.status_code for response in responses} == {200}
    assert len(written) == 1
    assert again.headers["content-type"] == "image/webp"
    assert "immutable" in again.headers["cache-control"]
    assert again.headers["x-content-type-options"] == "nosniff"
    assert again.headers["content-security-policy"] == "sandbox"
    assert (no_token.status_code, bad_token.status_code) == (401, 401)
    assert bad_size.status_code == 422


@pytest.mark.asyncio
async def test_no_thumbnail_is_a_404(tmp_path: Path) -> None:
    app, runtime, token = _app(tmp_path)
    _session(runtime, tmp_path)
    ids = [
        runtime.attachments.save_picture("s1", encoded=b64(data), mime=mime).id
        for data, mime in ((SVG, "image/svg+xml"), (b"broken", "image/png"))
    ]
    ids.append("0" * 32)

    async with _client(app) as client:
        for attachment_id in ids:
            response = await client.get(
                f"/api/sessions/s1/attachments/{attachment_id}/thumbnail"
                f"?size=256&token={token}"
            )
            assert response.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mime", "policy"),
    [
        ("text/xml", "sandbox"),
        ("application/rss+xml", "sandbox"),
        ("multipart/x-mixed-replace; boundary=x", "sandbox"),
        ("application/pdf, text/html", "sandbox"),
        ("video/mp4", "sandbox allow-same-origin"),
        ("application/octet-stream", "sandbox"),
    ],
)
async def test_an_uploaded_file_cannot_act_as_a_page(
    tmp_path: Path, mime: str, policy: str
) -> None:
    app, runtime, token = _app(tmp_path)
    _session(runtime, tmp_path)
    spec = runtime.attachments.save("s1", data=b"x", filename="f", content_type=mime)

    async with _client(app) as client:
        response = await client.get(
            f"/api/sessions/s1/attachments/{spec.id}?token={token}"
        )

    assert response.headers["content-security-policy"] == policy
    assert response.headers["x-content-type-options"] == "nosniff"


@pytest.mark.asyncio
async def test_an_uploaded_pdf_is_left_to_the_viewer(tmp_path: Path) -> None:
    app, runtime, token = _app(tmp_path)
    _session(runtime, tmp_path)
    spec = runtime.attachments.save(
        "s1", data=b"%PDF-1.4", filename="doc.pdf", content_type="application/pdf"
    )

    async with _client(app) as client:
        response = await client.get(
            f"/api/sessions/s1/attachments/{spec.id}?token={token}"
        )

    assert "content-security-policy" not in response.headers


@pytest.mark.asyncio
async def test_originals_are_served_with_the_right_headers(tmp_path: Path) -> None:
    app, runtime, token = _app(tmp_path)
    _session(runtime, tmp_path)
    save = runtime.attachments.save_picture
    shot = save("s1", encoded=b64(SHOT), mime="image/png")
    svg = save("s1", encoded=b64(SVG), mime="image/svg+xml")
    page = runtime.attachments.save(
        "s1", data=b"<script>", filename="mock.html", content_type="text/html"
    )

    async with _client(app) as client:
        headers = [
            (
                await client.get(f"/api/sessions/s1/attachments/{a.id}?token={token}")
            ).headers
            for a in (shot, svg, page)
        ]

    png, vector, html = headers
    assert "immutable" in png["cache-control"]
    assert {h["content-security-policy"] for h in (png, vector)} == {"sandbox"}
    # A page is sent on to an address that holds no token.
    assert html["location"].startswith("?key=") and html["cache-control"] == "no-store"
    assert {h["x-content-type-options"] for h in (png, vector)} == {"nosniff"}


@pytest.mark.asyncio
async def test_an_upload_is_sized_and_the_files_list_leaves_out_pictures(
    tmp_path: Path,
) -> None:
    app, runtime, token = _app(tmp_path)
    _session(runtime, tmp_path)
    runtime.attachments.save_picture("s1", encoded=b64(SHOT), mime="image/png")
    headers = {"Authorization": f"Bearer {token}"}
    url = "/api/sessions/s1/attachments"

    async with _client(app) as client:
        uploaded = await client.post(
            url,
            headers=headers,
            files={"file": ("a.jpg", rotated(40, 20, 6), "image/jpeg")},
        )
        listed = await client.get(url, headers=headers)
        cleared = await client.delete(url, headers=headers)

    assert (uploaded.json()["width"], uploaded.json()["height"]) == (20, 40)
    assert [a["id"] for a in listed.json()] == [uploaded.json()["id"]]
    assert cleared.status_code == 204
    assert runtime.attachments.resolve("s1", uploaded.json()["id"]) is None
    assert (runtime.settings.attachments_dir / "s1" / "_pictures").is_dir()
