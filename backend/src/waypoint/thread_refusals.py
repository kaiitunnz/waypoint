"""Why a thread is not deleted, in the sentences every client shows as they are."""

from typing import NamedTuple

from waypoint.backends.base import ContinuingThread, ThreadCheckError
from waypoint.schemas import SessionRecord

NOT_REMOVED_DETAIL = "Couldn't remove it. It may already be gone."

# The longest title a sentence quotes whole.
_TITLE_LIMIT = 60
# The most blockers a sentence names.
_NAME_LIMIT = 3


class ThreadRefusal(NamedTuple):
    detail: str
    # The one session in the way, for a client to open.
    session_id: str | None = None


def _quoted(title: str) -> str:
    title = " ".join(title.split())
    if len(title) > _TITLE_LIMIT:
        title = f"{title[: _TITLE_LIMIT - 1].rstrip()}…"
    return f"“{title}”"


def used_by_session(session: SessionRecord) -> ThreadRefusal:
    name = _quoted(session.title or session.id)
    return ThreadRefusal(
        f"The session {name} still uses it. Delete that session first.", session.id
    )


def unchecked(error: ThreadCheckError) -> ThreadRefusal:
    return ThreadRefusal(
        f"Couldn't check whether another thread still needs it: {error}."
    )


def continued(
    continuing: list[ContinuingThread],
    using: dict[str | None, SessionRecord],
    titles: dict[str, str],
    agent: str,
) -> ThreadRefusal:
    """The refusal for a thread that the ``continuing`` ones need. ``using`` holds
    the session on each thread that has one, ``titles`` the listed threads'."""

    def name(other: ContinuingThread) -> str:
        if session := using.get(other.thread_id):
            return _quoted(session.title or session.id)
        if other.archived:
            return "an archived thread"
        title = titles.get(other.thread_id)
        return _quoted(title) if title else other.thread_id

    if len(continuing) == 1:
        [other] = continuing
        if session := using.get(other.thread_id):
            return ThreadRefusal(
                f"The session {name(other)} still needs it. "
                "Delete that session and its thread first.",
                session.id,
            )
        if other.archived:
            # No list here shows an archived thread.
            return ThreadRefusal(
                f"An archived thread still needs it. Delete it with {agent} first."
            )
        return ThreadRefusal(
            f"Another thread, {name(other)}, still needs it. Delete that one first."
        )
    if all(other.archived and other.thread_id not in using for other in continuing):
        return ThreadRefusal(
            f"Archived threads still need it. Delete them with {agent} first."
        )
    names = ", ".join(name(other) for other in continuing[:_NAME_LIMIT])
    if (rest := len(continuing) - _NAME_LIMIT) > 0:
        names = f"{names} and {rest} more"
    return ThreadRefusal(
        f"These still need it: {names}. Delete them and their threads first."
    )
