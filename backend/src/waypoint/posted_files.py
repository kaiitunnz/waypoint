"""Files an agent posts into its own conversation (``waypoint sessions post-files``).

One command is stored as one ``tool_call`` event with the shape Claude Code's
``SendUserFile`` records, which the apps draw as sent files.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import IO, Any

# The tool name the apps draw as sent files.
SENT_FILES_TOOL = "SendUserFile"
# ``metadata["method"]`` of an event Waypoint records for a posted file. No tool
# ran, so it is not counted as a tool call.
POSTED_FILES_METHOD = "waypoint.posted_files"
# The most files one post takes.
MAX_POSTED_FILES = 20
# The longest caption, in characters, one post takes.
MAX_CAPTION_CHARS = 2000


@dataclass(frozen=True)
class PostedFile:
    """One file of a post."""

    # The name it was posted under, which is not a path on this host.
    filename: str
    # The type the upload declared.
    content_type: str | None
    # Its bytes, read once when the file is saved.
    content: IO[bytes]


def posted_files_event(
    item_id: str, filenames: Sequence[str], caption: str | None
) -> tuple[str, dict[str, Any]]:
    """The text and metadata of the event for one post of ``filenames``."""
    tool_input: dict[str, Any] = {"files": list(filenames)}
    if caption:
        tool_input["caption"] = caption
    return f"{SENT_FILES_TOOL}\n{json.dumps(tool_input, indent=2)}", {
        "method": POSTED_FILES_METHOD,
        "item_id": item_id,
        "tool_use_id": item_id,
        "tool_name": SENT_FILES_TOOL,
        "payload": {
            "type": "tool_use",
            "id": item_id,
            "name": SENT_FILES_TOOL,
            "input": tool_input,
        },
    }
