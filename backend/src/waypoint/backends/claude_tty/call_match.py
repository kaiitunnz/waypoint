"""Which pending tool call a permission dialog is asking about.

The dialog is only evidence: a call is named when everything the dialog draws of
it agrees, and only one call can be meant. Anything unread or unrecognized
matches nothing, since a wrong name gets another call approved. An input the
dialog does not draw is not compared.

Whitespace in commands and file lines is compared run by run: any run counts as
one space, so its length is not compared, and a run at a line's end is not
either. Wrapped rows are joined without a space only where the upper row is
filled to the dialog's edge.
"""

import json
import posixpath
import re
from collections.abc import Container, Sequence
from itertools import dropwhile, takewhile
from typing import Any, NamedTuple
from urllib.parse import quote, urlsplit

from waypoint.backends.claude_tty.pane_dialog import (
    SKILL_HEADING_RE,
    TOOL_USE_HEADING,
    UNSANDBOXED_BASH_HEADING,
    ApprovalDialog,
    columns,
    joined,
    measurable,
    notebook_path_rows,
    unboxed,
    unwrapped,
    wraps,
)
from waypoint.backends.claude_tty.pending_calls import PendingCall

_FILE_HEADINGS: dict[str, frozenset[str]] = {
    "Create file": frozenset({"Write"}),
    "Write file": frozenset({"Write"}),
    "Overwrite file": frozenset({"Write"}),
    "Edit file": frozenset({"Edit", "MultiEdit"}),
    "Update file": frozenset({"Edit", "MultiEdit"}),
    "Edit notebook": frozenset({"NotebookEdit"}),
    "Read file": frozenset({"Read"}),
}
# A dialog's headings for a file that is not there yet.
NEW_FILE_HEADINGS = frozenset({"Create file", "Write file"})
# The headings whose body is a diff of the file.
_DIFF_HEADINGS = frozenset({"Overwrite file", "Edit file", "Update file"})
# The dialog's pointer to the command that changes a permission rule.
_RULES_HINT = "/permissions to update rules"
# What opens the row over an MCP tool's own description.
_DESCRIPTION_OPENER = "About the "
# What Claude draws in place of a character it does not print, or of a break
# inside a line.
_STAND_IN_RE = re.compile(r"<U\+[0-9A-Fa-f]{4,6}>|\[line break\]")
# How a notebook dialog words each ``edit_mode``.
_NOTEBOOK_CHANGES = {
    "replace": "Replace cell contents",
    "insert": "Insert new cell",
    "delete": "Delete cell",
}
_NUMBERED_RE = re.compile(r"^ *(\d+)(?: (.*))?$")
_DIFF_LINE_RE = re.compile(r"^ *(\d+) ([-+ ])(.*)$")
_HUNK_BREAKS = frozenset({"...", "…", "⋮"})
# The diff row noting that a file does not end in a newline.
_NO_NEWLINE = "\\ No newline"
# Unchanged lines a diff shows around a change, unless the file ends sooner.
_DIFF_CONTEXT = 3
# Columns a full row stops short of the dialog's width. A file edit's diff runs to
# the edge.
_EDIT_MARGIN = 0
# A written file, new or overwritten, and a replaced notebook cell.
_WRITE_MARGIN = 1
_INSERTED_CELL_MARGIN = 3
_ARGUMENT_RE = re.compile(r"^\s*([\w-]+):(?:\s(.*))?$")
# What a Bash dialog draws for a call without a description.
_NO_DESCRIPTION = "Run shell command"
# Ports a printed URL leaves out.
_DEFAULT_PORTS = {"http": 80, "https": 443}


def _kept_in_url(encoded: str) -> str:
    """Printable ASCII a URL part prints as written: all but ``encoded``."""
    return "".join(char for char in map(chr, range(0x21, 0x7F)) if char not in encoded)


# What a printed URL's path leaves unencoded.
_PATH_SAFE = _kept_in_url('"#<>?`{}')
# What its query leaves unencoded.
_QUERY_SAFE = _kept_in_url("\"#<>'")
# What its fragment leaves unencoded.
_FRAGMENT_SAFE = _kept_in_url('"<>`')


