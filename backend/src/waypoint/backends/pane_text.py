"""Shared helpers for the text typed into and captured from tmux panes.

A pane captured with ``tmux capture-pane -e`` carries CSI / OSC / two-byte
escape sequences interleaved with the text, and wraps or pads composer lines —
both of which shred the substring and regex anchors the per-backend pane probes
rely on. Strip them before any matching.
"""

import re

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
_DIM = 2
_INVERSE = 7
_NORMAL_INTENSITY = 22
_INVERSE_OFF = 27
_FOREGROUND = 38
# The 16-colour foreground that reads as grey.
_BRIGHT_BLACK = 90
# The other foregrounds one code sets: the rest of the 16 colours and the default.
_NOT_GREY = frozenset({*range(30, 38), 39, *range(91, 98)})
# The 256-colour greys: bright black, the colour cube's four and the grey ramp.
_GREY_PALETTE = frozenset({8, 59, 102, 145, 188, *range(232, 256)})
# SGR 38/48/58 take a colour as arguments: ``5;n`` or ``2;r;g;b``.
_EXTENDED_COLOURS = frozenset({38, 48, 58})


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
                elif code in _NOT_GREY:
                    grey = False
                index += 1
    return "".join(chars)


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
    return as_pasted(text).replace("\t", _TAB_AS_SPACES)


def as_pasted(text: str) -> str:
    """``text`` in the characters pasted into a pane: as typed, with its tabs."""
    unified = text.replace("\r\n", "\n").replace("\r", "\n")
    return _CONTROL_RE.sub("", unified)


def compact_as_typed(text: str) -> str:
    """``text`` as typed, without whitespace, to match against what a pane shows."""
    return strip_whitespace(as_typed(text))
