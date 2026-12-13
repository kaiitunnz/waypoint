"""Codex's ``thread/shellCommand``: the command the human runs, as the app server
streams it, and as a thread read returns it."""

import asyncio
import queue
import threading
import time
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException
from openai_codex.errors import InvalidRequestError
from openai_codex.generated.v2_all import Turn

from test_codex_app_server import FakeNotification, make_adapter
from waypoint.backends.base import ShellOutputUnavailable
from waypoint.backends.codex import adapter as adapter_module
from waypoint.backends.codex.adapter import CodexBusyError, CodexCompactingError
from waypoint.backends.codex.command_line import unwrap_shell_command
from waypoint.backends.codex.history import turns_to_events
from waypoint.backends.codex.transport import CodexTransport
from waypoint.schemas import EventKind, SessionStatus

THREAD = "thread-1"
WRAPPED = "/bin/bash -lc 'echo hi; sleep 1'"


def _item(status: str = "inProgress", **fields: Any) -> dict[str, Any]:
    return {
        "type": "commandExecution",
        "id": "cmd-1",
        "command": WRAPPED,
        "cwd": "/tmp/work",
        "source": "userShell",
        "status": status,
        "commandActions": [{"type": "unknown", "command": "echo hi; sleep 1"}],
        **fields,
    }


def _turn_notifications(turn_id: str, *items: FakeNotification) -> list[Any]:
    return [
        FakeNotification("turn/started", {"threadId": THREAD, "turn": {"id": turn_id}}),
        *items,
        FakeNotification(
            "turn/completed",
            {"threadId": THREAD, "turn": {"id": turn_id, "status": "completed"}},
        ),
    ]


def _item_notification(method: str, item: dict[str, Any]) -> FakeNotification:
    return FakeNotification(
        method, {"item": item, "threadId": THREAD, "turnId": "turn-s"}
    )


def _delta(item_id: str, text: str) -> FakeNotification:
    return FakeNotification(
        "item/commandExecution/outputDelta",
        {"itemId": item_id, "delta": text, "threadId": THREAD, "turnId": "turn-s"},
    )


def _patch_turn(
    monkeypatch: pytest.MonkeyPatch,
    turn_id: str | None,
    on_start: Callable[[], None] | None = None,
    before_start: Callable[[], None] | None = None,
) -> list[tuple[Any, ...]]:
    calls: list[tuple[Any, ...]] = []

    def start_thread_turn(
        client: Any,
        thread_id: str,
        start: Any,
        timeout: float,
        cancelled: threading.Event | None = None,
        reported: Callable[[], bool] | None = None,
    ) -> str | None:
        if before_start is not None:
            before_start()
        start()
        if on_start is not None:
            on_start()
        calls.append((thread_id, timeout, reported is not None and reported()))
        return turn_id

    monkeypatch.setattr(adapter_module, "start_thread_turn", start_thread_turn)
    return calls


async def _stream_ended(state: Any) -> None:
    async with asyncio.timeout(2):
        while state.stream_task is not None:
            await asyncio.sleep(0.01)


async def _session(emitted: list[Any]) -> tuple[Any, Any]:
    adapter, fake = make_adapter(emitted)
    await adapter.start_session("sess", "/tmp/work")
    return adapter, fake


