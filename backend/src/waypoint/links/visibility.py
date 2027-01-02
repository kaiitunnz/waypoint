"""Which sessions a linked server can see: those Waypoint launched or imported.

A terminal it only attached to may be a plain shell, where a message would run as
commands, and the assistant and one-shot sessions are the server's own."""

from fastapi import HTTPException, status

from waypoint.refusals import RefusalError
from waypoint.schemas import SessionRecord, SessionSource
from waypoint.storage import Storage


def visible_to_links(session: SessionRecord) -> bool:
    return session.source is SessionSource.MANAGED


def linked_session(storage: Storage, session_id: str) -> SessionRecord:
    """The session a linked server names, or the refusal of it."""
    session = storage.get_session(session_id)
    if session is not None and session.source is SessionSource.ATTACHED_TMUX:
        raise RefusalError(
            status.HTTP_409_CONFLICT,
            "A link cannot reach an attached terminal",
            "link-attached-terminal",
        )
    if session is None or not visible_to_links(session):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="session not found"
        )
    return session
