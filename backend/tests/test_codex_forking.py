"""Which Codex binaries fork part of a thread, and what is read from one."""

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException
from openai_codex.generated.v2_all import Turn

from waypoint.backends.base import ForkPlan
from waypoint.backends.codex import forking
from waypoint.backends.codex.forking import CodexCut
from waypoint.backends.codex.plugin import CodexPlugin
from waypoint.launch_targets import SshLaunchTargetConfig
from waypoint.schemas import (
    EventKind,
    EventRecord,
    ForkAtCompaction,
    ForkBefore,
    ForkFromCompaction,
    ForkThrough,
)


@pytest.mark.parametrize(
    ("reported", "takes"),
    [
        ((0, 143, 0), True),
        ((0, 180, 1), True),
        ((0, 142, 9), False),
        ((0, 136, 0), False),
        # A version that cannot be read is too old.
        (None, False),
    ],
)
@pytest.mark.asyncio
async def test_a_binary_forks_part_of_a_thread_from_0_143(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reported: tuple[int, ...] | None,
    takes: bool,
) -> None:
    binary = tmp_path / "codex"
    binary.write_text("")
    asked: list[list[str]] = []

    def ask(argv: list[str]) -> tuple[int, ...] | None:
        asked.append(argv)
        return reported

    monkeypatch.setattr(forking, "_ask_version", ask)
    versions = forking.CodexVersions()

    assert await versions.takes_a_cut(str(binary), None, None) is takes
    assert await versions.takes_a_cut(str(binary), None, None) is takes
    # Only a version that was read is kept.
    assert asked == [[str(binary)]] * (1 if reported else 2)


def _rollout(tmp_path: Path, *messages: str) -> str:
    path = tmp_path / "rollout.jsonl"
    records = [{"type": "response_item", "payload": {"text": 'a "compacted" word'}}]
    records += [{"type": "compacted", "payload": {"message": m}} for m in messages]
    path.write_text("".join(json.dumps(record) + "\n" for record in records))
    return str(path)


def test_the_summary_is_the_last_compactions_without_its_handoff(
    tmp_path: Path,
) -> None:
    handoff = "You can use this to assist with your own analysis:"
    rollout = _rollout(tmp_path, f"{handoff}\nfirst", f"{handoff}\nsecond")

    assert forking.read_summary(rollout, None) == "second"


def test_a_rollout_that_cannot_be_read_has_no_summary(tmp_path: Path) -> None:
    assert forking.read_summary(str(tmp_path / "gone.jsonl"), None) is None
    assert forking.read_summary(_rollout(tmp_path), None) is None


@pytest.mark.parametrize("remote", [False, True])
@pytest.mark.asyncio
async def test_a_version_that_could_not_be_read_is_asked_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, remote: bool
) -> None:
    binary = tmp_path / "codex"
    binary.write_text("")
    answers = [None, (0, 150, 0)]
    monkeypatch.setattr(forking, "_ask_version", lambda argv: answers.pop(0))
    target = (
        SshLaunchTargetConfig(id="t", name="T", ssh_destination="host")
        if remote
        else None
    )
    versions = forking.CodexVersions()
    ask = lambda: versions.takes_a_cut(str(binary), target, "codex")  # noqa: E731

    assert await ask() is False
    assert await ask() is True
    assert await ask() is True
    assert answers == []


def _turn(turn_id: str, *items: dict[str, Any]) -> Turn:
    return Turn.model_validate(
        {
            "id": turn_id,
            "items": list(items),
            "status": "completed",
            "startedAt": 1_767_225_600,
        }
    )


def _asked(item_id: str, text: str) -> dict[str, Any]:
    return {
        "type": "userMessage",
        "id": item_id,
        "content": [{"type": "text", "text": text}],
    }


def _answered(item_id: str) -> dict[str, Any]:
    return {"type": "agentMessage", "id": item_id, "text": "ok"}


def _compacted(item_id: str) -> dict[str, Any]:
    return {"type": "contextCompaction", "id": item_id}