@pytest.mark.asyncio
async def test_a_command_on_an_idle_thread_streams_its_own_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    emitted: list = []
    adapter, fake = await _session(emitted)
    calls = _patch_turn(monkeypatch, "turn-s")
    for notification in _turn_notifications(
        "turn-s",
        _item_notification("item/started", _item()),
        _delta("cmd-1", "hi\n"),
        _item_notification(
            "item/completed",
            _item("failed", aggregatedOutput="hi\n", exitCode=3, durationMs=1200),
        ),
    ):
        fake.notifications.put_nowait(notification)

    await adapter.run_shell_command("sess", "echo hi; sleep 1")
    state = adapter._sessions["sess"]
    await _stream_ended(state)

    assert ("request", ("thread/shellCommand", _request("echo hi; sleep 1"))) in (
        fake.calls
    )
    assert calls == [(THREAD, adapter_module.COMPACTION_TURN_TIMEOUT_SECONDS, False)]
    assert fake.turn_notification_ids[0] == "turn-s"
    assert state.user_shell_started == 1
    by_kind = [(entry[1], entry[2], entry[3]) for entry in emitted]
    call = next(e for e in by_kind if e[0] == EventKind.TOOL_CALL)
    assert call[1] == "$ echo hi; sleep 1"
    assert call[2]["tool_name"] == "UserShell"
    assert call[2]["item_id"] == "cmd-1"
    assert call[2]["tool_input"] == {"command": "echo hi; sleep 1", "cwd": "/tmp/work"}

    results = [e for e in by_kind if e[0] == EventKind.TOOL_RESULT]
    piece, final = results
    assert piece[1] == "hi\n"
    assert piece[2]["tool_name"] == "UserShell"
    assert piece[2]["method"] == "item/commandExecution/outputDelta"
    # A piece of the output does not end the command.
    assert "is_error" not in piece[2] and "ended" not in piece[2]
    assert final[2]["method"] == "item/completed"
    assert final[2]["ended"] is True
    assert final[2]["is_error"] is True
    assert (final[2]["exit_code"], final[2]["duration_ms"]) == (3, 1200)
    # Its turn moved the session as any turn does, and ended it.
    assert emitted[-1][4] is SessionStatus.IDLE
    assert state.active_turn_id is None
    assert state.starting_turns == 0
    assert state.user_shell_item_ids == set()


def _request(command: str) -> dict[str, Any]:
    return {"threadId": THREAD, "command": command}


@pytest.mark.asyncio
async def test_a_command_with_no_output_still_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    emitted: list = []
    adapter, fake = await _session(emitted)
    _patch_turn(monkeypatch, "turn-s")
    for notification in _turn_notifications(
        "turn-s",
        _item_notification("item/started", _item()),
        _item_notification(
            "item/completed", _item("completed", aggregatedOutput="", exitCode=0)
        ),
    ):
        fake.notifications.put_nowait(notification)

    await adapter.run_shell_command("sess", "mkdir x")
    await _stream_ended(adapter._sessions["sess"])

    ((_, _, text, metadata, _),) = [
        entry for entry in emitted if entry[1] == EventKind.TOOL_RESULT
    ]
    assert text == ""
    assert metadata["is_error"] is False
    assert metadata["exit_code"] == 0


@pytest.mark.asyncio
async def test_a_command_during_a_turn_runs_beside_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    emitted: list = []
    adapter, fake = await _session(emitted)
    state = adapter._sessions["sess"]
    state.active_turn_id = "turn-1"
    # The turn's own stream shows the command as it starts.
    calls = _patch_turn(
        monkeypatch,
        None,
        lambda: setattr(state, "user_shell_started", state.user_shell_started + 1),
    )

    await adapter.run_shell_command("sess", "ls")

    # Nothing is taken over: the turn's own stream carries the command's items.
    assert calls == [(THREAD, adapter_module.COMPACTION_TURN_TIMEOUT_SECONDS, True)]
    assert state.active_turn_id == "turn-1"
    assert state.stream_task is None
    assert not [e for e in emitted if e[1] == EventKind.SYSTEM_NOTE]
    assert state.starting_turns == 0


@pytest.mark.asyncio
async def test_a_command_during_a_turn_that_is_never_seen_is_unseen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    emitted: list = []
    adapter, _ = await _session(emitted)
    state = adapter._sessions["sess"]
    state.active_turn_id = "turn-1"
    # Neither the turn's stream nor a turn of the server's own shows it.
    calls = _patch_turn(monkeypatch, None)

    with pytest.raises(ShellOutputUnavailable):
        await adapter.run_shell_command("sess", "ls")

    # The wait was the full one, since the turn may have ended just before.
    assert calls == [(THREAD, adapter_module.COMPACTION_TURN_TIMEOUT_SECONDS, False)]
    assert state.starting_turns == 0