def match_call(
    dialog: ApprovalDialog, calls: Sequence[PendingCall], excluded: Container[str] = ()
) -> PendingCall | None:
    """The call ``dialog`` asks about, or None when that is not certain.

    ``calls`` are oldest first; ``excluded`` are ids that cannot be asking.
    Identical calls of one transcript prompt in order, so the oldest of them is
    meant. Differing calls, or calls from several transcripts, are ambiguous.
    """
    if not (hits := calls_shown(dialog, calls, excluded)):
        return None
    first = hits[0]
    if not all(call.same_call(first) for call in hits):
        return None
    return first


def calls_shown(
    dialog: ApprovalDialog, calls: Sequence[PendingCall], excluded: Container[str] = ()
) -> list[PendingCall]:
    """The calls consistent with everything ``dialog`` draws, except ``excluded``."""
    if not dialog.matchable:
        return []
    return [
        call
        for call in calls
        if not call.known_as(excluded)
        and not _holds_stand_in(call)
        and _consistent(dialog, call)
    ]


def _holds_stand_in(call: PendingCall) -> bool:
    """Whether ``call`` holds as text what Claude draws in place of a character or
    a break it does not print. A dialog drawing that can be another call's, one
    holding the character itself, so no dialog is taken to show ``call``."""
    return bool(_STAND_IN_RE.search(json.dumps(call.input, ensure_ascii=False)))


def match_plan_call(
    calls: Sequence[PendingCall], shown_path: str, excluded: Container[str] = ()
) -> PendingCall | None:
    """The pending ExitPlanMode call for the plan file the dialog names, or None
    when that is not certain: the path could name different files, or its calls
    ask for different things."""
    return _newest_alike(
        [
            call
            for call in _plan_calls(calls, excluded)
            if _path_matches([shown_path], str(call.input.get("planFilePath")), call)
        ]
    )


def match_exit_plan_call(
    calls: Sequence[PendingCall], excluded: Container[str] = ()
) -> PendingCall | None:
    """The pending ExitPlanMode call that names no plan file, which is what the
    "Exit plan mode?" dialog asks about, or None when that is not certain."""
    return _newest_alike(
        [
            call
            for call in _plan_calls(calls, excluded)
            if not call.input.get("planFilePath")
        ]
    )


def _plan_calls(
    calls: Sequence[PendingCall], excluded: Container[str]
) -> list[PendingCall]:
    return [
        call
        for call in calls
        if call.name == "ExitPlanMode" and not call.known_as(excluded)
    ]


def _newest_alike(calls: Sequence[PendingCall]) -> PendingCall | None:
    """The newest of plan calls asking the same, or None for none or for calls
    that differ: plan dialogs come one at a time. The plan's text is read from
    its file, so it is not compared; the rest is, as the dialog does not draw
    it."""
    if not calls:
        return None
    first = {**calls[0].input, "plan": None}
    if any({**call.input, "plan": None} != first for call in calls):
        return None
    return max(calls, key=lambda call: call.made_at or 0.0)


def _consistent(dialog: ApprovalDialog, call: PendingCall) -> bool:
    heading = dialog.heading or ""
    if heading in ("Bash command", UNSANDBOXED_BASH_HEADING):
        return call.name == "Bash" and _bash_matches(dialog, call)
    if names := _FILE_HEADINGS.get(heading):
        return call.name in names and _file_matches(dialog, heading, call)
    if heading == "Fetch":
        return call.name == "WebFetch" and _fetch_matches(dialog, call)
    if heading == TOOL_USE_HEADING:
        return _tool_use_matches(dialog, call)
    if skill := SKILL_HEADING_RE.match(heading):
        return call.name == "Skill" and call.input.get("skill") == skill.group(1)
    return False


# ── what the dialog says besides the call ──


