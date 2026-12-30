import asyncio
import json
import sqlite3
from pathlib import Path
from typing import Any, cast

import pytest

from item_stream_harness import (
    AGENT_DELTA,
    NOW,
    append_event,
    codex_metadata,
    seed_session,
)
from restore_harness import add_session, make_runtime, started, stub_restores
from session_deletion import delete_session
from waypoint import events as events_module
from waypoint.backends.base import StreamedItems
from waypoint.backends.codex.adapter import CodexClient, CodexSessionState
from waypoint.backends.codex.plugin import CodexPlugin
from waypoint.backends.registry import get_registry
from waypoint.events import WHOLE_ITEM_KEY, coalesce_events, merge_item_rows
from waypoint.item_streams import (
    ItemStreams,
    finished_item_spans,
    is_piece,
    merge_stored_items,
)
from waypoint.schemas import EventKind, EventRecord, SessionStatus
from waypoint.storage import ItemSpan, LockBudget, MergeStats, Storage

# Shared with packages/web-core/src/session/mergedItems.test.ts, which holds the
# client's merge to the same sequences.
FIXTURES: list[dict[str, Any]] = json.loads(
    (
        Path(__file__).resolve().parents[2]
        / "packages/web-core/src/session/mergedItems.fixtures.json"
    ).read_text()
)

# Two replies streaming together, A0 B0 A1 B1 A2 B2.
INTERLEAVED: dict[str, Any] = json.loads(
    (
        Path(__file__).resolve().parents[2]
        / "packages/web-core/src/session/mergedItems.interleaved.json"
    ).read_text()
)

SESSION = "sess"
OUTPUT_DELTA = "item/commandExecution/outputDelta"


def _plugin() -> StreamedItems:
    plugin = get_registry().get("codex")
    assert isinstance(plugin, StreamedItems)
    return plugin


def _is_piece(event: EventRecord) -> bool:
    return is_piece(_plugin(), event)


def _merge(storage: Storage, *args: Any, **kwargs: Any) -> MergeStats:
    return storage.merge_items(*args, **kwargs).stats


def _storage(tmp_path: Path) -> Storage:
    storage = Storage(tmp_path / "waypoint.db")
    seed_session(storage, SESSION)
    return storage


def _append(
    storage: Storage, kind: EventKind, text: str, metadata: dict[str, Any]
) -> EventRecord:
    return append_event(storage, SESSION, kind, text, metadata)


def _reply(
    storage: Storage, item_id: str, *pieces: str, turn: str = "turn-1"
) -> list[EventRecord]:
    return [
        _append(
            storage,
            EventKind.AGENT_OUTPUT,
            piece,
            codex_metadata(AGENT_DELTA, item_id, turn),
        )
        for piece in pieces
    ]


def _texts(storage: Storage) -> list[tuple[str, str]]:
    return [(event.kind, event.text) for event in storage.list_events(SESSION)]


def _observe(streams: ItemStreams, *events: EventRecord) -> None:
    for event in events:
        streams.observe(event)


@pytest.mark.parametrize("fixture", FIXTURES, ids=lambda fixture: fixture["name"])
def test_server_merge_matches_the_client_merge(fixture: dict[str, Any]) -> None:
    rows = [EventRecord.model_validate(event) for event in fixture["events"]]

    merged = merge_item_rows(rows)

    assert merged.text == fixture["merged"]["text"]
    assert merged.metadata == {
        **fixture["merged"]["metadata"],
        WHOLE_ITEM_KEY: rows[-1].sequence,
    }
    assert (merged.id, merged.sequence, merged.ts) == (
        rows[-1].id,
        rows[0].sequence,
        rows[-1].ts,
    )
    [coalesced] = coalesce_events([row.model_dump() for row in rows])
    assert coalesced["text"] == fixture["merged"]["text"]


def test_merge_keeps_one_event_per_item_and_kind(tmp_path: Path) -> None:
    storage = _storage(tmp_path)
    pieces = _reply(storage, "msg", "The ", "end")
    call = _append(
        storage, EventKind.TOOL_CALL, "$ ls", codex_metadata("item/started", "call")
    )
    review = _append(
        storage,
        EventKind.TOOL_RESULT,
        "Auto-review approved\n",
        codex_metadata("item/autoApprovalReview/completed", "call"),
    )
    for chunk in ("a\n", "b\n"):
        _append(
            storage, EventKind.TOOL_RESULT, chunk, codex_metadata(OUTPUT_DELTA, "call")
        )
    outcome = _append(
        storage,
        EventKind.TOOL_RESULT,
        "$ ls\nb\n",
        codex_metadata("item/completed", "call", is_error=False),
    )
    reasoning = [
        _append(
            storage,
            EventKind.AGENT_OUTPUT,
            text,
            codex_metadata(method, "think", item_kind="reasoning"),
        )
        for method, text in [
            ("item/reasoning/summaryTextDelta", "Look"),
            ("item/reasoning/summaryPartAdded", "\n\n"),
            ("item/reasoning/summaryTextDelta", "Act"),
        ]
    ]

    stats = _merge(
        storage,
        SESSION,
        [ItemSpan("msg", 1), ItemSpan("call", review.sequence), ItemSpan("think", 1)],
        _is_piece,
    )

    assert _texts(storage) == [
        ("agent_output", "The end"),
        ("tool_call", "$ ls"),
        ("tool_result", "Auto-review approved\na\nb\n"),
        ("agent_output", "Look\n\nAct"),
    ]
    reply, stored_call, result, thought = storage.list_events(SESSION)
    assert (reply.id, reply.sequence) == (pieces[-1].id, pieces[0].sequence)
    assert stored_call == call
    assert (result.id, result.sequence) == (outcome.id, review.sequence)
    assert result.metadata["is_error"] is False
    assert thought.id == reasoning[-1].id
    assert (stats.items, stats.rows_before, stats.rows_after) == (3, 9, 3)
    assert stats.bytes_after < stats.bytes_before

    again = _merge(storage, SESSION, [ItemSpan("msg", 1)], _is_piece)
    assert again.rows_before == 0