async def _plan(
    monkeypatch: pytest.MonkeyPatch,
    turns: list[Turn],
    start: Any,
    end: Any,
    *,
    takes_a_cut: bool = True,
) -> ForkPlan:
    events = [
        EventRecord(
            session_id="s",
            ts=datetime(2026, 1, 1, tzinfo=UTC),
            kind=kind,
            text=text,
            metadata={"item_id": item_id} if item_id else {},
            sequence=sequence,
        )
        for sequence, (kind, text, item_id) in enumerate(
            (
                (EventKind.USER_INPUT, "first", "u1"),
                (EventKind.AGENT_OUTPUT, "ok", "a1"),
                (EventKind.SYSTEM_NOTE, "Context compacted", "c1"),
                (EventKind.USER_INPUT, "after", "u2"),
                (EventKind.AGENT_OUTPUT, "ok", "a2"),
            ),
            start=1,
        )
    ]
    monkeypatch.setattr(forking, "read_summary", lambda *args: "The summary.")

    async def takes(*args: Any) -> bool:
        return takes_a_cut

    async def read_thread(*args: Any, **kwargs: Any) -> Any:
        return SimpleNamespace(turns=turns, path="/rollout")

    plugin: Any = SimpleNamespace(
        _takes_a_cut=takes,
        _read_session_thread=read_thread,
        compact_command="/compact",
        compaction_note="Context compacted",
    )
    runtime: Any = SimpleNamespace(
        storage=SimpleNamespace(list_events=lambda session_id: events),
        _find_launch_target=lambda target_id: None,
    )
    session: Any = SimpleNamespace(id="s", launch_target_id=None)
    return await CodexPlugin.plan_fork(plugin, runtime, session, start, end)


_TURNS = [
    _turn("t1", _asked("u1", "first"), _answered("a1")),
    _turn("t2", _compacted("c1")),
    _turn("t3", _asked("u2", "after"), _answered("a2")),
]
_FROM = ForkFromCompaction(kind="compaction")
_AT = ForkAtCompaction(kind="compaction")


@pytest.mark.asyncio
async def test_the_points_of_a_fork_become_turns_of_the_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    to_now = await _plan(monkeypatch, _TURNS, _FROM, None)
    assert (to_now.kind, to_now.cut, to_now.summary) == (
        "compaction",
        None,
        "The summary.",
    )
    assert sorted(to_now.sequences) == [4, 5]

    summary_only = await _plan(monkeypatch, _TURNS, _FROM, _AT)
    assert summary_only.cut == CodexCut("t2")
    assert not summary_only.sequences

    edit = await _plan(
        monkeypatch, _TURNS, _FROM, ForkBefore(kind="before", sequence=4)
    )
    assert (edit.to_compaction, edit.through_message) == (True, None)

    first = await _plan(
        monkeypatch, _TURNS, None, ForkThrough(kind="through", sequence=1)
    )
    assert (first.cut, sorted(first.sequences)) == (CodexCut("t1"), [1, 2])


@pytest.mark.asyncio
async def test_an_older_codex_starts_at_the_compaction_but_ends_only_now(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    to_now = await _plan(monkeypatch, _TURNS, _FROM, None, takes_a_cut=False)
    assert to_now.cut is None

    with pytest.raises(HTTPException) as excinfo:
        await _plan(monkeypatch, _TURNS, None, _AT, takes_a_cut=False)
    assert "0.143.0" in excinfo.value.detail


@pytest.mark.asyncio
async def test_a_compaction_inside_a_turn_cannot_end_a_fork(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    turns = [
        _turn("t1", _asked("u1", "first"), _compacted("c1"), _answered("a1")),
        _turn("t3", _asked("u2", "after"), _answered("a2")),
    ]

    with pytest.raises(HTTPException) as excinfo:
        await _plan(monkeypatch, turns, None, _AT)

    assert "did not end its turn" in excinfo.value.detail
