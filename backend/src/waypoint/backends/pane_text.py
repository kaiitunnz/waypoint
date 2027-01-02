"""Shared helpers for the text typed into and captured from tmux panes.

A pane captured with ``tmux capture-pane -e`` carries CSI / OSC / two-byte
escape sequences interleaved with the text, and wraps or pads composer lines —
both of which shred the substring and regex anchors the per-backend pane probes
rely on. Strip them before any matching.
"""

import re
import unicodedata
from collections.abc import Iterable, Iterator
from typing import NamedTuple

_TAB_AS_SPACES = "    "
# Control characters would be read as keys (ESC starts a sequence, and one can end
# a bracketed paste); tab and LF stay.
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
# The two-byte form comes last: its range holds ``]``, which opens an OSC.
_ANSI_RE = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])"
)
_WHITESPACE_RE = re.compile(r"\s+")
_TOKEN_RE = re.compile(
    r"\x1b\[(?P<sgr>[0-9;]*)m|(?P<escape>" + _ANSI_RE.pattern + r")|(?P<char>[\s\S])"
)
_BOLD = 1
_DIM = 2
_INVERSE = 7
_NORMAL_INTENSITY = 22
_INVERSE_OFF = 27
_FOREGROUND = 38
_DEFAULT_FOREGROUND = 39
_BACKGROUND = 48
_DEFAULT_BACKGROUND = 49
# The 16 colours one code sets, by their number in the 256-colour palette.
_FOREGROUNDS = {**{30 + n: n for n in range(8)}, **{90 + n: 8 + n for n in range(8)}}
_BACKGROUNDS = {code + 10: number for code, number in _FOREGROUNDS.items()}
_ZERO_WIDTH = frozenset({"Cc", "Cf", "Me", "Mn"})
# The 16-colour foreground that reads as grey.
_BRIGHT_BLACK = 90
# The other foregrounds one code sets: the rest of the 16 colours and the default.
_NOT_GREY = frozenset({*range(30, 38), 39, *range(91, 98)})
# The 256-colour greys: bright black, the colour cube's four and the grey ramp.
_GREY_PALETTE = frozenset({8, 59, 102, 145, 188, *range(232, 256)})
# SGR 38/48/58 take a colour as arguments: ``5;n`` or ``2;r;g;b``.
_EXTENDED_COLOURS = frozenset({38, 48, 58})


# A colour as SGR 38/48 name it, ``(5, n)`` or ``(2, r, g, b)``; empty for the
# terminal's default.
type Colour = tuple[int, ...]


class Cell(NamedTuple):
    """One terminal column of a captured row. A wide character's second column
    holds no text."""

    char: str
    bold: bool
    dim: bool
    foreground: Colour
    background: Colour


def _sgr_codes(parameters: str) -> Iterator[tuple[int, Colour]]:
    """The codes of one SGR sequence, each that sets an extended colour with that
    colour."""
    codes = [int(code or 0) for code in parameters.split(";")]
    index = 0
    while index < len(codes):
        code = codes[index]
        size = 1
        if code in _EXTENDED_COLOURS:
            size = 3 if codes[index + 1 : index + 2] == [5] else 5
        yield code, tuple(codes[index + 1 : index + size])
        index += size


def pane_cells(rows: Iterable[str]) -> list[list[Cell]]:
    """Each of ``rows``, as ``capture-pane -e`` prints them, as its columns with
    the attributes drawn on them. An attribute holds into the next row until a
    sequence ends it."""
    bold = dim = False
    foreground: Colour = ()
    background: Colour = ()
    grid: list[list[Cell]] = []
    for row in rows:
        cells: list[Cell] = []
        for token in _TOKEN_RE.finditer(row):
            if (char := token["char"]) is not None:
                if unicodedata.category(char) in _ZERO_WIDTH:
                    continue
                cell = Cell(char, bold, dim, foreground, background)
                cells.append(cell)
                if unicodedata.east_asian_width(char) in "WF":
                    cells.append(cell._replace(char=""))
            elif (sgr := token["sgr"]) is not None:
                for code, colour in _sgr_codes(sgr):
                    if code == 0:
                        bold = dim = False
                        foreground = background = ()
                    elif code == _BOLD:
                        bold = True
                    elif code == _DIM:
                        dim = True
                    elif code == _NORMAL_INTENSITY:
                        bold = dim = False
                    elif code == _FOREGROUND:
                        foreground = colour
                    elif code == _BACKGROUND:
                        background = colour
                    elif code in _FOREGROUNDS:
                        foreground = (5, _FOREGROUNDS[code])
                    elif code in _BACKGROUNDS:
                        background = (5, _BACKGROUNDS[code])
                    elif code == _DEFAULT_FOREGROUND:
                        foreground = ()
                    elif code == _DEFAULT_BACKGROUND:
                        background = ()
        grid.append(cells)
    return grid


def cell_text(cells: Iterable[Cell]) -> str:
    return "".join(cell.char for cell in cells)


def strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def blank_ghost(text: str) -> str:
    """``text`` without its escape sequences, its ghost characters as spaces.

    TUIs draw ghost text (placeholders, argument hints, suggestions) dim or in a
    neutral grey, with a drawn cursor as one inverse character over its first
    letter, which is blanked with it. Each other character keeps its index in
    ``strip_ansi(text)``.
    """
    chars: list[str] = []
    dim = grey = inverse = False
    # Whether the last character is inverse, as a drawn cursor is.
    cursor = False
    for token in _TOKEN_RE.finditer(text):
        if (char := token["char"]) is not None:
            # A line break (any that ``splitlines`` honours) carries no
            # attribute, so none is ever blanked.
            printed = char.splitlines() == [char]
            ghost = printed and (dim or grey)
            if ghost and cursor:
                chars[-1] = " "
            chars.append(" " if ghost else char)
            cursor = printed and inverse
        elif (sgr := token["sgr"]) is not None:
            for code, colour in _sgr_codes(sgr):
                if code == 0:
                    dim = grey = inverse = False
                elif code == _DIM:
                    dim = True
                elif code == _NORMAL_INTENSITY:
                    dim = False
                elif code == _INVERSE:
                    inverse = True
                elif code == _INVERSE_OFF:
                    inverse = False
                elif code == _FOREGROUND:
                    grey = _is_grey(colour)
                elif code == _BRIGHT_BLACK:
                    grey = True
                elif code in _NOT_GREY:
                    grey = False
    return "".join(chars)


def _is_grey(colour: Colour) -> bool:
    """Whether an extended colour's arguments name a neutral grey, black and white
    aside."""
    match colour:
        case (5, number):
            return number in _GREY_PALETTE
        case (2, red, green, blue):
            return red == green == blue and 0 < red < 255
        case _:
            return False


def strip_whitespace(text: str) -> str:
    return _WHITESPACE_RE.sub("", text)


def as_typed(text: str) -> str:
    """``text`` in the characters typed into a pane: CR/CRLF become LF, tabs
    become spaces (a typed tab triggers completion) and other control characters
    are dropped.
    """
    return as_pasted(text).replace("\t", _TAB_AS_SPACES)


def as_pasted(text: str) -> str:
    """``text`` in the characters pasted into a pane: as typed, with its tabs."""
    unified = text.replace("\r\n", "\n").replace("\r", "\n")
    return _CONTROL_RE.sub("", unified)


def compact_as_typed(text: str) -> str:
    """``text`` as typed, without whitespace, to match against what a pane shows."""
    return strip_whitespace(as_typed(text))