def dialog_notes(dialog: ApprovalDialog, call: PendingCall | None) -> list[str]:
    """What ``dialog`` says besides the call it asks about, such as why Claude
    asks: the lines no call is compared with, in Claude's words, joined where
    they wrap. ``call`` is None where the dialog names none.

    Claude's own sentence about the tool is left out where it says what ``call``
    does. The auto-mode tip and hints about keys and commands are not notes.
    """
    heading = dialog.heading or ""
    header = dialog.described_header
    above: list[str] = []
    below: list[str] = []
    extra = dialog.extra
    if heading == "Read file":
        above = header
    elif heading == "Edit notebook":
        above = header[len(notebook_path_rows(header)) + 1 :]
    elif heading == "Fetch" or SKILL_HEADING_RE.match(heading):
        above = header
    elif heading == TOOL_USE_HEADING and not joined(header).endswith("(MCP)"):
        above = header
    elif heading == TOOL_USE_HEADING and call is not None:
        extra = _without_description(extra, call)
    elif heading in _FILE_HEADINGS:
        # A file dialog's path has no blank row: what follows one says more.
        above = list(dropwhile(str.strip, dialog.header))
        if heading in _DIFF_HEADINGS:
            below = _diff_entries(dialog.body or []).others
    stock = None if call is None else _stock_sentence(call)
    return [
        note
        for note in (
            *unwrapped(above, dialog.width),
            *unwrapped(below, dialog.width),
            *unwrapped(extra, dialog.width),
        )
        if note != _RULES_HINT and _words(note) != stock
    ]


def _without_description(extra: list[str], call: PendingCall) -> list[str]:
    """``extra`` without the rows in which an MCP dialog repeats what the server
    says of ``call``'s tool, the same for every call of it: from
    "About the <server> — <tool>:" to the next blank row."""
    for start, line in enumerate(extra):
        if not line.strip().startswith(_DESCRIPTION_OPENER):
            continue
        block = list(takewhile(str.strip, extra[start:]))
        # The description under the title is barred.
        title = joined(list(takewhile(lambda row: unboxed(row) == row, block)))
        if title.endswith(":") and _titles_tool(
            title.removeprefix(_DESCRIPTION_OPENER).removesuffix(":"), call.name
        ):
            return extra[:start] + extra[start + len(block) :]
    return extra


def _stock_sentence(call: PendingCall) -> str | None:
    """What a dialog says of ``call``'s tool whatever the reason it asks."""
    match call.name:
        case "WebFetch":
            host = urlsplit(str(call.input.get("url"))).hostname
            return f"Claude wants to fetch content from {host}"
        case "WebSearch":
            return _words(
                f"Claude wants to search the web for: {call.input.get('query')}"
            )
        case "Agent" | "Task":
            return "Launch a new agent"
        case "Skill":
            return "Claude may use instructions, code, or files from this Skill."
        case _:
            return None


# ── wrapped text ──


def _words(text: str) -> str:
    return " ".join(text.split())


def _spells(text: str, lines: Sequence[str]) -> bool:
    """Whether ``lines`` are ``text`` wrapped: at a space, or inside a word too
    long for the line. Runs of whitespace count as one space."""
    target = _words(text)
    position = 0
    for line in lines:
        if not (segment := _words(line)):
            continue
        if target.startswith(" ", position):
            position += 1
        if not target.startswith(segment, position):
            return False
        position += len(segment)
    return position == len(target)


def _collapse(text: str) -> str:
    """``text`` with each run of whitespace within a line as one space."""
    return re.sub(r"[^\S\n]+", " ", text)


def _as_drawn(text: str) -> str:
    """``text`` as the lines of a file are read back off a dialog: runs of
    whitespace collapsed, and none at the end of a line."""
    *lines, last = text.split("\n")
    return "\n".join([*(_collapse(line).rstrip() for line in lines), _collapse(last)])


def _unwrap(rows: list[tuple[str, str]], width: int, margin: int) -> str | None:
    """The file line drawn over ``rows``, each ``(row, its part of the line)``;
    None where how full a row is can't be told.

    A row filled to ``margin`` columns short of ``width`` goes straight on into
    the next, as does one a column shorter when a double-width character, which
    did not fit, comes next. A shorter row was cut at a space, which the capture
    trims.
    """
    if len(rows) > 1 and not all(measurable(row) for row, _ in rows):
        return None
    drawn, above = "", None
    for row, part in rows:
        if above is not None:
            wide_next = columns(part[:1]) == 2
            if columns(above.rstrip()) < width - margin - wide_next:
                drawn += " "
        drawn += part
        above = row
    return _collapse(drawn).rstrip()


