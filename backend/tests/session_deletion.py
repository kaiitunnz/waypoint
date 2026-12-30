"""Deleting a session outright, for a test that wants it gone at once."""

from waypoint.storage import Storage


def delete_session(storage: Storage, session_id: str) -> bool:
    """Delete the session's record and purge its data before returning."""
    deleted = storage.delete_session_record(session_id)
    storage.purge_session_data(session_id)
    return deleted
