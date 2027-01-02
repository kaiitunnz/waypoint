"""Read the Codex TUI's composer: whether the cursor is in it, and whether it
still holds what was typed.

The composer's first row starts at the left edge with ``›``, or ``!`` in shell
mode, and the rows below are indented. A submitted message echoes above it with
the same glyph, so the composer is the bottom-most such row and those that
follow it, down to the rule or the footer under it. An empty composer shows a *rotating* ghost suggestion rather than a fixed
placeholder, so submission is keyed on the sent text no longer being there.
"""

from waypoint.backends.base import InputBox, PaneView
from waypoint.backends.pane_text import (
    blank_ghost,
    cell_text,
    compact_as_typed,
    pane_cells,
    strip_ansi,
    strip_whitespace,
)

_PROMPT = "›"
_SHELL_PROMPT = "!"
# What the composer's rows below its first start with.
_INDENT = "  "
# What starts the line drawn under the composer, from 0.177.0.
_RULE = "───"
# Enough of the message to be distinctive without tripping over the TUI
# wrapping/truncating a long composer line.
_PROBE_LEN = 24
# What the composer shows in place of a large paste, whitespace removed.
_PASTE_CHIP = "[PastedContent"


def input_box(view: PaneView) -> InputBox | None:
    """The box the cursor is in, or None anywhere else.

    The composer's first row starts at the left edge with a bold ``›``, or ``!``
    in shell mode, and its other rows are indented. A sent message's echo is
    dim, the field of a dialog such as rename is not bold or draws its own bold
    prompt indented, and approvals and pickers hide the cursor.
    """
    if not view.cursor_visible:
        return None
    grid = pane_cells(view.rows)
    for y in range(min(view.cursor_y, len(grid) - 1), -1, -1):
        row = cell_text(grid[y]).rstrip()
        if not row or row.startswith(_INDENT):
            # A dialog draws its field's prompt bold; one that was typed is not.
            text = row.lstrip()
            if (
                y == view.cursor_y
                and text.startswith(_PROMPT)
                and grid[y][len(row) - len(text)].bold
            ):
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

    Returns ``True`` when the composer no longer carries the start of the
    message. An empty message counts as submitted. If the composer can't be
    located the pane is booting or dead, so nothing has been submitted —
    return ``False`` so the bounded confirm loop keeps retrying.
    """
    probe = compact_as_typed(sent_text)[:_PROBE_LEN]
    if not probe:
        return True
    # The suggestion in an empty composer is dim, and may well contain a short
    # message.
    lines = blank_ghost(pane_text).splitlines()
    heads = [
        index
        for index, line in enumerate(lines)
        if line.startswith((_PROMPT, _SHELL_PROMPT))
    ]
    if not heads:
        return False
    head = heads[-1]
    # The rule and the footer may be drawn grey, so their rows are found in the
    # plain text.
    end = _composer_end(strip_ansi(pane_text).splitlines(), head)
    composer = strip_whitespace("".join(lines[head:end]))
    return probe not in composer and _PASTE_CHIP not in composer


def _composer_end(lines: list[str], head: int) -> int:
    """The row after the composer that starts at ``head``. What is under it names
    the model and folder, which may well contain a short message."""
    for end in range(head + 1, len(lines)):
        if lines[end].startswith(_RULE):
            return end
    # No rule: the footer is the last block of rows, below a blank one.
    end = len(lines)
    while end > head + 1 and not lines[end - 1].strip():
        end -= 1
    while end > head + 1 and lines[end - 1].strip():
        end -= 1
    return end