# ── Bash ──


def _draws(command: str, lines: Sequence[str], width: int) -> bool:
    """Whether ``lines`` are ``command`` as a dialog ``width`` columns wide draws
    it: each new line is a newline of the command unless the one above was full,
    and a word is split only over a line filled to its end."""
    if shown := [i for i, line in enumerate(lines) if unboxed(line).strip()]:
        lines = lines[shown[0] : shown[-1] + 1]
    position = 0
    for source in command.strip().split("\n"):
        target = _words(source)
        if position == len(lines):
            return False
        drawn = _words(unboxed(lines[position]))
        position += 1
        if not target.startswith(drawn) or (target and not drawn):
            return False
        spelled = len(drawn)
        while spelled < len(target):
            if position == len(lines) or not wraps(
                lines[position - 1], lines[position], width
            ):
                return False
            above = lines[position - 1].rstrip()
            segment = _words(unboxed(lines[position]))
            position += 1
            if target.startswith(" ", spelled):
                spelled += 1
            # One column is the margin, and one a wide character may not fit.
            elif columns(above) < width - 2:
                return False
            if not target.startswith(segment, spelled):
                return False
            spelled += len(segment)
    return position == len(lines)


def _bash_matches(dialog: ApprovalDialog, call: PendingCall) -> bool:
    command = call.input.get("command")
    description = call.input.get("description")
    if not isinstance(command, str) or not command.strip():
        return False
    unsandboxed = bool(call.input.get("dangerouslyDisableSandbox"))
    if unsandboxed != (dialog.heading == UNSANDBOXED_BASH_HEADING):
        return False
    header = dialog.described_header
    if dialog.body is not None:
        return _draws(command, dialog.body, dialog.width) and _draws(
            str(description or _NO_DESCRIPTION), header, dialog.width
        )
    # Without dashed rules: the command's lines, then its description.
    for end in range(1, len(header) + 1):
        if _draws(command, header[:end], dialog.width):
            rest = header[end:]
            return _spells(str(description), rest) if description else not rest
    return False


# ── files ──


def _file_matches(dialog: ApprovalDialog, heading: str, call: PendingCall) -> bool:
    key = "notebook_path" if call.name == "NotebookEdit" else "file_path"
    path = call.input.get(key)
    if not isinstance(path, str) or not path:
        return False
    rows = dialog.path_rows
    if call.name == "Read":
        _, _, drawn_range = (dialog.target or "").partition(" ·")
        asked_range = _read_range(call.input)
        # A wrapped path can lose the spaces of the range after it.
        if "".join(drawn_range.split()) != "".join(asked_range.split()):
            return False
        if asked_range:
            rows = _before_range(rows)
    if not _path_matches(rows, path, call):
        return False
    body = dialog.body or []
    match call.name:
        case "Write":
            content = call.input.get("content")
            if not isinstance(content, str):
                return False
            if heading in NEW_FILE_HEADINGS:
                return _new_file_matches(body, content, dialog.width, _WRITE_MARGIN)
            return _overwrite_matches(body, content, dialog.width)
        case "Edit":
            return _edits_match(body, [call.input], dialog.width)
        case "MultiEdit":
            edits = call.input.get("edits")
            return isinstance(edits, list) and _edits_match(body, edits, dialog.width)
        case "NotebookEdit":
            return _notebook_matches(dialog, call)
        case _:
            return True


def _before_range(rows: list[str]) -> list[str]:
    """A Read's rows up to the range, which follows the last "·"."""
    for index in range(len(rows) - 1, -1, -1):
        if "·" in rows[index]:
            return [*rows[:index], rows[index].rpartition("·")[0]]
    return rows


def _read_range(tool_input: dict[str, Any]) -> str:
    """The part of the file a Read dialog says is asked for; empty for all of it."""
    offset, limit = tool_input.get("offset"), tool_input.get("limit")
    if pages := tool_input.get("pages"):
        return f"pages {pages}"
    if isinstance(limit, int):
        start = offset if isinstance(offset, int) else 1
        return f"lines {start}-{start + limit - 1}"
    return f"from line {offset}" if offset is not None else ""


