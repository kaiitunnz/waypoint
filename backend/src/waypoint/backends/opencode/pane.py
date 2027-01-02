"""Read the OpenCode TUI's composer: whether the cursor is in it, and whether it
still holds what was typed.

The composer is a box with a ``┃`` bar down its left: the text rows, a blank
row, and a row naming the agent and model, over a lower edge ``╹▀▀``. A theme
with a transparent background draws that edge as blanks, the first in the bar's
colour. Submitted messages echo in ``┃`` boxes higher up, which have no lower
edge.
"""

from waypoint.backends.base import InputBox, PaneView
from waypoint.backends.pane_text import (
    Cell,
    Colour,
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
# What the composer shows in place of a large paste, whitespace removed.
_PASTE_CHIP = "[Pasted~"


def input_box(view: PaneView) -> InputBox | None:
    """The box the cursor is in, or None anywhere else.

    The cursor is in the composer when a ``┃`` left of it runs unbroken down to
    the box's lower edge and the background behind the cursor is what the edge
    fills the box with. Permission prompts and questions have no such edge under
    their fields, and a dialog drawn over the box has another background.
    """
    if not view.cursor_visible:
        return None
    grid = pane_cells(view.rows)
    if view.cursor_y >= len(grid):
        return None
    row = grid[view.cursor_y]
    # A row's trailing blanks with no background are not captured.
    behind = row[view.cursor_x].background if view.cursor_x < len(row) else ()
    # Leftmost first: what is typed may hold a ``┃`` of its own.
    for bar, cell in enumerate(row[: view.cursor_x]):
        if cell.char != _CONTENT:
            continue
        label = _label_over_the_edge(grid, bar, view.cursor_y, behind)
        if label is not None:
            return InputBox.SHELL if label == _SHELL_LABEL else InputBox.MESSAGE
    return None


def _label_over_the_edge(
    grid: list[list[Cell]], bar: int, cursor_y: int, behind: Colour
) -> str | None:
    """The row above the lower edge of the box that the bar in column ``bar``
    closes under the cursor, or None where it closes none."""
    bar_colour = grid[cursor_y][bar].foreground
    for y in range(cursor_y + 1, len(grid)):
        cells = grid[y][bar : bar + 2]
        if cells and cells[0].char == _CONTENT:
            continue
        if not _is_lower_edge(cells, bar_colour, behind):
            return None
        return cell_text(grid[y - 1][bar + 1 :]).strip()
    return None


def _is_lower_edge(cells: list[Cell], bar_colour: Colour, behind: Colour) -> bool:
    """Whether ``cells``, from the bar's column, edge a box filled with ``behind``."""
    match cells:
        case [Cell(char="╹"), Cell(char="▀", foreground=fill)]:
            return behind == fill
        # A transparent background: nothing is filled, and the edge is a blank
        # in the bar's colour.
        case [Cell(char=" ", foreground=colour), *_]:
            return behind == () and colour == bar_colour != ()
    return False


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
    if borders:
        edge = borders[-1]
    else:
        # A transparent background: the composer's bars are the last on screen.
        bars = [i for i, line in enumerate(lines) if _CONTENT in line]
        if not bars:
            return False
        edge = bars[-1] + 1
    # Walk up from the edge over the composer box's contiguous ``┃`` rows,
    # stopping at the blank gap above it. This covers the full typed message —
    # whose start renders at the top of the box, however tall it grows with
    # wrapping or attachment paths — without bleeding into the transcript.
    top = edge
    while top > 0 and _CONTENT in lines[top - 1]:
        top -= 1
    # The row above the edge names the agent and model.
    composer = strip_whitespace(" ".join(lines[top : edge - 1]))
    return probe not in composer and _PASTE_CHIP not in composer
