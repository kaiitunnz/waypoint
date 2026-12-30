"""The files on the session's host that a plan or an edit card is built from.

Every function here blocks, and none raises.
"""

import posixpath
from typing import Any, NamedTuple

from waypoint.backends.claude_code.edit_preview import EDIT_TOOLS, edit_preview
from waypoint.backends.claude_tty import pane_dialog
from waypoint.backends.claude_tty.byte_source import Absent, TranscriptTreeReader
from waypoint.backends.claude_tty.pending_calls import PendingCall
from waypoint.backends.diff_preview import DEFAULT_MAX_FILE_BYTES

# The most of a plan file read; a longer plan counts as unreadable.
_PLAN_LIMIT = 1024 * 1024


class DiffBasis(NamedTuple):
    """The file a card's diff was made from."""

    # Its whole path on the session's host.
    path: str
    # A digest of its bytes then; None when it wasn't there.
    digest: str | None


def expand_home(reader: TranscriptTreeReader, path: str | None) -> str | None:
    """``path`` with ``~`` as the session host's home, so a plan is known by one
    name however its footer draws it."""
    if path is None or not path.startswith("~/"):
        return path
    home = reader.home_dir()
    return posixpath.join(home, path[2:]) if home else path


def read_plan(reader: TranscriptTreeReader, path: str | None) -> str | None:
    """The plan file's text as Claude holds it, or None when it can't be read
    whole."""
    if path is None:
        return None
    if not isinstance(data := reader.read_whole(path, _PLAN_LIMIT), bytes):
        return None
    try:
        text = data.decode()
    except UnicodeDecodeError:
        return None
    return text if text.strip() else None


def read_diff(
    reader: TranscriptTreeReader, call: PendingCall | None, new_file: bool
) -> tuple[dict[str, Any] | None, DiffBasis | None]:
    """The diff an edit call proposes and the file it was made from. None for one
    whose file can't be read whole, which leaves the card without the change.

    ``new_file`` says the dialog asks to create the file.
    """
    if call is None or call.name not in EDIT_TOOLS:
        return None, None
    path = call.input.get("file_path")
    if not isinstance(path, str) or not path:
        return None, None
    target = path if path.startswith(("/", "~")) else None
    if target is None:
        if not call.cwd:
            return None, None
        target = posixpath.join(call.cwd, path)
    data = reader.read_whole(target, DEFAULT_MAX_FILE_BYTES)
    if data is Absent.ABSENT:
        # Only a new file has no old text; anything else was read wrong.
        if not (call.name == "Write" and new_file):
            return None, None
        return edit_preview(call.name, call.input, path, None), DiffBasis(target, None)
    if data is None:
        return None, None
    try:
        text = data.decode()
    except UnicodeDecodeError:
        return None, None
    return (
        edit_preview(call.name, call.input, path, text.replace("\r\n", "\n")),
        DiffBasis(target, pane_dialog.digest(data)),
    )


def file_changed(reader: TranscriptTreeReader, basis: DiffBasis | None) -> bool | None:
    """Whether the file behind a card's diff has changed; None when it can't be
    read now."""
    if basis is None:
        return False
    data = reader.read_whole(basis.path, DEFAULT_MAX_FILE_BYTES)
    if data is None:
        return None
    current = None if data is Absent.ABSENT else pane_dialog.digest(data)
    return current != basis.digest
