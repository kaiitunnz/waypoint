"""An OpenCode conversation's turns, and the cut a fork names."""

from typing import Any

from waypoint.backends.opencode import forking


def _user(message_id: str, text: str) -> dict[str, Any]:
    return {"id": message_id, "type": "user", "text": text, "time": {"created": 1000}}


def _reply(message_id: str, *part_ids: str) -> dict[str, Any]:
    parts = [{"id": part_id} for part_id in part_ids]
    return {"id": message_id, "type": "assistant", "content": parts}


def _compaction(message_id: str, keep_id: str) -> dict[str, Any]:
    return {
        "id": message_id,
        "type": "compaction",
        "summary": "The summary.",
        "metadata": {"keepID": keep_id},
        "time": {"created": 2000},
    }


_CONVERSATION = [
    _user("m1", "first"),
    _reply("m2", "p1", "p2"),
    {"id": "m3", "type": "shell", "command": "ls", "shellID": "sh1"},
    _user("m4", "third"),
    _reply("m5", "p3"),
]


def test_a_turn_opens_at_a_prompt_or_a_command() -> None:
    read = forking.read_turns(_CONVERSATION)

    assert [turn.prompts for turn in read.turns] == [
        ("first",),
        ("!ls",),
        ("third",),
    ]
    assert read.turns[0].keys == {"m1", "m2", "p1", "p2"}
    assert "sh1" in read.turns[1].keys
    assert read.compaction is None


def test_a_cut_stops_before_the_next_turns_first_message() -> None:
    read = forking.read_turns(_CONVERSATION)

    assert read.cut_after(0) == forking.OpenCodeCut("m3")
    assert read.cut_after(1) == forking.OpenCodeCut("m4")
    # Nothing to leave out after the last turn.
    assert read.cut_after(2) == forking.OpenCodeCut(None)


def test_a_compaction_is_a_turn_that_names_what_it_kept() -> None:
    read = forking.read_turns(
        [*_CONVERSATION, _compaction("m6", "m4"), _user("m7", "after")]
    )

    compaction = read.compaction
    assert compaction is not None
    assert compaction.turn == 3 and read.turns[3].compaction
    assert compaction.summary == "The summary."
    assert compaction.kept == {"m4", "m5", "p3"}
    assert compaction.kept_prompts == ("third",)
    assert read.cut_after(compaction.turn) == forking.OpenCodeCut("m7")


def test_a_fork_maps_the_messages_it_copied_to_their_new_ids() -> None:
    copied = [{**message, "id": f"new-{message['id']}"} for message in _CONVERSATION]

    renamed = forking.renamed_messages(_CONVERSATION, copied[:3])

    assert renamed == {"m1": "new-m1", "m2": "new-m2", "m3": "new-m3"}
    # A message of another kind in the same place is not the one copied.
    assert forking.renamed_messages([_user("m1", "a")], [_reply("x")]) == {}