@pytest.mark.asyncio
async def test_an_earlier_commands_start_is_not_this_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter, _ = await _session([])
    state = adapter._sessions["sess"]
    # While this request waits for the thread's start lock, another command, which
    # held it, starts: only a start after the request goes out is this command's.
    calls = _patch_turn(
        monkeypatch,
        None,
        before_start=lambda: setattr(
            state, "user_shell_started", state.user_shell_started + 1
        ),
    )

    with pytest.raises(ShellOutputUnavailable):
        await adapter.run_shell_command("sess", "ls")

    assert calls[0][2] is False


@pytest.mark.asyncio
async def test_commands_back_to_back_each_show(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    emitted: list = []
    adapter, fake = await _session(emitted)
    state = adapter._sessions["sess"]
    start_lock = threading.Lock()
    baselines: list[int] = []
    calls = 0

    def command_turn(turn_id: str, item_id: str, command: str) -> list[Any]:
        item = _item(id=item_id, command=f"/bin/bash -lc '{command}'")
        done = _item("completed", id=item_id, command=item["command"])
        return _turn_notifications(
            turn_id,
            _item_notification("item/started", item),
            _item_notification("item/completed", done),
        )

    def start_thread_turn(
        client: Any,
        thread_id: str,
        start: Any,
        timeout: float,
        cancelled: threading.Event | None = None,
        reported: Callable[[], bool] | None = None,
    ) -> str | None:
        nonlocal calls
        calls += 1
        number = calls
        with start_lock:
            start()
            baselines.append(state.user_shell_started)
            if number == 1:
                # The first command's turn is over before the second request.
                for note in command_turn("turn-1", "cmd-a", "ls"):
                    fake.notifications.put_nowait(note)
                return "turn-1"
            # The server opens the second command's turn, whose start the router
            # shows a little after the reply.
            visible = time.monotonic() + 0.1
            while time.monotonic() < visible:
                if reported is not None and reported():
                    return None
                time.sleep(0.02)
            for note in command_turn("turn-2", "cmd-b", "pwd"):
                fake.notifications.put_nowait(note)
            return "turn-2"

    monkeypatch.setattr(adapter_module, "start_thread_turn", start_thread_turn)

    await adapter.run_shell_command("sess", "ls")
    await adapter.run_shell_command("sess", "pwd")

    await _stream_ended(state)

    # The second command's baseline holds the first's start.
    assert baselines == [0, 1]
    assert [e[2] for e in emitted if e[1] == EventKind.TOOL_CALL] == ["$ ls", "$ pwd"]


@pytest.mark.asyncio
async def test_input_after_a_command_whose_turn_just_ended_starts_a_turn() -> None:
    adapter, fake = await _session([])
    state = adapter._sessions["sess"]
    # The command's turn has ended at the server; its stream has yet to read the end.
    state.active_turn_id = "turn-s"
    state.stream_task = asyncio.create_task(adapter._stream_turn(state, "turn-s"))

    def refuse(thread_id: str, turn_id: str, text: Any) -> None:
        fake.calls.append(("turn_steer", (thread_id, turn_id, text)))
        # The stream reads the end a little after the refusal.
        threading.Timer(
            0.1, fake.notifications.put_nowait, [_turn_notifications("turn-s")[-1]]
        ).start()
        raise InvalidRequestError(-32600, "no active turn to steer")

    fake.turn_steer = refuse

    try:
        await adapter.send_input("sess", "ok")
        await asyncio.sleep(0.3)

        assert [call[0] for call in fake.calls if call[0].startswith("turn_")] == [
            "turn_steer",
            "turn_start",
        ]
        # The old stream ended first, so its end did not clear the new turn.
        assert state.active_turn_id == "turn-1"
        assert state.stream_task is not None
        assert state.starting_turns == 0
    finally:
        fake.close()
        await _stream_ended(state)


@pytest.mark.asyncio
async def test_a_stream_that_ends_late_leaves_the_turn_that_followed_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter, fake = await _session([])
    state = adapter._sessions["sess"]
    monkeypatch.setattr(adapter_module, "_STREAM_END_WAIT_SECONDS", 0.1)
    queues: dict[str, queue.Queue[Any]] = {
        "turn-s": queue.Queue(),
        "turn-1": queue.Queue(),
    }

    def next_turn_notification(turn_id: str) -> Any:
        note = queues[turn_id].get()
        if note is None:
            raise RuntimeError("closed")
        return note

    fake.next_turn_notification = next_turn_notification
    # The old stream is held up in an item near its end, as a subagent's report
    # read can hold it, and reaches its turn's end only after the next turn began.
    held = asyncio.Event()
    emit = adapter._emit_notification

    async def hold_up(
        st: Any, method: str, payload: dict[str, Any], settle: bool = False
    ) -> None:
        if method == "item/completed" and payload.get("turnId") == "turn-s":
            await held.wait()
        await emit(st, method, payload, settle=settle)

    monkeypatch.setattr(adapter, "_emit_notification", hold_up)
    queues["turn-s"].put(_item_notification("item/completed", _item("completed")))
    queues["turn-s"].put(_turn_notifications("turn-s")[-1])
    state.active_turn_id = "turn-s"
    state.stream_task = asyncio.create_task(adapter._stream_turn(state, "turn-s"))
    old_stream = state.stream_task
    await asyncio.sleep(0.05)

    def refuse(thread_id: str, turn_id: str, text: Any) -> None:
        raise InvalidRequestError(-32600, "no active turn to steer")

    fake.turn_steer = refuse
    try:
        await adapter.send_input("sess", "ok")
        new_stream = state.stream_task
        assert state.active_turn_id == "turn-1" and new_stream is not old_stream
        held.set()
        await asyncio.wait_for(old_stream, timeout=2)

        # The old stream's end is not the new turn's.
        assert state.active_turn_id == "turn-1"
        assert state.stream_task is new_stream
        with pytest.raises(RuntimeError, match="turn is active"):
            adapter.begin_compaction("sess")
    finally:
        held.set()
        for notes in queues.values():
            notes.put(None)
        fake.close()
        await _stream_ended(state)


@pytest.mark.asyncio
async def test_input_is_not_started_as_a_turn_when_the_steer_fails_otherwise() -> None:
    adapter, fake = await _session([])
    state = adapter._sessions["sess"]
    state.active_turn_id = "turn-s"

    def refuse(thread_id: str, turn_id: str, text: Any) -> None:
        raise InvalidRequestError(-32600, "expected active turn id `turn-s`")

    fake.turn_steer = refuse

    with pytest.raises(InvalidRequestError):
        await adapter.send_input("sess", "ok")

    assert "turn_start" not in [call[0] for call in fake.calls]


@pytest.mark.asyncio
async def test_a_turn_that_ended_during_the_request_is_taken_over(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    emitted: list = []
    adapter, fake = await _session(emitted)
    state = adapter._sessions["sess"]
    state.active_turn_id = "turn-1"
    _patch_turn(monkeypatch, "turn-s")
    for notification in _turn_notifications(
        "turn-s", _item_notification("item/started", _item())
    ):
        fake.notifications.put_nowait(notification)

    await adapter.run_shell_command("sess", "ls")
    await _stream_ended(state)

    assert fake.turn_notification_ids[0] == "turn-s"
    assert [e for e in emitted if e[1] == EventKind.TOOL_CALL]


@pytest.mark.asyncio
async def test_a_command_that_opens_no_turn_is_sent_but_unseen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    emitted: list = []
    adapter, _ = await _session(emitted)
    _patch_turn(monkeypatch, None)

    with pytest.raises(ShellOutputUnavailable, match="output is unavailable"):
        await adapter.run_shell_command("sess", "ls")

    assert emitted == []
    assert adapter._sessions["sess"].starting_turns == 0


@pytest.mark.asyncio
async def test_the_transport_passes_on_a_command_whose_output_is_unseen() -> None:
    async def unseen(session_id: str, command: str) -> None:
        raise ShellOutputUnavailable("no turn")

    adapter = SimpleNamespace(run_shell_command=unseen)
    transport = CodexTransport(None, SimpleNamespace(adapter=adapter))  # type: ignore[arg-type]
    session: Any = SimpleNamespace(id="sess")

    # Not mapped to an HTTP error: the command was sent.
    with pytest.raises(ShellOutputUnavailable):
        await transport.run_shell_command(session, "ls")


@pytest.mark.asyncio
async def test_a_command_is_refused_while_the_thread_cannot_take_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    emitted: list = []
    adapter, fake = await _session(emitted)
    calls = _patch_turn(monkeypatch, "turn-s")
    state = adapter._sessions["sess"]

    state.compacting = True
    with pytest.raises(CodexCompactingError):
        await adapter.run_shell_command("sess", "ls")
    state.compacting = False

    state.pending_approval = object()
    with pytest.raises(CodexBusyError, match="^Codex is waiting on an approval"):
        await adapter.run_shell_command("sess", "ls")

    assert calls == []

    # The transport answers a refusal as a 409, which the runtime notes.
    transport = CodexTransport(None, SimpleNamespace(adapter=adapter))  # type: ignore[arg-type]
    session: Any = SimpleNamespace(id="sess")
    with pytest.raises(HTTPException) as refused:
        await transport.run_shell_command(session, "ls")
    assert refused.value.status_code == 409


@pytest.mark.asyncio
async def test_the_agents_own_command_is_not_the_humans(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    emitted: list = []
    adapter, fake = await _session(emitted)
    agent = {
        "type": "commandExecution",
        "id": "cmd-a",
        "command": "ls",
        "source": "agent",
        "status": "inProgress",
    }
    notifications = [
        _item_notification("item/started", agent),
        _delta("cmd-a", "a\n"),
    ]
    state = adapter._sessions["sess"]
    for notification in notifications:
        await adapter._emit_notification(
            state, notification.method, notification.payload, settle=True
        )

    assert "UserShell" not in {entry[3].get("tool_name") for entry in emitted}
    assert emitted[0][3]["tool_name"] == "Bash"
    assert state.user_shell_item_ids == set()


def test_the_command_is_what_the_human_typed_not_the_wrapper() -> None:
    assert unwrap_shell_command(WRAPPED) == "echo hi; sleep 1"
    assert unwrap_shell_command("bash -c 'ls | wc -l'") == "ls | wc -l"
    assert unwrap_shell_command("ls -l") == "ls -l"
    assert unwrap_shell_command("/bin/bash -lc 'unterminated") == (
        "/bin/bash -lc 'unterminated"
    )


def test_a_thread_read_shows_the_command_as_the_live_stream_does() -> None:
    turn = Turn.model_validate(
        {
            "id": "turn-s",
            "status": "completed",
            "startedAt": 1_700_000_000,
            "completedAt": 1_700_000_010,
            "items": [
                {
                    "type": "commandExecution",
                    "id": "cmd-1",
                    "command": WRAPPED,
                    "cwd": "/tmp/work",
                    "source": "userShell",
                    "status": "completed",
                    "commandActions": [],
                    "aggregatedOutput": "",
                    "exitCode": 0,
                    "durationMs": 30,
                }
            ],
        }
    )

    call, result = turns_to_events([turn], "sess-1")

    assert (call.kind, call.text) == (EventKind.TOOL_CALL, "$ echo hi; sleep 1")
    assert call.metadata["tool_name"] == result.metadata["tool_name"] == "UserShell"
    assert call.metadata["item_id"] == result.metadata["item_id"] == "cmd-1"
    # A command with no output keeps its result: that is what ends it.
    assert (result.kind, result.text) == (EventKind.TOOL_RESULT, "")
    assert result.metadata["is_error"] is False
    assert result.metadata["exit_code"] == 0
