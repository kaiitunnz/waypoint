"""Shared text helpers for parsing captured tmux pane snapshots.

A pane captured with ``tmux capture-pane -e`` carries CSI / OSC / two-byte
escape sequences interleaved with the text, and wraps or pads composer lines —
both of which shred the substring and regex anchors the per-backend pane probes
rely on. Strip them before any matching.
"""

import re

_ANSI_RE = re.compile(
    r"\x1b(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))"
)
_WHITESPACE_RE = re.compile(r"\s+")
# One SGR sequence, one other escape sequence, or one character.
_TOKEN_RE = re.compile(
    r"\x1b\[(?P<sgr>[0-9;]*)m|(?P<escape>" + _ANSI_RE.pattern + r")|(?P<char>[\s\S])"
)
_DIM = 2
_INVERSE = 7
_NORMAL_INTENSITY = 22
_INVERSE_OFF = 27
# SGR 38/48/58 take a colour as arguments: ``5;n`` or ``2;r;g;b``.
_EXTENDED_COLOURS = frozenset({38, 48, 58})


def strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def strip_dim(text: str) -> str:
    """``text`` without its escape sequences and its dim characters.

    TUIs draw ghost text (placeholders, suggestions) dim, and a drawn cursor
    shows as one inverse character, so an inverse character followed by dim text
    is that ghost text's first and goes with it. Line breaks are kept.
    """
    cells: list[tuple[str, bool, bool]] = []
    dim = inverse = False
    for token in _TOKEN_RE.finditer(text):
        if (char := token["char"]) is not None:
            # A line break (any that ``splitlines`` honours) carries neither
            # attribute, so none is ever dropped.
            printed = char.splitlines() == [char]
            cells.append((char, dim and printed, inverse and printed))
        elif (sgr := token["sgr"]) is not None:
            codes = [int(code or 0) for code in sgr.split(";")]
            index = 0
            while index < len(codes):
                code = codes[index]
                if code in _EXTENDED_COLOURS:
                    index += 3 if codes[index + 1 : index + 2] == [5] else 5
                    continue
                if code == 0:
                    dim = inverse = False
                elif code == _DIM:
                    dim = True
                elif code == _NORMAL_INTENSITY:
                    dim = False
                elif code == _INVERSE:
                    inverse = True
                elif code == _INVERSE_OFF:
                    inverse = False
                index += 1
    return "".join(
        char
        for position, (char, is_dim, is_inverse) in enumerate(cells)
        if not is_dim
        and not (is_inverse and position + 1 < len(cells) and cells[position + 1][1])
    )


def strip_whitespace(text: str) -> str:
    return _WHITESPACE_RE.sub("", text)
