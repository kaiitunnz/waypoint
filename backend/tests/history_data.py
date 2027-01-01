"""Made-up history in the shapes ``maintenance clean-history`` meets: old Codex
turn diff notes, and each agent's tool results with their pictures inline."""

import hashlib
from typing import Any

from item_stream_harness import append_event, codex_metadata, seed_session
from picture_files import b64, picture
from waypoint.backends.claude_code.normalize import stringify_tool_result
from waypoint.backends.diff_preview import (
    build_preview,
    files_from_unified_diff,
    preview_to_metadata,
)
from waypoint.schemas import EventKind, SessionStatus
from waypoint.storage import Storage

SHOT = picture(1200, 800)
PHOTO = picture(40, 30, "JPEG")
ICON = picture(16, 16)
BROKEN = "not base64 at all !!!"


def _blob(content: str | None) -> str:
    """The id git gives a file's content; zeros where there is no file."""
    if content is None:
        return "0" * 40
    data = content.encode()
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def diff_of(
    path: str, lines: int = 1, *, start: str | None = "old\n", to: str | None = None
) -> str:
    """One file of a turn diff as Codex writes it: ``lines`` added to ``start``,
    the file's content when the diff began (``None`` for a file new since), and
    the file renamed where ``to`` says."""
    added = "".join(f"+line {index}\n" for index in range(lines))
    mode = "new file mode 100644\n" if start is None else ""
    old = "/dev/null" if start is None else f"a/{path}"
    return (
        f"diff --git a/{path} b/{to or path}\n{mode}"
        f"index {_blob(start)}..{_blob((start or '') + added)}\n"
        f"--- {old}\n+++ b/{to or path}\n"
        f"@@ -0,0 +1,{lines} @@\n{added}"
    )


def deletion_of(path: str, *, start: str = "old\n") -> str:
    return (
        f"diff --git a/{path} b/{path}\ndeleted file mode 100644\n"
        f"index {_blob(start)}..{_blob(None)}\n--- a/{path}\n+++ /dev/null\n"
        "@@ -1 +0,0 @@\n-old\n"
    )


def diff_note(
    storage: Storage, session: str, turn: str, diff: str, *, slim: bool = False
) -> None:
    """A turn diff note as old history holds it: a running status, and the diff
    in its payload beside the preview. ``slim`` leaves it out of the payload, as
    it is stored today."""
    preview = build_preview("aggregate", files_from_unified_diff(diff, "Turn changes"))
    payload = {"threadId": "thread", "turnId": turn}
    metadata: dict[str, Any] = {
        "method": "turn/diff/updated",
        "payload": payload if slim else {**payload, "diff": diff},
        **preview_to_metadata(preview),
        "status": "running",
    }
    append_event(
        storage, session, EventKind.SYSTEM_NOTE, "Turn changes: +1 -0", metadata
    )


def turn_note(storage: Storage, session: str, turn: str, method: str) -> None:
    status = "idle" if method == "turn/completed" else "running"
    append_event(
        storage,
        session,
        EventKind.SYSTEM_NOTE,
        "Turn completed" if method == "turn/completed" else "Turn started",
        codex_metadata(method, turn=turn, status=status),
    )


def message(storage: Storage, session: str, text: str) -> None:
    append_event(storage, session, EventKind.USER_INPUT, text, {"status": "running"})


def claude_result(
    storage: Storage, session: str, tool_id: str, pictures: list[str]
) -> None:
    content: list[dict[str, Any]] = [{"type": "text", "text": "Took a shot."}]
    content += [
        {
            "type": "image",
            "source": {"type": "base64", "media_type": "image/png", "data": data},
        }
        for data in pictures
    ]
    append_event(
        storage,
        session,
        EventKind.TOOL_RESULT,
        stringify_tool_result(content),
        {
            "method": "user.tool_result",
            "tool_use_id": tool_id,
            "payload": {"tool_use_id": tool_id, "content": content},
            "status": "running",
        },
    )


def codex_item(storage: Storage, session: str, item: dict[str, Any]) -> None:
    append_event(
        storage,
        session,
        EventKind.TOOL_RESULT,
        f"{item['type']} done",
        {
            **codex_metadata("item/completed", item["id"]),
            "payload": {"turnId": "turn-1", "item": item},
            "status": "running",
        },
    )


def codex_picture_items(storage: Storage, session: str) -> None:
    url = f"data:image/png;base64,{b64(SHOT)}"
    codex_item(
        storage,
        session,
        {
            "type": "mcpToolCall",
            "id": "mcp-1",
            "result": {
                "content": [
                    {"type": "image", "data": b64(SHOT), "mimeType": "image/png"}
                ],
                "structuredContent": {"shot": url},
            },
        },
    )
    codex_item(
        storage,
        session,
        {
            "type": "dynamicToolCall",
            "id": "dynamic-1",
            "contentItems": [{"type": "inputImage", "imageUrl": url}],
        },
    )
    codex_item(
        storage,
        session,
        {
            "type": "functionCallOutput",
            "id": "function-1",
            "output": [{"type": "input_image", "image_url": url}],
        },
    )
    codex_item(
        storage,
        session,
        {"type": "imageGeneration", "id": "made-1", "result": b64(PHOTO)},
    )