def _notebook_matches(dialog: ApprovalDialog, call: PendingCall) -> bool:
    mode = str(call.input.get("edit_mode") or "replace")
    if mode not in _NOTEBOOK_CHANGES:
        return False
    change = f"{_NOTEBOOK_CHANGES[mode]} for cell {call.input.get('cell_id')}"
    typed = f"{change} ({call.input.get('cell_type')})"
    if not any(line.strip() in (change, typed) for line in dialog.header):
        return False
    if mode == "delete":
        return True
    source = call.input.get("new_source")
    if not isinstance(source, str):
        return False
    body = dialog.body or []
    if mode == "insert":
        return _new_file_matches(body, source, dialog.width, _INSERTED_CELL_MARGIN)
    # A replacement is drawn as a diff of the cell. Without an added line it may
    # be plain numbered code, whose lines can start with "-" themselves.
    added = any(marker == "+" for _, marker, _ in _diff_entries(body).entries)
    return added and _overwrite_matches(body, source, dialog.width)


def _path_matches(rows: Sequence[str], path: str, call: PendingCall) -> bool:
    """Whether a dialog's ``rows`` draw ``path``: whole or relative, under ``~``,
    cut short with "…", or wrapped over several."""
    if not (rows := [row.strip() for row in rows if row.strip()]):
        return False
    forms = [path]
    if call.cwd:
        forms.append(posixpath.relpath(path, call.cwd))
    shown = joined(rows)
    if shown.startswith(("~/", "~…")):
        if call.home is None:
            return False
        home = call.home.rstrip("/")
        shown, rows = home + shown[1:], [home + rows[0][1:], *rows[1:]]
    if "…" in shown and len(rows) == 1:
        # A path that does not fit is cut short at its start or in its middle, to
        # one row: over several, the "…" is the path's own.
        head, _, tail = shown.rpartition("…")
        return bool(tail) and any(
            form.startswith(head) and form.endswith(tail) for form in forms
        )
    return any(_wraps_to(form, rows) for form in forms)


def _wraps_to(path: str, rows: Sequence[str]) -> bool:
    """Whether ``rows`` are ``path`` broken over rows, at a space or inside a word.
    Unlike ``_spells``, every other space has to be drawn as it is."""
    position = 0
    for index, row in enumerate(rows):
        while index and path.startswith(" ", position):
            position += 1
        if not path.startswith(row, position):
            return False
        position += len(row)
    return position == len(path)


def _new_file_matches(body: list[str], content: str, width: int, margin: int) -> bool:
    """Every line of the new file is shown under its number, and no other."""
    shown: dict[int, list[tuple[str, str]]] = {}
    current: list[tuple[str, str]] | None = None
    # Where the code starts; a wrapped row is blank before it, whatever it
    # starts with.
    gutter = 0
    for line in body:
        if current is not None and not line[:gutter].strip():
            current.append((line, line[gutter:]))
        elif numbered := _NUMBERED_RE.match(line.rstrip()):
            gutter = numbered.end(1) + 1
            # Claude draws a line holding a break of its own, such as a carriage
            # return, as a further row under its number.
            if (number := int(numbered.group(1))) in shown:
                return False
            current = shown[number] = [(line, numbered.group(2) or "")]
        elif line.strip():
            return not content.strip()
    lines = content.splitlines() if content.strip() else []
    return sorted(shown) == list(range(1, len(lines) + 1)) and all(
        _unwrap(shown[number], width, margin) == _collapse(text).rstrip()
        for number, text in enumerate(lines, 1)
    )


type _DiffEntry = tuple[int, str, list[tuple[str, str]]]


class _Diff(NamedTuple):
    # ``(line number, marker, rows)`` for each line, as ``_unwrap`` takes rows.
    entries: list[_DiffEntry]
    # The lines that are the dialog's own, such as a note that the diff is partial.
    others: list[str]


