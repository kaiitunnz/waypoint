import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from item_stream_harness import (
    AGENT_DELTA,
    NOW,
    append_event,
    codex_metadata,
    seed_session,
)
from restore_harness import make_runtime
from waypoint import events as events_module
from waypoint.backends.base import StreamedItems
from waypoint.backends.codex.plugin import CodexPlugin
from waypoint.backends.registry import get_registry
from waypoint.events import WHOLE_ITEM_KEY, coalesce_events, merge_item_rows
from waypoint.item_streams import ItemStreams, finished_item_spans, is_piece
from waypoint.schemas import EventKind, EventRecord, SessionStatus
from waypoint.storage import ItemSpan, Storage

# Shared with packages/web-core/src/session/mergedItems.test.ts, which holds the
# client's merge to the same sequences.
FIXTURES: list[dict[str, Any]] = json.loads(
    (
        Path(__file__).resolve().parents[2]
        / "packages/web-core/src/session/mergedItems.fixtures.json"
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

    stats = storage.merge_items(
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

    again = storage.merge_items(SESSION, [ItemSpan("msg", 1)], _is_piece)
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
    dry = storage.merge_items(SESSION, spans, _is_piece, apply=False)

    assert (dry.items, dry.rows_before, dry.rows_after) == (1, 2, 1)
    assert storage.list_events(SESSION) == before


def test_merged_item_reaches_a_client_holding_part_of_it(tmp_path: Path) -> None:
    storage = _storage(tmp_path)
    pieces = _reply(storage, "msg", "a", "b", "c", "d")
    storage.merge_items(SESSION, [ItemSpan("msg", 1)], _is_piece)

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
    storage.merge_items(SESSION, [ItemSpan("msg", 1)], _is_piece)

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
    storage.merge_items(
        SESSION, [ItemSpan("msg", later[0].sequence, later[-1].sequence)], _is_piece
    )

    stats = storage.merge_items(
        SESSION, [ItemSpan("msg", first[0].sequence)], _is_piece
    )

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
    storage.merge_items(SESSION, [ItemSpan("msg", 1)], _is_piece)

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
        storage.merge_items(
            SESSION,
            [ItemSpan("msg", first.sequence, second.sequence)],
            _is_piece,
        )
        return merges

    monkeypatch.setattr(storage, "_plan_merge", plan_then_lose_the_race)
    storage.merge_items(SESSION, [ItemSpan("msg", second.sequence)], _is_piece)

    assert _texts(storage) == [("agent_output", "ab"), ("agent_output", "c")]


def test_a_failed_live_merge_leaves_the_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = _storage(tmp_path)
    streams = ItemStreams(storage, get_registry())
    _observe(streams, *_reply(storage, "msg", "a", "b"))

    def locked(*_args: Any, **_kwargs: Any) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(storage, "merge_items", locked)
    streams.finish(SESSION, "msg")

    assert _texts(storage) == [("agent_output", "a"), ("agent_output", "b")]


def test_codex_reports_finished_items_to_the_merger(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    plugin = CodexPlugin()

    plugin.setup(runtime)

    assert plugin.adapter is not None
    assert plugin.adapter._finish_item == runtime.item_streams.finish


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
    assert [event.text for event in runtime.session_events(SESSION)] == ["The end"]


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
