"""Detect whether the OpenCode TUI composer still holds unsent input.

Used by the tmux transport's submit-confirm loop. The composer is a bordered
box at the bottom of the pane: ``┃`` content lines closed by a ``╹▀▀`` bottom
border. An empty composer shows the ``Ask anything…`` placeholder, a populated
one the typed text (OpenCode renders input, and attachment paths, literally).
Submitted messages echo in ``┃`` boxes higher up, but only the composer box is
closed by a ``╹`` bottom border; the transcript boxes are not. So the composer
is the run of ``┃`` lines directly above the *last* ``╹`` border, and submission
is confirmed by the sent text no longer occupying it.
"""

from waypoint.backends.base import InputBox, PaneView
from waypoint.backends.pane_text import (
    cell_text,
    compact_as_typed,
    pane_cells,
    strip_ansi,
    strip_whitespace,
)

_BORDER = "╹"
_CONTENT = "┃"
# What the composer's last row names in place of the agent and model.
_SHELL_LABEL = "Shell"
_PROBE_LEN = 24


def input_box(view: PaneView) -> InputBox | None:
    """The box the cursor is in, or None anywhere else.

    The cursor is in the composer when a ``┃`` left of it runs unbroken down to
    a ``╹`` and the background behind the cursor is the box's own. Permission
    prompts and questions have no ``╹`` under their fields, and a dialog drawn
    over the box has another background.
    """
    if not view.cursor_visible:
        return None
    grid = pane_cells(view.rows)
    if view.cursor_y >= len(grid):
        return None
    row = grid[view.cursor_y]
    if view.cursor_x >= len(row):
        return None
    bar = next(
        (x for x in range(view.cursor_x - 1, -1, -1) if row[x].char == _CONTENT), None
    )
    if bar is None or row[bar + 1].background != row[view.cursor_x].background:
        return None
    for y in range(view.cursor_y + 1, len(grid)):
        mark = grid[y][bar].char if bar < len(grid[y]) else ""
        if mark == _BORDER:
            label = cell_text(grid[y - 1][bar + 1 :]).strip()
            return InputBox.SHELL if label == _SHELL_LABEL else InputBox.MESSAGE
        if mark != _CONTENT:
            break
    return None


def composer_submitted(pane_text: str, sent_text: str) -> bool:
    """Whether ``sent_text`` has left the OpenCode composer (i.e. was submitted).

    Returns ``True`` when the composer box no longer carries the start of the
    message. An empty message counts as submitted. If the composer box can't be
    located the pane is booting or dead, so nothing has been submitted — return
    ``False`` so the bounded confirm loop keeps retrying.
    """
    probe = compact_as_typed(sent_text)[:_PROBE_LEN]
    if not probe:
        return True
    lines = strip_ansi(pane_text).splitlines()
    borders = [i for i, line in enumerate(lines) if _BORDER in line]
    if not borders:
        return False
    # Walk up from the border over the composer box's contiguous ``┃`` content
    # lines, stopping at the blank gap above it. This covers the full typed
    # message — whose start renders at the top of the box, however tall it grows
    # with wrapping or attachment paths — without bleeding into the transcript,
    # whose echoed user-message boxes carry no ``╹`` border to scan past.
    bottom = borders[-1]
    top = bottom
    while top > 0 and _CONTENT in lines[top - 1]:
        top -= 1
    region = strip_whitespace(" ".join(lines[top:bottom]))
    return probe not in region
