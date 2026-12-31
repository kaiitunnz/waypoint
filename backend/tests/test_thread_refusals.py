"""The sentences a refused thread delete shows."""

from datetime import UTC, datetime

import pytest

from waypoint.backends.base import ContinuingThread, ThreadCheckError
from waypoint.schemas import SessionRecord, SessionSource, SessionStatus
from waypoint.thread_refusals import (
    ThreadRefusal,
    continued,
    unchecked,
    used_by_session,
)


def _session(title: str | None) -> SessionRecord:
    now = datetime.now(UTC)
    return SessionRecord(
        id="codex-1",
        backend="codex",
        transport="codex_app_server",
        source=SessionSource.MANAGED,
        title=title or "",
        cwd="/work",
        status=SessionStatus.EXITED,
        created_at=now,
        updated_at=now,
        last_event_at=now,
        raw_log_path="/raw",
        structured_log_path="/events",
    )


def test_several_blockers_are_named_and_offer_no_session() -> None:
    continuing = [ContinuingThread(key, False) for key in ("a", "b")]
    using: dict[str | None, SessionRecord] = {"a": _session("Checkout")}

    assert continued(continuing, using, {"b": "Fix the total"}, "Codex") == (
        ThreadRefusal(
            "These still need it: “Checkout”, “Fix the total”. "
            "Delete them and their threads first."
        )
    )


@pytest.mark.parametrize(
    ("with_session", "archived", "said"),
    [
        (False, "", "a, b, c. Delete them first."),
        (
            False,
            "c",
            "a, b, an archived thread. Delete them first. "
            "Delete an archived one with Codex.",
        ),
        (
            True,
            "c",
            "“Checkout”, b, an archived thread. Delete them and their threads first. "
            "Delete an archived one with Codex.",
        ),
    ],
    ids=["no session", "one archived", "one archived and a session"],
)
def test_the_way_out_suits_the_blockers(
    with_session: bool, archived: str, said: str
) -> None:
    continuing = [ContinuingThread(key, key in archived) for key in "abc"]
    using: dict[str | None, SessionRecord] = (
        {"a": _session("Checkout")} if with_session else {}
    )

    detail = continued(continuing, using, {}, "Codex").detail

    assert detail == f"These still need it: {said}"


def test_only_three_blockers_are_named() -> None:
    continuing = [ContinuingThread(key, False) for key in "abcde"]

    assert continued(continuing, {}, {}, "Codex").detail == (
        "These still need it: a, b, c and 2 more. Delete them first."
    )


def test_archived_blockers_are_deleted_with_the_agent() -> None:
    continuing = [ContinuingThread(key, True) for key in ("a", "b")]

    assert continued(continuing, {}, {}, "Codex").detail == (
        "Archived threads still need it. Delete them with Codex first."
    )


def test_a_long_title_is_cut() -> None:
    title = "Add a checkout page to the shop,\n" + "and test it " * 10

    detail = used_by_session(_session(title)).detail

    quoted = detail[detail.index("“") + 1 : detail.index("”")]
    assert quoted == "Add a checkout page to the shop, and test it and test it an…"
    assert len(quoted) == 60


def test_an_untitled_session_is_named_by_its_id() -> None:
    assert used_by_session(_session(None)) == ThreadRefusal(
        "The session “codex-1” still uses it. Delete that session first.", "codex-1"
    )


def test_a_failed_check_says_what_failed() -> None:
    assert unchecked(ThreadCheckError("box did not answer")).detail == (
        "Couldn't check whether another thread still needs it: box did not answer."
    )