def _diff_entries(body: list[str]) -> _Diff:
    """The lines of a diff dialog's ``body``.

    A long line goes on below with its marker repeated in the same column.
    """
    entries: list[_DiffEntry] = []
    others: list[str] = []
    # Where the markers stand, the same on every line of one hunk.
    column = 0
    for line in body:
        # A hunk's break and its no-newline note start no further right than its
        # markers; a file line's wrapped row starts past them, whatever it reads.
        outdented = not column or len(line) - len(line.lstrip(" ")) <= column
        if outdented and line.strip() in _HUNK_BREAKS:
            # Each hunk pads its line numbers to its own width.
            column = 0
            continue
        if outdented and line.strip().startswith(_NO_NEWLINE):
            continue
        text = line.rstrip()
        match = _DIFF_LINE_RE.match(text)
        if match and column in (0, match.start(2)):
            column = match.start(2)
            rows = [(line, match.group(3))]
            entries.append((int(match.group(1)), match.group(2), rows))
        elif (numbered := _NUMBERED_RE.match(text)) and column in (
            0,
            numbered.end(1) + 1,
        ):
            # An empty context line has nothing after its number.
            rows = [(line, numbered.group(2) or "")]
            entries.append((int(numbered.group(1)), " ", rows))
        elif (
            entries
            and line[:column].isspace()
            and line[column : column + 1] == entries[-1][1]
        ):
            entries[-1][2].append((line, line[column + 1 :]))
        else:
            others.append(line)
    return _Diff(entries, others)


def _misread(diff: _Diff) -> bool:
    """Whether a diff can't be compared line by line: it draws two rows under one
    line number of one side, as Claude does for a line holding a break of its
    own, or a numbered row was not read as one of its lines."""
    new = [number for number, marker, _ in diff.entries if marker != "-"]
    old = [number for number, marker, _ in diff.entries if marker == "-"]
    return (
        len(set(new)) < len(new)
        or len(set(old)) < len(old)
        or any(_NUMBERED_RE.match(line.rstrip()) for line in diff.others)
    )


def _overwrite_matches(body: list[str], content: str, width: int) -> bool:
    """Whether the diff's new side is ``content``: its lines under their numbers,
    and nothing left out where a diff would have shown it."""
    lines = content.splitlines()
    diff = _diff_entries(body)
    if _misread(diff):
        return False
    entries = diff.entries
    new = [entry for entry in entries if entry[1] != "-"]
    if not new:
        return not content.strip()
    if not all(
        0 < number <= len(lines)
        and _unwrap(rows, width, _WRITE_MARGIN) == _collapse(lines[number - 1]).rstrip()
        for number, _, rows in new
    ):
        return False
    markers = [marker for _, marker, _ in entries]
    context = [" "] * _DIFF_CONTEXT
    return (new[0][0] == 1 or markers[:_DIFF_CONTEXT] == context) and (
        new[-1][0] == len(lines) or markers[-_DIFF_CONTEXT:] == context
    )


def _side(entries: list[_DiffEntry], without: str, width: int) -> str | None:
    """One side of a diff: all its lines but those marked ``without``, each ended
    by a newline; None where a line can't be read."""
    drawn = [
        _unwrap(rows, width, _EDIT_MARGIN)
        for _, marker, rows in entries
        if marker != without
    ]
    lines = [line for line in drawn if line is not None]
    return "".join(f"{line}\n" for line in lines) if len(lines) == len(drawn) else None


def _edits_match(body: list[str], edits: list[Any], width: int) -> bool:
    """Whether making ``edits`` to what the diff removes from gives what it adds,
    line for line, so the diff shows these edits and no other change."""
    diff = _diff_entries(body)
    if all(marker == " " for _, marker, _ in diff.entries) or _misread(diff):
        return False
    text = _side(diff.entries, "+", width)
    after = _side(diff.entries, "-", width)
    if text is None or after is None:
        return False
    for edit in edits:
        if not isinstance(edit, dict):
            return False
        old, new = edit.get("old_string"), edit.get("new_string")
        if not isinstance(old, str) or not isinstance(new, str) or old == new:
            return False
        if not old.strip():
            return False
        target = _as_drawn(old)
        found = text.count(target)
        # Without ``replace_all`` Claude requires the text to occur once.
        if not found or (found > 1 and not edit.get("replace_all")):
            return False
        text = text.replace(target, _as_drawn(new))
    # What a replacement leaves can hold a run of two spaces, or one at an end.
    return _as_drawn(text) == after