def test_merge_leaves_unstreamed_events_and_dry_runs_write_nothing(
    tmp_path: Path,
) -> None:
    storage = _storage(tmp_path)
    for status in ("[inProgress]", "[completed]"):
        _append(
            storage,
            EventKind.TOOL_RESULT,
            status,
            codex_metadata("turn/plan/updated", "turn-1", item_type="todo_list"),
        )
    _reply(storage, "msg", "a", "b")
    before = storage.list_events(SESSION)

    spans = [ItemSpan("turn-1", 1), ItemSpan("msg", 1)]
    dry = _merge(storage, SESSION, spans, _is_piece, apply=False)

    assert (dry.items, dry.rows_before, dry.rows_after) == (1, 2, 1)
    assert storage.list_events(SESSION) == before


def test_merged_item_reaches_a_client_holding_part_of_it(tmp_path: Path) -> None:
    storage = _storage(tmp_path)
    pieces = _reply(storage, "msg", "a", "b", "c", "d")
    _merge(storage, SESSION, [ItemSpan("msg", 1)], _is_piece)

    for held in pieces[:-1]:
        assert [e.text for e in storage.list_events(SESSION, cursor=held.id)] == [
            "abcd"
        ]
    assert storage.list_events(SESSION, cursor=pieces[-1].id) == []
    for held in pieces[1:]:
        older = storage.list_events_by_message_count(
            SESSION, message_limit=10, before_sequence=held.sequence
        )
        assert [e.text for e in older] == ["abcd"]


