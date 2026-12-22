"""Shared helpers for the text typed into and captured from tmux panes.

A pane captured with ``tmux capture-pane -e`` carries CSI / OSC / two-byte
escape sequences interleaved with the text, and wraps or pads composer lines —
both of which shred the substring and regex anchors the per-backend pane probes
rely on. Strip them before any matching.
"""

import re
from itertools import pairwise
from typing import NamedTuple

_TAB_AS_SPACES = "    "
# Control characters would be read as keys (ESC starts a sequence); LF stays.
_UNTYPEABLE_RE = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]")
_ANSI_RE = re.compile(
    r"\x1b(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))"
)
_WHITESPACE_RE = re.compile(r"\s+")
_TOKEN_RE = re.compile(
    r"\x1b\[(?P<sgr>[0-9;]*)m|(?P<escape>" + _ANSI_RE.pattern + r")|(?P<char>[\s\S])"
)
_DIM = 2
_INVERSE = 7
_NORMAL_INTENSITY = 22
_INVERSE_OFF = 27
_FOREGROUND = 38
_DEFAULT_FOREGROUND = 39
# The 16-colour foreground that reads as grey.
_BRIGHT_BLACK = 90
# The 16-colour foregrounds that do not.
_HUES = frozenset({*range(30, 38), *range(91, 98)})
# The 256-colour greys: bright black, the colour cube's four and the grey ramp.
_GREY_PALETTE = frozenset({8, 59, 102, 145, 188, *range(232, 256)})
# SGR 38/48/58 take a colour as arguments: ``5;n`` or ``2;r;g;b``.
_EXTENDED_COLOURS = frozenset({38, 48, 58})


class _Cell(NamedTuple):
    # The printed character or line break.
    char: str
    # Drawn dim or grey.
    ghost: bool
    # Drawn in inverse video, as a TUI draws its own cursor.
    inverse: bool


def strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def blank_ghost(text: str) -> str:
    """``text`` without its escape sequences, its ghost characters as spaces.

    TUIs draw ghost text (placeholders, argument hints, suggestions) dim or in a
    neutral grey, as their theme decides, with a drawn cursor as one inverse
    character over its first letter, so an inverse character before ghost text is
    ghost too. Every other character keeps its index in ``strip_ansi(text)``.
    """
    cells: list[_Cell] = []
    dim = grey = inverse = False
    for token in _TOKEN_RE.finditer(text):
        if (char := token["char"]) is not None:
            # A line break (any that ``splitlines`` honours) carries no
            # attribute, so none is ever blanked.
            printed = char.splitlines() == [char]
            cells.append(_Cell(char, printed and (dim or grey), printed and inverse))
        elif (sgr := token["sgr"]) is not None:
            codes = [int(code or 0) for code in sgr.split(";")]
            index = 0
            while index < len(codes):
                code = codes[index]
                if code in _EXTENDED_COLOURS:
                    size = 3 if codes[index + 1 : index + 2] == [5] else 5
                    if code == _FOREGROUND:
                        grey = _is_grey(codes[index + 1 : index + size])
                    index += size
                    continue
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
                elif code == _BRIGHT_BLACK:
                    grey = True
                elif code == _DEFAULT_FOREGROUND or code in _HUES:
                    grey = False
                index += 1
    cells.append(_Cell("", ghost=False, inverse=False))
    return "".join(
        " " if cell.ghost or (cell.inverse and after.ghost) else cell.char
        for cell, after in pairwise(cells)
    )


def _is_grey(colour: list[int]) -> bool:
    """Whether an extended colour's arguments name a neutral grey, black and white
    aside."""
    match colour:
        case [5, number]:
            return number in _GREY_PALETTE
        case [2, red, green, blue]:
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
    unified = text.replace("\r\n", "\n").replace("\r", "\n")
    return _UNTYPEABLE_RE.sub("", unified.replace("\t", _TAB_AS_SPACES))


def compact_as_typed(text: str) -> str:
    """``text`` as typed, without whitespace, to match against what a pane shows."""
    return strip_whitespace(as_typed(text))