# ── other tools ──


def _arguments(body: list[str]) -> dict[str, list[str]] | None:
    """The ``key: value`` lines of a dialog body, or None when one repeats."""
    arguments: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in body:
        # Keys sit at the margin; their wrapped values are indented further.
        indent = len(line) - len(line.lstrip(" "))
        text = unboxed(line)
        match = _ARGUMENT_RE.match(text) if indent <= 1 else None
        if match is not None:
            if match.group(1) in arguments:
                return None
            current = arguments[match.group(1)] = [match.group(2) or ""]
        elif current is not None:
            current.append(text)
        elif text.strip():
            return None
    return arguments


def _arguments_match(dialog: ApprovalDialog, expected: dict[str, Any]) -> bool:
    shown = _arguments(dialog.body or [])
    if shown is None or set(shown) != set(expected):
        return False
    for key, value in expected.items():
        forms = [json.dumps(value, ensure_ascii=False)]
        if isinstance(value, str):
            forms.append(value)
        if not any(_spells(form, shown[key]) for form in forms):
            return False
    return True


def _printed_url(url: str) -> str:
    """``url`` as the fetch dialog prints it, serialized the way browsers do.

    Rarer rewrites, such as resolving ``..``, are not reproduced, so a call
    needing one matches nothing. Raises ``ValueError`` on an unusable URL.
    """
    parts = urlsplit(url)
    userinfo, at, _ = parts.netloc.rpartition("@")
    host = (parts.hostname or "").encode("idna").decode()
    if ":" in host:
        host = f"[{host}]"
    if parts.port is not None and parts.port != _DEFAULT_PORTS.get(parts.scheme):
        host = f"{host}:{parts.port}"
    printed = (
        f"{parts.scheme}://{userinfo}{at}{host}"
        f"{quote(parts.path or '/', safe=_PATH_SAFE)}"
    )
    if parts.query:
        printed += "?" + quote(parts.query, safe=_QUERY_SAFE)
    if parts.fragment:
        printed += "#" + quote(parts.fragment, safe=_FRAGMENT_SAFE)
    return printed


def _fetch_matches(dialog: ApprovalDialog, call: PendingCall) -> bool:
    url = call.input.get("url")
    if not isinstance(url, str):
        return False
    try:
        printed = _printed_url(url)
    except ValueError:
        return False
    return _arguments_match(dialog, {**call.input, "url": printed})


def _alphanumeric(text: str) -> str:
    return "".join(char for char in text.lower() if char.isalnum())


def _titles_tool(title: str, name: str) -> bool:
    """Whether ``title``, as ``<server> — <tool>``, names the MCP tool ``name``."""
    server, separator, tool = name.removeprefix("mcp__").partition("__")
    shown_server, dash, shown_tool = title.partition("—")
    return (
        name.startswith("mcp__")
        and bool(separator and dash)
        and _alphanumeric(shown_server) == _alphanumeric(server)
        and _alphanumeric(shown_tool)
        in (_alphanumeric(tool), _alphanumeric(tool) + "tool")
    )


def _mcp_matches(dialog: ApprovalDialog, call: PendingCall) -> bool:
    title = "".join(dialog.header)
    return (
        title.endswith("(MCP)")
        and _titles_tool(title.removesuffix("(MCP)"), call.name)
        and _arguments_match(dialog, call.input)
    )


def _tool_use_matches(dialog: ApprovalDialog, call: PendingCall) -> bool:
    body = [unboxed(line) for line in dialog.body or []]
    match call.name:
        case "WebSearch":
            query = call.input.get("query")
            return _spells(f'Web Search("{query}")', body)
        case "Agent" | "Task":
            return _spells(f"Agent({call.input.get('description')})", body)
        case name if name.startswith("mcp__"):
            return _mcp_matches(dialog, call)
        case _:
            return False
