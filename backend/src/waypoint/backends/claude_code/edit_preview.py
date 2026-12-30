"""The diff a Claude file-writing call proposes, for its approval."""

from typing import Any

from waypoint.backends.diff_preview import (
    ChangeType,
    build_preview,
    file_from_old_new,
    unavailable_file,
)

# The tools a diff is built for.
EDIT_TOOLS = frozenset({"Edit", "Write", "MultiEdit"})


def _apply_edit(content: str, edit: dict[str, Any]) -> str:
    """Apply a single Edit/MultiEdit patch, raising ``ValueError`` on mismatch."""
    old = edit.get("old_string")
    new = edit.get("new_string")
    if not isinstance(old, str) or not isinstance(new, str):
        raise ValueError("edit payload did not include old_string/new_string")
    if old == "":
        raise ValueError("edit payload old_string was empty")
    if old not in content:
        raise ValueError("old_string was not found in the current file")
    count = -1 if bool(edit.get("replace_all", False)) else 1
    return content.replace(old, new, count)


def edit_preview(
    tool_name: str, tool_input: dict[str, Any], path: str, current: str | None
) -> dict[str, Any] | None:
    """The preview metadata of the change ``tool_input`` makes to the file at
    ``path``, whose text is ``current``. With ``current`` None, for a file that is
    absent or unreadable, the diff is built from the input alone. None for a tool
    it builds no diff for."""
    old = current or ""
    try:
        change_type: ChangeType = "update"
        match tool_name:
            case "Write":
                new = str(tool_input.get("content") or "")
                if not old:
                    change_type = "add"
            case "Edit":
                if current is not None:
                    new = _apply_edit(old, tool_input)
                else:
                    old = str(tool_input.get("old_string") or "")
                    new = str(tool_input.get("new_string") or "")
            case "MultiEdit":
                edits = [
                    e for e in (tool_input.get("edits") or []) if isinstance(e, dict)
                ]
                if current is not None:
                    new = old
                    for edit in edits:
                        new = _apply_edit(new, edit)
                else:
                    old = "\n".join(str(e.get("old_string") or "") for e in edits)
                    new = "\n".join(str(e.get("new_string") or "") for e in edits)
            case _:
                return None
    except ValueError as exc:
        preview = build_preview("proposed", [unavailable_file(path, str(exc))])
        return preview.model_dump(mode="json") if preview else None
    preview = build_preview(
        "proposed", [file_from_old_new(path, old, new, change_type)]
    )
    return preview.model_dump(mode="json") if preview else None