def test_merge_does_not_copy_the_text_for_every_piece(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    merged_one_at_a_time: list[str] = []
    original = events_module.merge_event_text

    def counting(existing: dict[str, Any], incoming: dict[str, Any]) -> str:
        merged_one_at_a_time.append(incoming["text"])
        return original(existing, incoming)

    monkeypatch.setattr(events_module, "merge_event_text", counting)
    rows = [
        EventRecord(
            id=i,
            session_id=SESSION,
            ts=NOW,
            kind=EventKind.TOOL_RESULT,
            text=text,
            metadata=codex_metadata(method, "call"),
            sequence=i,
        )
        for i, (method, text) in enumerate(
            [("item/autoApprovalReview/completed", "ok\n")]
            + [(OUTPUT_DELTA, "x")] * 5_000
            + [("item/completed", "x")],
            start=1,
        )
    ]

    merged = merge_item_rows(rows)

    assert merged.text == "ok\n" + "x" * 5_000
    # The run of pieces and the outcome after it.
    assert len(merged_one_at_a_time) == 2


def test_sequences_are_not_reused_after_a_merge(tmp_path: Path) -> None:
    storage = _storage(tmp_path)
    pieces = _reply(storage, "msg", "a", "b", "c")
    _merge(storage, SESSION, [ItemSpan("msg", 1)], _is_piece)

    assert storage.max_sequence(SESSION) == pieces[-1].sequence
    assert storage.next_sequence(SESSION) == pieces[-1].sequence + 1

    seed_session(storage, "clone")
    storage.clone_events(SESSION, "clone")
    assert storage.next_sequence("clone") == pieces[-1].sequence + 1

    [seeded] = storage.seed_events(
        SESSION,
        [
            EventRecord(
                session_id=SESSION,
                ts=NOW,
                kind=EventKind.USER_INPUT,
                text="hi",
                sequence=0,
            )
        ],
    )
    assert seeded.sequence == pieces[-1].sequence + 1


def test_live_items_merge_as_they_finish(tmp_path: Path) -> None:
    storage = _storage(tmp_path)
    streams = ItemStreams(storage, get_registry())

    _observe(streams, *_reply(storage, "done", "a", "b"))
    _observe(streams, *_reply(storage, "running", "c", "d"))
    _observe(streams, *_reply(storage, "other", "x", "y", turn="turn-2"))
    streams.finish(SESSION, "done")
    assert _texts(storage)[:3] == [
        ("agent_output", "ab"),
        ("agent_output", "c"),
        ("agent_output", "d"),
    ]

    _observe(
        streams,
        _append(
            storage,
            EventKind.SYSTEM_NOTE,
            "Turn interrupted",
            codex_metadata("turn/completed"),
        ),
    )
    assert _texts(storage)[:4] == [
        ("agent_output", "ab"),
        ("agent_output", "cd"),
        ("agent_output", "x"),
        ("agent_output", "y"),
    ]
    assert len(storage.list_events(SESSION)) == 5


def test_late_piece_of_a_finished_item_merges_from_its_start(tmp_path: Path) -> None:
    storage = _storage(tmp_path)
    streams = ItemStreams(storage, get_registry())
    _observe(streams, *_reply(storage, "msg", "a", "b"))
    streams.finish(SESSION, "msg")

    _observe(streams, *_reply(storage, "msg", "c", "d"))
    streams.finish(SESSION, "msg")

    assert _texts(storage) == [("agent_output", "abcd")]


def test_output_after_the_next_turn_starts_joins_the_whole_item(
    tmp_path: Path,
) -> None:
    storage = _storage(tmp_path)
    streams = ItemStreams(storage, get_registry())

    def turn_note(method: str, turn: str) -> EventRecord:
        return _append(
            storage, EventKind.SYSTEM_NOTE, method, codex_metadata(method, turn=turn)
        )

    # A command that outlives its turn.
    _observe(streams, *_reply(storage, "long", "a", "b"))
    _observe(streams, turn_note("turn/completed", "turn-1"))
    _observe(streams, turn_note("turn/started", "turn-2"))
    _observe(streams, *_reply(storage, "long", "c", "d"))
    streams.finish(SESSION, "long")

    assert [event.text for event in storage.list_events(SESSION)][0] == "abcd"
    assert len(storage.list_events(SESSION)) == 3


def test_a_merged_event_that_holds_only_a_part_is_never_merged_over(
    tmp_path: Path,
) -> None:
    storage = _storage(tmp_path)
    first = _reply(storage, "msg", "a", "b")
    later = _reply(storage, "msg", "c", "d")
    _merge(
        storage,
        SESSION,
        [ItemSpan("msg", later[0].sequence, later[-1].sequence)],
        _is_piece,
    )

    stats = _merge(storage, SESSION, [ItemSpan("msg", first[0].sequence)], _is_piece)

    assert stats.items == 0
    assert [event.text for event in storage.list_events(SESSION)] == ["a", "b", "cd"]


def test_a_plan_gone_stale_before_the_write_is_made_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = _storage(tmp_path)
    pieces = _reply(storage, "msg", "a", "b", "c")
    plan = storage._plan_merge
    plans = []

    def plan_then_lose_a_row(*args: Any) -> Any:
        plans.append(plan(*args))
        if len(plans) == 1:
            storage.connection.execute(
                "DELETE FROM events WHERE id = ?", (pieces[0].id,)
            )
            storage.connection.commit()
        return plans[-1]

    monkeypatch.setattr(storage, "_plan_merge", plan_then_lose_a_row)
    _merge(storage, SESSION, [ItemSpan("msg", 1)], _is_piece)

    assert len(plans) == 2
    assert _texts(storage) == [("agent_output", "bc")]


def test_a_plan_over_a_row_another_merge_rewrote_is_made_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = _storage(tmp_path)
    first, second, _ = _reply(storage, "msg", "a", "b", "c")
    plan = storage._plan_merge

    def plan_then_lose_the_race(*args: Any) -> Any:
        merges = plan(*args)
        monkeypatch.setattr(storage, "_plan_merge", plan)
        _merge(
            storage,
            SESSION,
            [ItemSpan("msg", first.sequence, second.sequence)],
            _is_piece,
        )
        return merges

    monkeypatch.setattr(storage, "_plan_merge", plan_then_lose_the_race)
    _merge(storage, SESSION, [ItemSpan("msg", second.sequence)], _is_piece)

    assert _texts(storage) == [("agent_output", "ab"), ("agent_output", "c")]


def test_a_failed_live_merge_leaves_the_events_for_a_later_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = _storage(tmp_path)
    streams = ItemStreams(storage, get_registry())
    _observe(streams, *_reply(storage, "msg", "a", "b"))
    merge_items = storage.merge_items

    def locked(*_args: Any, **_kwargs: Any) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(storage, "merge_items", locked)
    streams.finish(SESSION, "msg")
    assert _texts(storage) == [("agent_output", "a"), ("agent_output", "b")]

    monkeypatch.setattr(storage, "merge_items", merge_items)
    streams.finish(SESSION, "msg")

    assert _texts(storage) == [("agent_output", "ab")]


@pytest.mark.asyncio
async def test_a_completed_item_merges_through_the_adapter_the_plugin_builds(
    tmp_path: Path,
) -> None:
    runtime = make_runtime(tmp_path)
    seed_session(runtime.storage, SESSION)
    plugin = CodexPlugin()
    plugin.setup(runtime)
    assert plugin.adapter is not None
    state = CodexSessionState(
        session_id=SESSION,
        cwd="/tmp",
        client=cast(CodexClient, object()),
        request_lock=asyncio.Lock(),
        thread_id="th",
    )
    ids = {"threadId": "th", "turnId": "turn-1", "itemId": "msg"}

    for piece in ("The ", "end"):
        await plugin.adapter._emit_notification(
            state, AGENT_DELTA, {**ids, "delta": piece}, settle=False
        )
    assert [event.text for event in await runtime.session_events(SESSION)] == [
        "The ",
        "end",
    ]
    await plugin.adapter._emit_notification(
        state,
        "item/completed",
        {
            "threadId": "th",
            "turnId": "turn-1",
            "item": {"id": "msg", "type": "agentMessage", "text": "The end"},
        },
        settle=False,
    )

    assert [event.text for event in await runtime.session_events(SESSION)] == [
        "The end"
    ]


def test_live_merge_skips_agents_without_streamed_items(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    seed_session(storage, SESSION, backend="claude_code")
    streams = ItemStreams(storage, get_registry())
    _observe(streams, *_reply(storage, "msg", "a", "b"))

    streams.finish(SESSION, "msg")

    assert len(storage.list_events(SESSION)) == 2


@pytest.mark.asyncio
async def test_runtime_streams_every_piece_and_stores_one(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    seed_session(runtime.storage, SESSION)
    queue = runtime.broadcast.subscribe_session(SESSION)

    for piece in ("The ", "end"):
        await runtime._emit_adapter_event(
            SESSION,
            EventKind.AGENT_OUTPUT,
            piece,
            codex_metadata(AGENT_DELTA, "msg"),
            SessionStatus.RUNNING,
        )
    runtime.item_streams.finish(SESSION, "msg")

    frames = [queue.get_nowait() for _ in range(queue.qsize())]
    assert [
        frame["payload"]["event"]["text"]
        for frame in frames
        if frame["type"] == "event"
    ] == ["The ", "end"]
    assert [event.text for event in await runtime.session_events(SESSION)] == [
        "The end"
    ]


def _spans(storage: Storage, session_ended: bool = False) -> list[str]:
    return [
        span.item_id
        for span in finished_item_spans(
            storage.event_marks_page(SESSION, 0, 1000),
            _plugin(),
            session_ended=lambda: session_ended,
        )
    ]


def test_finished_item_spans_leave_a_running_turn_alone(tmp_path: Path) -> None:
    storage = _storage(tmp_path)
    _reply(storage, "ended-turn", "a", "b", turn="turn-2")
    _append(
        storage,
        EventKind.SYSTEM_NOTE,
        "Turn completed",
        codex_metadata("turn/completed", turn="turn-2"),
    )
    _reply(storage, "abandoned", "a", "b", turn="turn-3")
    _append(
        storage,
        EventKind.SYSTEM_NOTE,
        "Turn started",
        codex_metadata("turn/started", turn="turn-4"),
    )
    _reply(storage, "running", "a", "b", turn="turn-4")
    # Only its completion finishes it: its turn runs on and none follows.
    _reply(storage, "completed", "a", "b", turn="turn-4")
    _append(
        storage,
        EventKind.TOOL_RESULT,
        "a",
        codex_metadata("item/completed", "completed", turn="turn-4"),
    )
    _reply(storage, "single", "a", turn="turn-2")

    assert _spans(storage) == ["ended-turn", "abandoned", "completed"]
    assert _spans(storage, session_ended=True) == [
        "ended-turn",
        "abandoned",
        "running",
        "completed",
    ]


def _interleaved(storage: Storage) -> list[EventRecord]:
    return [
        _append(storage, EventKind(event["kind"]), event["text"], event["metadata"])
        for event in INTERLEAVED["events"]
    ]


def _assert_interleaved_items_are_whole(
    storage: Storage, pieces: list[EventRecord]
) -> None:
    a_text, b_text = INTERLEAVED["texts"].values()
    events = storage.list_events(SESSION)
    assert [event.text for event in events] == [a_text, b_text]
    # Each stands where its first piece did, under the id of its last.
    assert [(event.sequence, event.id) for event in events] == [
        (pieces[0].sequence, pieces[4].id),
        (pieces[1].sequence, pieces[5].id),
    ]
    assert [event.metadata[WHOLE_ITEM_KEY] for event in events] == [
        pieces[4].sequence,
        pieces[5].sequence,
    ]


def test_items_streaming_together_merge_into_one_event_each(tmp_path: Path) -> None:
    storage = _storage(tmp_path)
    pieces = _interleaved(storage)

    spans = finished_item_spans(
        storage.event_marks_page(SESSION, 0, 1000),
        _plugin(),
        session_ended=lambda: True,
    )
    stats = _merge(storage, SESSION, spans, _is_piece)

    assert (stats.items, stats.rows_before, stats.rows_after) == (2, 6, 2)
    _assert_interleaved_items_are_whole(storage, pieces)


def test_live_items_streaming_together_merge_as_each_finishes(tmp_path: Path) -> None:
    storage = _storage(tmp_path)
    streams = ItemStreams(storage, get_registry())
    a_id, b_id = INTERLEAVED["texts"]

    pieces: list[EventRecord] = []
    for index, event in enumerate(INTERLEAVED["events"]):
        pieces.append(
            _append(storage, EventKind(event["kind"]), event["text"], event["metadata"])
        )
        streams.observe(pieces[-1])
        if index == 4:
            streams.finish(SESSION, a_id)
            assert storage.list_events(SESSION)[0].text == INTERLEAVED["texts"][a_id]
    streams.finish(SESSION, b_id)

    # The merge of A freed sequences 3 and 5, and B's last piece was not reused.
    assert pieces[5].sequence == 6
    _assert_interleaved_items_are_whole(storage, pieces)


def test_a_turn_end_merges_the_items_streaming_together(tmp_path: Path) -> None:
    storage = _storage(tmp_path)
    streams = ItemStreams(storage, get_registry())
    pieces = _interleaved(storage)
    _observe(streams, *pieces)

    _observe(
        streams,
        _append(
            storage,
            EventKind.SYSTEM_NOTE,
            "Turn completed",
            codex_metadata("turn/completed"),
        ),
    )

    assert [event.text for event in storage.list_events(SESSION)][:2] == list(
        INTERLEAVED["texts"].values()
    )


def test_an_items_kinds_are_finished_together(tmp_path: Path) -> None:
    storage = _storage(tmp_path)
    # Its replies stream in a turn that goes on, its output in one that has ended.
    for kind, method, turn, text in (
        (EventKind.AGENT_OUTPUT, AGENT_DELTA, "turn-2", "a"),
        (EventKind.TOOL_RESULT, OUTPUT_DELTA, "turn-1", "x"),
        (EventKind.AGENT_OUTPUT, AGENT_DELTA, "turn-2", "b"),
        (EventKind.TOOL_RESULT, OUTPUT_DELTA, "turn-1", "y"),
        (EventKind.AGENT_OUTPUT, AGENT_DELTA, "turn-2", "c"),
    ):
        _append(storage, kind, text, codex_metadata(method, "mixed", turn))
    _append(
        storage,
        EventKind.SYSTEM_NOTE,
        "Turn completed",
        codex_metadata("turn/completed", turn="turn-1"),
    )

    assert _spans(storage) == []

    _append(
        storage,
        EventKind.SYSTEM_NOTE,
        "Turn completed",
        codex_metadata("turn/completed", turn="turn-2"),
    )
    [span] = finished_item_spans(
        storage.event_marks_page(SESSION, 0, 1000),
        _plugin(),
        session_ended=lambda: False,
    )
    _merge(storage, SESSION, [span], _is_piece)

    assert span.first_sequence == 1
    assert _texts(storage)[:2] == [("agent_output", "abc"), ("tool_result", "xy")]


def test_events_sharing_a_sequence_are_never_merged(tmp_path: Path) -> None:
    storage = _storage(tmp_path)
    first, second = _reply(storage, "msg", "a", "b")
    # Clients drop an event whose sequence they hold, so a merge would lose it.
    storage.connection.execute(
        "UPDATE events SET sequence = ? WHERE id = ?", (first.sequence, second.id)
    )
    storage.connection.commit()

    stats = _merge(storage, SESSION, [ItemSpan("msg", first.sequence)], _is_piece)

    assert stats.items == 0
    assert _texts(storage) == [("agent_output", "a"), ("agent_output", "b")]


def test_an_item_whose_first_sequence_another_event_holds_is_not_merged(
    tmp_path: Path,
) -> None:
    storage = _storage(tmp_path)
    first, _ = _reply(storage, "msg", "a", "b")
    note = _append(storage, EventKind.SYSTEM_NOTE, "note", {})
    # The merged event would stand where the note does, and clients drop one.
    storage.connection.execute(
        "UPDATE events SET sequence = ? WHERE id = ?", (first.sequence, note.id)
    )
    storage.connection.commit()

    stats = _merge(storage, SESSION, [ItemSpan("msg", first.sequence)], _is_piece)

    assert stats.items == 0
    assert len(storage.list_events(SESSION)) == 3


def test_an_item_that_began_before_the_server_watched_is_left_to_the_command(
    tmp_path: Path,
) -> None:
    storage = _storage(tmp_path)
    streams = ItemStreams(storage, get_registry())
    # As when a restart cut a stream and its later pieces were stored.
    _reply(storage, "cut", "a", "b")
    resumed = _reply(storage, "cut", "c", "d")
    _observe(streams, *resumed)

    streams.finish(SESSION, "cut")
    assert [text for _, text in _texts(storage)] == ["a", "b", "c", "d"]

    [span] = finished_item_spans(
        storage.event_marks_page(SESSION, 0, 1000),
        _plugin(),
        session_ended=lambda: True,
    )
    _merge(storage, SESSION, [span], _is_piece)
    assert _texts(storage) == [("agent_output", "abcd")]


class _Clock:
    """Each item's write takes a second."""

    def __init__(self, storage: Storage, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = 0.0
        write = storage._write_merge

        def slow_write(*args: Any) -> None:
            self.now += 1.0
            write(*args)

        monkeypatch.setattr(storage, "_write_merge", slow_write)
        monkeypatch.setattr("waypoint.storage.monotonic", lambda: self.now)


def _replies(storage: Storage, *item_ids: str, piece: str = "a") -> list[ItemSpan]:
    return [
        ItemSpan(item_id, _reply(storage, item_id, piece, piece)[0].sequence)
        for item_id in item_ids
    ]


def _merged_size(storage: Storage, span: ItemSpan) -> int:
    return _merge(storage, SESSION, [span], _is_piece, apply=False).bytes_after


def _cost(storage: Storage, span: ItemSpan) -> tuple[int, int]:
    """What the transaction of a span handles: bytes and events."""
    stats = _merge(storage, SESSION, [span], _is_piece, apply=False)
    return max(stats.bytes_before, stats.bytes_after), stats.rows_before


def test_a_transaction_starts_no_item_once_the_budget_is_spent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = _storage(tmp_path)
    spans = _replies(storage, "one", "two", "three")
    _Clock(storage, monkeypatch)
    still_stored = storage._still_stored
    checked: list[int] = []

    def spy(merge: Any) -> bool:
        checked.append(merge.event.id)
        return still_stored(merge)

    monkeypatch.setattr(storage, "_still_stored", spy)
    budget = LockBudget(seconds=1.5, bytes=10**9, rows=10**9)

    first = storage.merge_items(SESSION, spans, _is_piece, budget=budget)

    # The lock has been held for 2 s when the third would start, so the third is
    # not even checked.
    assert (first.stats.items, first.stats.deferred, first.left) == (2, 0, spans[2:])
    assert len(checked) == 2
    assert [text for _, text in _texts(storage)] == ["aa", "aa", "a", "a"]

    rest = storage.merge_items(SESSION, first.left, _is_piece, budget=budget)

    assert (rest.stats.items, rest.left) == (1, [])
    assert [text for _, text in _texts(storage)] == ["aa", "aa", "aa"]


def test_a_transaction_handles_no_more_than_the_budget_in_bytes_and_events(
    tmp_path: Path,
) -> None:
    storage = _storage(tmp_path)
    spans = _replies(storage, "one", "two", "three")
    sizes = [_cost(storage, span)[0] for span in spans]
    roomy = 10**9

    by_bytes = storage.merge_items(
        SESSION, spans, _is_piece, budget=LockBudget(99, sizes[0] + sizes[1], roomy)
    )

    assert (by_bytes.stats.items, by_bytes.left) == (2, spans[2:])
    assert [text for _, text in _texts(storage)] == ["aa", "aa", "a", "a"]


def test_a_transaction_replaces_no_more_events_than_the_budget(
    tmp_path: Path,
) -> None:
    storage = _storage(tmp_path)
    spans = _replies(storage, "one", "two", "three")

    # Each item replaces two events, and a transaction takes the first beyond
    # the limit as it would any other, then no more.
    result = storage.merge_items(
        SESSION, spans, _is_piece, budget=LockBudget(99, 10**9, 3)
    )

    assert (result.stats.items, result.stats.deferred, result.left) == (1, 0, spans[1:])


def test_an_item_over_the_budget_by_itself_is_deferred_untouched(
    tmp_path: Path,
) -> None:
    storage = _storage(tmp_path)
    small = _replies(storage, "small")
    large = _replies(storage, "large", piece="x" * 500)
    spans = [*small, *large, *_replies(storage, "tiny")]
    budget = LockBudget(99, 2 * _cost(storage, small[0])[0] + 10, 10**9)

    result = storage.merge_items(SESSION, spans, _is_piece, budget=budget)

    assert (result.stats.items, result.stats.deferred, result.left) == (2, 1, [])
    assert [text for _, text in _texts(storage)] == ["aa", "x" * 500, "x" * 500, "aa"]
    # Unbounded, nothing waits on the lock.
    assert _merge(storage, SESSION, spans, _is_piece).items == 1


def test_an_item_with_many_events_is_deferred_however_small_it_ends(
    tmp_path: Path,
) -> None:
    storage = _storage(tmp_path)
    many = ItemSpan("many", _reply(storage, "many", *("a",) * 20)[0].sequence)
    merged_size = _merged_size(storage, many)
    replaced_size = _cost(storage, many)[0]
    assert replaced_size > 4 * merged_size

    for budget in (
        # Under what it replaces, over what it writes.
        LockBudget(99, replaced_size - 1, 10**9),
        # Under the events it replaces.
        LockBudget(99, 10**9, 19),
    ):
        result = storage.merge_items(SESSION, [many], _is_piece, budget=budget)
        assert (result.stats.items, result.stats.deferred) == (0, 1)
    assert len(storage.list_events(SESSION)) == 20


def test_a_dry_run_reports_the_items_a_budget_would_defer(tmp_path: Path) -> None:
    storage = _storage(tmp_path)
    spans = _replies(storage, "one", "two", "three")

    result = storage.merge_items(
        SESSION, spans, _is_piece, apply=False, budget=LockBudget(99, 1, 99)
    )

    assert (result.stats.items, result.stats.deferred) == (0, 3)
    assert len(storage.list_events(SESSION)) == 6


def test_nothing_is_planned_while_the_lock_is_held_under_a_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = _storage(tmp_path)
    spans = _replies(storage, "one", "two")
    plans: list[str] = []
    plan = storage._plan_merge

    def counting(session_id: str, span: ItemSpan, is_piece: Any) -> Any:
        plans.append(span.item_id)
        return plan(session_id, span, is_piece)

    monkeypatch.setattr(storage, "_plan_merge", counting)
    stale = iter([False, False])
    still_stored = storage._still_stored
    monkeypatch.setattr(
        storage,
        "_still_stored",
        lambda merge: next(stale, True) and still_stored(merge),
    )
    budget = LockBudget(99, 10**9, 10**9)

    first = storage.merge_items(SESSION, spans, _is_piece, budget=budget)

    # Another process has merged both since they were planned: they wait for a
    # plan made outside the lock.
    assert plans == ["one", "two"]
    assert (first.stats.items, first.left) == (0, spans)
    assert len(storage.list_events(SESSION)) == 4

    second = storage.merge_items(SESSION, first.left, _is_piece, budget=budget)

    assert (second.stats.items, second.left) == (2, [])
    assert plans == ["one", "two", "one", "two"]


def test_an_item_deferred_beyond_a_break_is_counted_once(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    seed_session(storage, SESSION, SessionStatus.EXITED)
    small = _replies(storage, *(f"s{n}" for n in range(5)))
    _replies(storage, "large", piece="x" * 500)
    budget = LockBudget(99, 2 * _merged_size(storage, small[0]) + 10, 10**9)

    report = merge_stored_items(
        storage, get_registry(), apply=True, budget=budget, pause_seconds=0
    )

    # Two items fit a transaction, so the large one lay beyond two breaks.
    assert (report.stats.items, report.stats.deferred) == (5, 1)


def test_maintenance_goes_on_through_the_spans_a_budget_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    seed_session(storage, SESSION, SessionStatus.EXITED)
    _replies(storage, "one", "two", "three")
    _Clock(storage, monkeypatch)

    report = merge_stored_items(
        storage,
        get_registry(),
        apply=True,
        budget=LockBudget(1.5, 10**9, 10**9),
        pause_seconds=0,
    )

    assert (report.stats.items, report.stats.deferred) == (3, 0)
    assert [text for _, text in _texts(storage)] == ["aa", "aa", "aa"]


def test_maintenance_counts_the_items_a_budget_defers(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    seed_session(storage, SESSION, SessionStatus.EXITED)
    _replies(storage, "one", "two", "three")

    report = merge_stored_items(
        storage,
        get_registry(),
        apply=True,
        budget=LockBudget(99, 1, 99),
        pause_seconds=0,
    )

    assert (report.sessions, report.stats.items, report.stats.deferred) == (1, 0, 3)
    assert len(storage.list_events(SESSION)) == 6
    assert (
        storage.connection.execute("SELECT sequence_floor FROM sessions").fetchone()[0]
        is None
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("through", ["session row", "event"])
async def test_an_exited_session_merges_its_open_items_and_is_forgotten(
    tmp_path: Path, through: str
) -> None:
    storage = _storage(tmp_path)
    streams = ItemStreams(storage, get_registry())
    streams.attach(asyncio.get_running_loop())
    # Neither finishes: the process is gone before the turn ends.
    _observe(streams, *_reply(storage, "one", "a", "b"))
    _observe(streams, *_reply(storage, "two", "c", "d"))
    assert len(storage.list_events(SESSION)) == 4

    if through == "session row":
        storage.update_session(SESSION, status=SessionStatus.EXITED)
    else:
        _append(
            storage,
            EventKind.SYSTEM_NOTE,
            "Session terminated",
            {"status": SessionStatus.EXITED},
        )
    await asyncio.sleep(0)

    assert [text for _, text in _texts(storage)][:2] == ["ab", "cd"]
    assert SESSION not in streams._items
    # Resumed, it streams new items from the start.
    storage.update_session(SESSION, status=SessionStatus.RUNNING)
    _observe(streams, *_reply(storage, "three", "e", "f", turn="turn-2"))
    streams.finish(SESSION, "three")
    assert [
        event.text
        for event in storage.list_events(SESSION)
        if event.kind == EventKind.AGENT_OUTPUT
    ] == ["ab", "cd", "ef"]


@pytest.mark.asyncio
async def test_a_session_that_keeps_running_is_left_alone_and_a_detached_merger_is_deaf(
    tmp_path: Path,
) -> None:
    storage = _storage(tmp_path)
    streams = ItemStreams(storage, get_registry())
    loop = asyncio.get_running_loop()
    streams.attach(loop)
    _observe(streams, *_reply(storage, "one", "a", "b"))

    storage.update_session(SESSION, status=SessionStatus.RUNNING)
    await asyncio.sleep(0)
    assert len(storage.list_events(SESSION)) == 2

    streams.detach()
    storage.update_session(SESSION, status=SessionStatus.EXITED)
    await asyncio.sleep(0)
    assert len(storage.list_events(SESSION)) == 2


@pytest.mark.asyncio
async def test_the_runtime_merges_items_of_a_session_that_exits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path)
    add_session(runtime, SESSION, status=SessionStatus.RUNNING)
    stub_restores(monkeypatch, {})
    async with started(runtime):
        for piece in ("The ", "end"):
            await runtime._emit_adapter_event(
                SESSION,
                EventKind.AGENT_OUTPUT,
                piece,
                codex_metadata(AGENT_DELTA, "msg"),
                SessionStatus.RUNNING,
            )

        await runtime.terminate(SESSION)
        await asyncio.sleep(0)

        assert [
            event.text
            for event in await runtime.session_events(SESSION)
            if event.kind == EventKind.AGENT_OUTPUT
        ] == ["The end"]
    assert runtime.item_streams not in runtime.storage._session_write_listeners


@pytest.mark.asyncio
async def test_the_context_watch_and_the_item_merger_hear_the_same_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path)
    add_session(runtime, SESSION, status=SessionStatus.RUNNING)
    stub_restores(monkeypatch, {})
    heard: list[tuple[str, str, dict[str, Any]]] = []

    def spy(name: str, listener: Any) -> None:
        on_write = listener.on_write

        def recording(session_id: str, written: Any) -> None:
            heard.append((name, session_id, dict(written)))
            on_write(session_id, written)

        monkeypatch.setattr(listener, "on_write", recording)

    async with started(runtime):
        spy("watch", runtime.context_watch._index)
        spy("items", runtime.item_streams)

        runtime.storage.update_session(SESSION, status=SessionStatus.IDLE)

    assert [
        (name, session_id, write["status"]) for name, session_id, write in heard
    ] == [
        ("watch", SESSION, SessionStatus.IDLE),
        ("items", SESSION, SessionStatus.IDLE),
    ]
    assert heard[0][2] == heard[1][2]


def test_a_closed_loop_is_ignored_when_a_session_exits(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    storage = _storage(tmp_path)
    streams = ItemStreams(storage, get_registry())
    loop = asyncio.new_event_loop()
    streams.attach(loop)
    loop.close()

    with caplog.at_level("ERROR"):
        storage.update_session(SESSION, status=SessionStatus.EXITED)

    assert caplog.records == []


@pytest.mark.asyncio
async def test_a_deleted_session_is_forgotten(tmp_path: Path) -> None:
    storage = _storage(tmp_path)
    streams = ItemStreams(storage, get_registry())
    streams.attach(asyncio.get_running_loop())
    _observe(streams, *_reply(storage, "one", "a", "b"))
    assert SESSION in streams._items

    delete_session(storage, SESSION)
    await asyncio.sleep(0)

    assert (SESSION in streams._items, SESSION in streams._watched_from) == (
        False,
        False,
    )


def test_an_item_event_just_before_a_new_one_is_found_and_one_further_back_is_not(
    tmp_path: Path,
) -> None:
    storage = _storage(tmp_path)
    for _ in range(3):
        _append(storage, EventKind.SYSTEM_NOTE, "note", {})
    _reply(storage, "old", "a")  # sequence 4
    for _ in range(4):
        _append(storage, EventKind.SYSTEM_NOTE, "note", {})

    # Within 5 of sequence 9 reaches back to 4; within 4 stops short of it.
    assert storage.has_item_events_before(SESSION, "old", 9, 5)
    assert not storage.has_item_events_before(SESSION, "old", 9, 4)
    assert not storage.has_item_events_before(SESSION, "old", 4, 5)
    assert not storage.has_item_events_before(SESSION, "other", 9, 5)


def test_a_session_watched_for_a_while_is_not_searched_for_earlier_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = _storage(tmp_path)
    streams = ItemStreams(storage, get_registry())
    monkeypatch.setattr("waypoint.item_streams._HEAD_LOOKBACK_SEQUENCES", 3)
    searches: list[str] = []
    has_events = storage.has_item_events_before

    def spy(session_id: str, item_id: str, *args: Any) -> bool:
        searches.append(item_id)
        return has_events(session_id, item_id, *args)

    monkeypatch.setattr(storage, "has_item_events_before", spy)

    _observe(streams, *_reply(storage, "first", "a"))
    _observe(streams, *_reply(storage, "second", "b"))
    _observe(streams, *_reply(storage, "third", "c"))
    _observe(streams, *_reply(storage, "fourth", "d"))

    # Fourth began three sequences after the first event watched.
    assert searches == ["first", "second", "third"]
