"""Detect whether the Codex TUI composer still holds unsent input.

Used by the tmux transport's submit-confirm loop. Codex renders input — and
attachment paths — as literal text, and an empty composer shows a *rotating*
ghost suggestion rather than a fixed placeholder, so submission can't be keyed
on matching a placeholder. Instead it is keyed on the sent text no longer
occupying the composer prompt line. The composer prompt (``›``) is the
bottom-most prompt line; a submitted message echoes above it with the same
glyph, so only the last ``›`` line is the live composer.
"""

from waypoint.backends.base import InputBox, PaneView
from waypoint.backends.pane_text import (
    blank_ghost,
    cell_text,
    compact_as_typed,
    pane_cells,
    strip_whitespace,
)

_PROMPT = "›"
_SHELL_PROMPT = "!"
# What the composer's rows below its first start with.
_INDENT = "  "
# Enough of the message to be distinctive without tripping over the TUI
# wrapping/truncating a long composer line.
_PROBE_LEN = 24


def input_box(view: PaneView) -> InputBox | None:
    """The box the cursor is in, or None anywhere else.

    The composer's first row starts at the left edge with a bold ``›``, or ``!``
    in shell mode, and its other rows are indented. A sent message's echo is
    dim, the field of a dialog such as rename is not bold or draws its own
    prompt indented, and approvals and pickers hide the cursor.
    """
    if not view.cursor_visible:
        return None
    grid = pane_cells(view.rows)
    for y in range(min(view.cursor_y, len(grid) - 1), -1, -1):
        row = cell_text(grid[y]).rstrip()
        if not row or row.startswith(_INDENT):
            if y == view.cursor_y and row.lstrip().startswith(_PROMPT):
                return None
            continue
        if not grid[y][0].bold or grid[y][0].dim:
            return None
        if row.startswith(_PROMPT):
            return InputBox.MESSAGE
        return InputBox.SHELL if row.startswith(_SHELL_PROMPT) else None
    return None


def composer_submitted(pane_text: str, sent_text: str) -> bool:
    """Whether ``sent_text`` has left the Codex composer (i.e. was submitted).

    Returns ``True`` when the composer prompt line no longer carries the start
    of the message. An empty message counts as submitted. If the composer can't
    be located the pane is booting or dead, so nothing has been submitted —
    return ``False`` so the bounded confirm loop keeps retrying.
    """
    probe = compact_as_typed(sent_text)[:_PROBE_LEN]
    if not probe:
        return True
    # The suggestion in an empty composer is dim, and may well contain a short
    # message.
    lines = blank_ghost(pane_text).splitlines()
    prompt_lines = [line for line in lines if _PROMPT in line]
    if not prompt_lines:
        return False
    return probe not in strip_whitespace(prompt_lines[-1])
