"""What the origin note of a fork of part of a conversation says."""

from types import SimpleNamespace
from typing import Any

import pytest

from waypoint.backends.base import ForkPlan
from waypoint.fork_notes import origin_note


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
