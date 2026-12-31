"""What the origin note of a fork of part of a conversation says."""

from types import SimpleNamespace
from typing import Any

import pytest

from waypoint.backends.base import ForkPlan
from waypoint.fork_notes import fork_title, origin_note, preamble
from waypoint.schemas import SessionDeriveRequest


@pytest.mark.parametrize(
    ("plan", "said"),
    [
        (ForkPlan(kind="summary"), ""),
        # A turn a task notification opened has no message to name.
        (ForkPlan(kind="summary", ends_early=True), " · up to an earlier turn"),
        (
            ForkPlan(kind="through", ends_early=True, through_message="one"),
            " · up to “one”",
        ),
        (
            ForkPlan(kind="through", ends_early=True, to_compaction=True),
            " · up to its last compaction",
        ),
        (
            ForkPlan(kind="message", from_message="two", ends_early=True),
            " · from “two” · up to an earlier turn",
        ),
        (ForkPlan(kind="message"), " · from “an earlier message”"),
        (ForkPlan(kind="compaction"), " · from its last compaction"),
        (
            ForkPlan(kind="compaction", ends_early=True, to_compaction=True),
            " · at its last compaction",
        ),
    ],
)
def test_the_note_says_what_the_fork_keeps(plan: ForkPlan, said: str) -> None:
    source: Any = SimpleNamespace(id="s", title="A")

    assert origin_note(source, plan) == f"Forked from “A”{said}"


@pytest.mark.parametrize(
    ("source", "taken", "title"),
    [
        ("A", [], "A (fork #1)"),
        ("A", ["A (fork #1)", "A (fork #3)", "B (fork #9)"], "A (fork #4)"),
        # A fork of a fork is numbered among the same source's.
        ("A (fork #1)", ["A (fork #1)", "A (fork #2)"], "A (fork #3)"),
        # A title of its own makes a base of its own.
        ("A", ["A (fork #2) (fork #7)", "A (btw)"], "A (fork #1)"),
        ("a.b+", ["axb+ (fork #5)"], "a.b+ (fork #1)"),
    ],
)
def test_a_fork_takes_the_next_number_no_session_has(
    source: str, taken: list[str], title: str
) -> None:
    session: Any = SimpleNamespace(id="s", title=source)

    assert fork_title(session, SessionDeriveRequest(), taken) == title


def test_the_notes_of_a_fork_from_a_compaction_say_what_lies_above_them() -> None:
    source: Any = SimpleNamespace(id="s", title="A")
    plan = ForkPlan(kind="compaction", summary="Sum", kept_through=7, keeps_more=True)

    origin, summary = preamble(source, plan)

    assert origin.metadata["kept_through"] == 7
    assert summary.metadata["keeps_more"] is True
    bare = preamble(source, ForkPlan(kind="compaction", summary="Sum"))
    assert "kept_through" not in bare[0].metadata
    assert "keeps_more" not in bare[1].metadata