def opencode_result(
    storage: Storage, session: str, tool_id: str, urls: list[str], *, kind: EventKind
) -> None:
    files = [
        {"type": "file", "url": url, "filename": f"{tool_id}-{index}.png"}
        for index, url in enumerate(urls)
    ]
    append_event(
        storage,
        session,
        kind,
        "Read a picture",
        {
            "method": "message.part.updated",
            "tool_use_id": tool_id,
            "payload": {"state": {"status": "completed", "attachments": files}},
            "attachments": files,
            "status": "running",
        },
    )


def old_history(storage: Storage, *, big: str) -> None:
    """One session of each kind a clean-up meets. ``big`` is the picture of the
    ``too-big`` result."""
    seed_session(storage, "codex-done", SessionStatus.EXITED)
    message(storage, "codex-done", "change the parser")
    turn_note(storage, "codex-done", "turn-1", "turn/started")
    for lines in (1, 3, 5):
        diff_note(storage, "codex-done", "turn-1", diff_of("src/a.py", lines))
    turn_note(storage, "codex-done", "turn-1", "turn/completed")
    message(storage, "codex-done", "again")
    turn_note(storage, "codex-done", "turn-2", "turn/started")
    diff_note(storage, "codex-done", "turn-2", diff_of("src/b.py"))
    turn_note(storage, "codex-done", "turn-2", "turn/completed")
    codex_picture_items(storage, "codex-done")

    # A running session: an earlier turn that ended without a completion, and the
    # turn still going.
    seed_session(storage, "codex-live", SessionStatus.RUNNING)
    message(storage, "codex-live", "start")
    turn_note(storage, "codex-live", "turn-1", "turn/started")
    diff_note(storage, "codex-live", "turn-1", diff_of("cut.py", 1))
    diff_note(storage, "codex-live", "turn-1", diff_of("cut.py", 2))
    message(storage, "codex-live", "go on")
    turn_note(storage, "codex-live", "turn-2", "turn/started")
    diff_note(storage, "codex-live", "turn-2", diff_of("live.py", 1))
    diff_note(storage, "codex-live", "turn-2", diff_of("live.py", 2))

    # A diff too large for its preview.
    seed_session(storage, "codex-large", SessionStatus.IDLE)
    turn_note(storage, "codex-large", "turn-1", "turn/started")
    diff_note(storage, "codex-large", "turn-1", diff_of("big.py", 30_000))
    diff_note(storage, "codex-large", "turn-1", diff_of("big.py", 30_001))
    turn_note(storage, "codex-large", "turn-1", "turn/completed")

    seed_session(storage, "claude", SessionStatus.IDLE, backend="claude_code")
    message(storage, "claude", "show me")
    claude_result(storage, "claude", "t1", [b64(SHOT), b64(ICON)])
    claude_result(storage, "claude", "t2", [b64(SHOT)])
    claude_result(storage, "claude", "too-big", [big])
    claude_result(storage, "claude", "broken", [BROKEN])
    append_event(
        storage,
        "claude",
        EventKind.TOOL_RESULT,
        "1\thello",
        {
            "tool_use_id": "text",
            "payload": {"tool_use_id": "text", "content": "1\thello"},
            "status": "running",
        },
    )

    seed_session(storage, "opencode", SessionStatus.IDLE, backend="opencode")
    url = f"data:image/png;base64,{b64(ICON)}"
    # The call repeats its result's picture; another holds one no result does.
    opencode_result(storage, "opencode", "o1", [url], kind=EventKind.TOOL_CALL)
    opencode_result(storage, "opencode", "o1", [url], kind=EventKind.TOOL_RESULT)
    lost = f"data:image/png;base64,{b64(PHOTO)}"
    opencode_result(storage, "opencode", "o2", [lost], kind=EventKind.TOOL_CALL)

    # An agent that is no longer installed; only a stored row can name one.
    seed_session(storage, "stranger", SessionStatus.IDLE)
    storage.connection.execute(
        "UPDATE sessions SET backend = 'nobody' WHERE id = 'stranger'"
    )
    storage.connection.commit()
    # Appending an event with a status moves its session there.
    for session_id, status in (
        ("codex-done", SessionStatus.EXITED),
        ("codex-live", SessionStatus.RUNNING),
        ("codex-large", SessionStatus.IDLE),
        ("claude", SessionStatus.IDLE),
        ("opencode", SessionStatus.IDLE),
    ):
        storage.update_session(session_id, status=status)
