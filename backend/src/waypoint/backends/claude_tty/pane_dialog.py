"""Pure detection/parsing of Claude TUI dialogs from a captured pane screen.

The TUI resolves tool permissions, model choice, and effort in on-screen popups
with no stdio control channel, so a `claude_tty` session that wants to surface
approvals (or drive `/model` / `/effort`) must read them off the rendered pane.
These functions are deliberately side-effect free: they take the text of a
`tmux capture-pane` snapshot and return structured descriptions, so the brittle,
layout-coupled parsing is unit-testable against captured fixtures without a live
TUI.

A permission dialog is a ruled block: a solid rule, a heading naming the tool
(with `` · from the <name> agent`` for a subagent's), then the call between dashed
rules, a "Do you want to …?" question, numbered options and, usually, a footer.
The solid rule spans the pane, so it gives the width the text was wrapped to.

Verified against fixtures captured from Claude Code 2.1.177 to 2.1.358 in
``tests/fixtures/claude_tty_pane/``.

Key hints (``esc to cancel``, ``enter to select`` ...) are matched one by one,
ignoring case: a footer lists them in no fixed order and a narrow pane drops some.
"""

import hashlib
import re
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from enum import StrEnum
from itertools import pairwise, takewhile
from textwrap import dedent
from typing import Any, NamedTuple, Self

from waypoint.backends.events import InteractionChoice
from waypoint.backends.pane_text import (
    blank_ghost,
    compact_as_typed,
    strip_ansi,
    strip_whitespace,
)


class PaneScreen(StrEnum):
    APPROVAL = "approval"
    PLAN = "plan"
    QUESTION = "question"
    TRUST = "trust"
    MODEL_SELECTOR = "model_selector"
    EFFORT_POPUP = "effort_popup"
    AUTO_MODE_TEACHING = "auto_mode_teaching"
    MODEL_DIALOG = "model_dialog"
    OTHER = "other"


_HINT_CANCEL = "esc to cancel"
_HINT_AMEND = "tab to amend"
_HINT_SELECT = "enter to select"
_HINT_TOGGLE = "space to toggle"
_HINT_CONFIRM = "enter to confirm"
_HINT_CONTINUE = "enter to continue"
_HINT_ADJUST = "←/→ to adjust"
_HINT_REPORT = "ctrl+x r to report unwanted prompt"
_HINT_EXPLAIN = "ctrl+e to explain"
# With the cursor on the confirm row or in the free-text row the footer has no
# "enter to select", and the popup is left alone so a person driving it is not
# sent Esc. The navigation hint and the "Type something" option vary by arity and
# preview, so neither is a marker.
_QUESTION_SELECT_MARKERS = (_HINT_SELECT, _HINT_CANCEL)
# The multiple-choice tab's footer.
_QUESTION_TOGGLE_MARKERS = (_HINT_TOGGLE, _HINT_CANCEL)
# Other popups bind Space too, so a multiple-choice tab is also read by its
# numbered checkbox rows.
_CHECKBOX_OPTION_RE = re.compile(r"^\s*(?:❯\s*)?\d+\.\s+\[.\]")
# The hint under the plan dialog's options, where they end.
_PLAN_FOOTER = "to approve with this feedback"
# The title of the dialog of a plan mode left without a plan file.
_EXIT_PLAN_RE = re.compile(r"^\s*Exit plan mode\?\s*$")
# The text under that title.
_EXIT_PLAN_BODY = "Claude wants to exit plan mode"
_MODEL_TITLE = "Select model"
# The selector's hint for a pick that writes no setting.
_HINT_SESSION_ONLY = "s to use this session only"
# The line echoing a ``/model`` command above the composer.
_MODEL_ECHO_RE = re.compile(r"^\s*❯\s*/model\s*$")
_MODEL_MARKERS = (_MODEL_TITLE, _HINT_CANCEL)
_EFFORT_MARKERS = ("Effort", _HINT_ADJUST, _HINT_CANCEL)
# The first-run auto-mode consent modal. Its footer follows the highlighted row
# and "esc to cancel" is shared with other dialogs, so the title identifies it.
_AUTO_MODE_TEACHING_MARKERS = ("Teach auto mode about your environment?", _HINT_CANCEL)
# The footer of a question popup whose last row takes typed text.
_HINT_SUBMIT = "enter to submit"
# What the composer's footer offers while a turn runs.
_HINT_INTERRUPT = "esc to interrupt"
# The arrow a dialog taller than the pane draws before a choice it scrolled.
_SCROLL_MARK_RE = re.compile(r"^(\s*)[↑↓] (?=\d+\.\s)")
# Such a dialog's count of the lines it hides.
_HIDDEN_LINES_RE = re.compile(r"^\s*[↑↓] \d+ more lines?\s*$")
# A dialog's footer, wrapped on a narrow pane, takes no more lines than this.
_MODEL_FOOTER_LINES = 4
# The option of either safeguard dialog that ends the turn: "Stay on …" and
# "Edit prompt and retry with …".
MODEL_STOP_OPTION = 2
_TRUST_MARKER = "Is this a project you created or one you trust?"
# Claude Code 2.1.331 lists "No, exit" first, preselected and unnumbered. Its
# ``❯`` row reads as a composer prompt, so the active region starts below the
# question; the trust option and footer under it still identify the prompt.
_TRUST_OPTION = "Yes, I trust this folder"

_OPTION_RE = re.compile(r"^\s*(❯)?\s*(\d+)\.\s+(.*\S)\s*$")
_QUESTION_RE = re.compile(r"^\s*(Do you want to .*\?)\s*$", re.MULTILINE)
_QUESTION_START_RE = re.compile(r"^\s*Do you want to ")
# How a dialog's question starts, on the first row where a narrow pane wraps it.
_ASK_OPENER_RE = re.compile(r"^\s*(?:Do you want to|Would you like to)\b")
# The most rows a wrapped question takes.
_ASK_ROWS = 4
_PLAN_QUESTION_RE = re.compile(r"Would you like to proceed\?")
# The plan file the dialog footer names ("… · ~/.claude/plans/<slug>.md"), in
# whichever config dir the session runs with. A footer too long for the pane cuts
# the path short with "…".
_PLAN_PATH_RE = re.compile(
    r"(?:^|·)\s*((?:~|/)[^·…]*/plans/[^/·]+\.md|[^·]*…[^·]*\.md)"
)
# The live composer is a ``❯`` prompt at the start of the line (after any pad).
# A ``❯`` embedded mid-line is content — a diff-preview row, a quoted glyph, a
# command — not a prompt, and must not be read as one. A dialog's selected
# option also leads with ``❯`` but as ``❯ 1.``; ``_OPTION_PROMPT_RE`` separates
# those so option rows are not mistaken for the composer either.
_COMPOSER_PROMPT_RE = re.compile(r"^\s*❯(?:\s|$)")
_OPTION_PROMPT_RE = re.compile(r"^\s*❯\s*\d+\.")

# The bottom edge of a live inline dialog: its footer, or "(esc)" ending the last
# option of one that has none. A trailing run of blank / leading-❯ lines resting
# on it is queued-message or free-text-field output, not the composer. The plan
# dialog is a full-pane overlay with nothing below its footer, so it needs no
# token.
_DIALOG_FOOTER_TOKENS = (_HINT_CANCEL, "(esc)")
# The hints a permission dialog's footer shows, a narrow pane cutting the last
# one short with "…".
_APPROVAL_FOOTER_HINTS = (
    _HINT_AMEND,
    _HINT_CANCEL,
    _HINT_CONFIRM,
    _HINT_REPORT,
    _HINT_EXPLAIN,
)
# Key hints of an interactive popup that `classify` does not name.
_INTERACTIVE_HINTS = (
    _HINT_CANCEL,
    _HINT_CONFIRM,
    _HINT_SELECT,
    _HINT_CONTINUE,
    "(esc)",
)
# The composer's top and bottom borders: full-width rules of this character.
_RULE_CHAR = "─"
_MIN_RULE_WIDTH = 20
_DASHED_RULE_RE = re.compile(r"[╌─]{20,}")
# The hint a heading line ends with, right-aligned, where the footer has no room
# for it.
_REPORT_HINT_RE = re.compile(rf"\s{{2,}}{re.escape(_HINT_REPORT)}\s*$", re.I)
# "1 of 2", right-aligned on a heading line while more requests wait.
_COUNTER_RE = re.compile(r"\s{2,}\d+ of \d+\s*$")
# Where a subagent's suffix starts on the heading line, and the suffix whole.
_AGENT_MARK_RE = re.compile(r"(?<= )·(?= from\b|$)")
_AGENT_SUFFIX_RE = re.compile(r"· from the (.+?) agent")
SKILL_HEADING_RE = re.compile(r'^Use skill "(.+)"\?$')
# The heading whose tool is named by the lines below it.
TOOL_USE_HEADING = "Tool use"
# A command run outside the sandbox, drawn only while sandboxing is on.
UNSANDBOXED_BASH_HEADING = "Bash command (unsandboxed)"
# A line the options block ends with when the dialog is scrolled.
_MORE_LINES_PREFIX = "↑"
# The tip a Bash dialog may carry above its description; a narrow pane wraps it.
_AUTO_MODE_TIP = (
    "Tip: auto mode handles these prompts for you — choose "
    '"switch to auto mode" below'
)
# The line above the question of a request that Claude blocks by itself after a
# while, whitespace removed. The time in it counts down, and a warning sign may
# stand before it.
_AUTO_BLOCK_RE = re.compile(
    r"[^\x00-\x7f]{0,2}ClaudeCodewillautomaticallyblockthisrequestin[\dhms:]+,"
    r"toavoidholdingupanunattendedsession\.?"
)
# The same line without its time.
AUTO_BLOCK_NOTE = (
    "Claude Code will automatically block this request, "
    "to avoid holding up an unattended session"
)
# The indent of an option's wrapped label or description.
_OPTION_DETAIL_INDENT = " " * 5
# Characters with no column of their own: marks on the character before, and
# format characters.
_ZERO_WIDTH_CATEGORIES = frozenset({"Mn", "Me", "Cf"})
# The skin tones an emoji takes.
_EMOJI_MODIFIERS = range(0x1F3FB, 0x1F400)
_ZERO_WIDTH_JOINER = "\u200d"
# The columns a dialog can leave clear at the right where it wraps prose.
_PROSE_MARGIN = 4


def digest(data: str | bytes) -> str:
    """A short fingerprint of what was on screen or on disk."""
    if isinstance(data, str):
        data = data.encode()
    return hashlib.sha256(data).hexdigest()[:16]


def _strip_ansi(text: str) -> str:
    return strip_ansi(text)


def _plain_lines(screen: str) -> list[str]:
    return _strip_ansi(screen).replace("\xa0", " ").splitlines()


def _compact(text: str) -> str:
    return strip_whitespace(text)


@dataclass(frozen=True)
class _Folded:
    """Screen text to find markers in, in any case, literally or without
    whitespace, so a popup that wraps or pads differently still matches."""

    # Case-folded, lines joined.
    text: str
    # The same without whitespace.
    compact: str

    @classmethod
    def of(cls, lines: list[str]) -> Self:
        text = "\n".join(lines).casefold()
        return cls(text, _compact(text))

    def has_all(self, *markers: str) -> bool:
        return all(
            marker in self.text or _compact(marker) in self.compact
            for marker in map(str.casefold, markers)
        )


def _shows_any(line: str, *markers: str) -> bool:
    """Whether ``line`` shows one of the markers, in any case."""
    folded = line.casefold()
    return any(marker.casefold() in folded for marker in markers)


def _last_index(lines: list[str], matches: Callable[[str], Any]) -> int | None:
    """The index of the lowest line ``matches`` accepts."""
    return next((i for i in range(len(lines) - 1, -1, -1) if matches(lines[i])), None)


def _first_index(
    lines: list[str], matches: Callable[[str], Any], start: int = 0
) -> int:
    """The index of the first line from ``start`` that ``matches`` accepts, or the
    number of lines."""
    return next((i for i in range(start, len(lines)) if matches(lines[i])), len(lines))


def joined(lines: list[str]) -> str:
    """Text a dialog broke across lines without a space."""
    return "".join(line.strip() for line in lines)


def unboxed(line: str) -> str:
    """A dialog line without the bar that marks wrapped or multi-line text."""
    return re.sub(r"^\s*│", "", line)


def columns(text: str) -> int:
    """The terminal columns ``text`` takes, erring low: a row counted wider than
    drawn reads as full, and is joined to the next without its space."""
    total, previous = 0, ""
    for char in text:
        category = unicodedata.category(char)
        # An emoji joined to the one before is drawn as part of it.
        if not (
            category in _ZERO_WIDTH_CATEGORIES
            or ord(char) in _EMOJI_MODIFIERS
            or (previous == _ZERO_WIDTH_JOINER and category == "So")
        ):
            total += 2 if unicodedata.east_asian_width(char) in "WF" else 1
        previous = char
    return total


def wraps(line: str, below: str, width: int) -> bool:
    """Whether ``below`` may continue ``line`` in a dialog ``width`` columns wide:
    its first word did not fit."""
    words = unboxed(below).split()
    return bool(words) and columns(line.rstrip()) + 1 + columns(words[0]) >= width


def unwrapped(rows: Iterable[str], width: int) -> list[str]:
    """A dialog's ``rows`` as the lines of prose it wrapped, without their bars:
    a row goes on in the next where that one's first word did not fit, and is all
    barred or all not."""
    lines: list[str] = []
    above: str | None = None
    for row in rows:
        if not (text := unboxed(row).strip()):
            above = None
            continue
        if (
            above is not None
            and (unboxed(above) == above) == (unboxed(row) == row)
            and width
            and wraps(above, row, width - _PROSE_MARGIN)
        ):
            # A row filled to the pane's edge cut its word in two.
            cut = columns(above.rstrip()) >= width - 1
            lines[-1] += ("" if cut else " ") + text
        else:
            lines.append(text)
        above = row
    return lines


@dataclass
class DialogOption:
    number: int
    label: str
    selected: bool


@dataclass
class ApprovalDialog:
    """A permission dialog as drawn.

    ``tool_name`` and ``target`` are what the dialog itself reads as, which is
    not proof of the call behind it.
    """

    tool_name: str | None
    target: str | None
    question: str
    options: list[DialogOption]
    # The heading naming the tool; None when the top of the dialog is cut off.
    heading: str | None
    # The subagent the heading says is asking.
    agent: str | None
    # Lines above the first dashed rule.
    header: list[str]
    # Lines between the dashed rules; None without them.
    body: list[str] | None
    # Lines between the last dashed rule and the question.
    extra: list[str]
    # False when the dialog does not show enough to say which call it asks
    # about: its top is cut off, or its heading cannot be read.
    matchable: bool
    # The pane's width in columns; 0 when the dialog's top is cut off.
    width: int
    # Claude blocks the request by itself unless it is answered in time. The line
    # that says so is in none of the parts above: it changes every second.
    auto_blocks: bool

    @property
    def path_rows(self) -> list[str]:
        """The rows a dialog about a file draws its path on, without their bars.
        A Read's also hold the range asked for, after the path."""
        match _HEADING_TOOLS.get(self.heading or ""):
            case "Read":
                rows = [
                    row for line in self.body or [] if (row := unboxed(line).strip())
                ]
                if rows:
                    rows[0] = rows[0].removeprefix("Read(")
                    rows[-1] = rows[-1].removesuffix(")")
                return rows
            case "NotebookEdit":
                return [unboxed(line) for line in notebook_path_rows(self.header)]
            case _:
                return [unboxed(line) for line in self.header]

    @property
    def described_header(self) -> list[str]:
        """The header without blank lines and the auto-mode tip."""
        lines = [line for line in self.header if line.strip()]
        for start, line in enumerate(lines):
            if line.strip().startswith("Tip:"):
                # The lines that go on spelling the tip are its own.
                spelled = " ".join(line.split())
                end = start + 1
                while end < len(lines) and _AUTO_MODE_TIP.startswith(
                    longer := " ".join([spelled, *lines[end].split()])
                ):
                    spelled = longer
                    end += 1
                return lines[:start] + lines[end:]
        return lines

    @property
    def identity(self) -> str:
        """A digest of the lines on screen, apart from the highlight and the
        auto-mode tip. Spacing counts: ``rm -rf a /`` is not ``rm -rf a/``."""
        parts = [
            self.heading or "",
            self.agent or "",
            *self.described_header,
            "|",
            *(self.body or []),
            "|",
            *self.extra,
            self.question,
            *(f"{option.number}.{option.label}" for option in self.options),
        ]
        return digest("\n".join(part.rstrip() for part in parts))


@dataclass
class PlanDialog:
    """The ExitPlanMode "ready to proceed" dialog raised in plan mode, or the
    "Exit plan mode?" one (``exit_only``) of a plan mode left without a plan.

    The accept options vary by Claude subscription plan, so they are selected by
    label, never by position: ``manual_option`` exits to ``default`` (edits still
    prompt) and ``auto_option`` exits to the ``auto`` permission mode. The auto
    option is absent on some plans, hence optional.
    """

    options: list[DialogOption]
    # The plan file as the footer shows it: whole, or cut short with "…" where the
    # footer is too long for the pane.
    plan_path: str | None
    exit_only: bool = False

    @property
    def path_elided(self) -> bool:
        return self.plan_path is not None and "…" in self.plan_path

    @property
    def manual_option(self) -> DialogOption | None:
        """The "Yes, manually approve edits" option → exits to ``default``.

        Falls back to the first "Yes" that is not the auto option, so if the
        manual label shifts in a future build a default-target approval still
        never presses "use auto mode" (which would widen permissions).
        """
        yes = [opt for opt in self.options if opt.label.lower().startswith("yes")]
        manual = next((opt for opt in yes if "manual" in opt.label.lower()), None)
        if manual is not None:
            return manual
        auto = self.auto_option
        return next((opt for opt in yes if opt is not auto), None)

    @property
    def auto_option(self) -> DialogOption | None:
        """The "Yes, and use auto mode" option → exits to ``auto`` (may be absent)."""
        return next(
            (
                opt
                for opt in self.options
                if opt.label.lower().startswith("yes") and "auto" in opt.label.lower()
            ),
            None,
        )


_COMPOSER_PROMPT = "❯"
# The composer's prompt, and the one it shows in shell mode.
_COMPOSER_PREFIXES = (_COMPOSER_PROMPT, "!")
# How the idle composer's ghost placeholder starts. A message may start the same
# way, so the words tell it only where nothing shows how it is drawn.
_COMPOSER_PLACEHOLDER_PREFIX = 'Try "'
# What the composer shows while a message is queued behind the running turn, in
# its two forms. No one types exactly these.
_QUEUED_PLACEHOLDERS = frozenset(
    {
        "Press up to edit queued messages",
        "Press up to edit queued messages, Enter to send them now",
    }
)


def _is_placeholder(text: str, *, idle_hint: bool) -> bool:
    """Whether the composer's text after its prompt is a placeholder, known by its
    words. ``idle_hint`` counts the idle composer's too."""
    text = " ".join(text.split())
    return text in _QUEUED_PLACEHOLDERS or (
        idle_hint and text.startswith(_COMPOSER_PLACEHOLDER_PREFIX)
    )


# A top border counting the input rows hidden above. The count sits at the left;
# a session label sits at the right.
_HIDDEN_ABOVE_RE = re.compile(r"^─{1,4} [^─]*(↑ \d+ more) ")
# The bottom border's count of rows hidden below.
_HIDDEN_BELOW_RE = re.compile(r"^─{1,4} [^─]*(↓ \d+ more) ")
# How the placeholder of the agents view's box starts. That box is not the
# session's own, and no request is drawn over it.
_AGENTS_VIEW_PLACEHOLDER = "describe a task"
# What stands over the box while a request is on its way to being drawn, as for
# a plan's after a half-typed message is cleared, and how many rows over the box
# can hold it: a hint may stand under it.
_PERMISSION_WAIT = "Waiting for permission"
_BOX_STATUS_ROWS = 3
# What the composer draws in place of an image path or a long paste.
_CHIP_RE = re.compile(r"\[(?:Image #\d+|Pasted text #\d+[^\]]*)\]")
# The shortest piece showing that a message left in the composer is still there.
_STRANDED_FRAGMENT = 12
# The shortest piece showing that the composer holds a message that no send is
# known to have left there.
_UNRECORDED_FRAGMENT = 40


def _is_composer_line(line: str) -> bool:
    """Whether a line is the live composer input prompt rather than a dialog row.

    The composer is a leading ``❯`` prompt followed by free text — a typed
    message, a slash command, the idle placeholder, or nothing. A ``❯`` embedded
    mid-line is dialog body or transcript content and is not a prompt. A dialog's
    selected option leads with the glyph but as ``❯ 1.`` (handled by
    `_OPTION_PROMPT_RE`); option rows are excluded too.
    """
    return (
        _COMPOSER_PROMPT_RE.match(line) is not None
        and _OPTION_PROMPT_RE.match(line) is None
    )


def _rests_on_dialog_footer(lines: list[str], run_end: int) -> int | None:
    """Index of the dialog footer the trailing run ending at ``run_end`` rests on.

    Walks up over the contiguous run of blank and composer (leading-``❯``) lines;
    returns the index of the line below it when that line is a dialog footer, else
    None.
    """
    j = run_end
    while j >= 0 and (not lines[j].strip() or _is_composer_line(lines[j])):
        j -= 1
    if j >= 0 and _shows_any(lines[j], *_DIALOG_FOOTER_TOKENS):
        return j
    return None


def _is_column0_rule(line: str) -> bool:
    stripped = line.rstrip()
    return len(stripped) >= _MIN_RULE_WIDTH and set(stripped) == {_RULE_CHAR}


def _is_dashed_rule(line: str) -> bool:
    """A rule that frames a permission dialog's call."""
    return _DASHED_RULE_RE.fullmatch(line.strip()) is not None


def _last_rule_index(lines: list[str]) -> int | None:
    """The lowest column-0 rule, which tops the live dialog."""
    return _last_index(lines, _is_column0_rule)


def _live_composer_frame(lines: list[str]) -> tuple[int, int] | None:
    """Indices of the live composer's top and bottom borders, when it is drawn.

    The borders are rules at column 0, which may carry a label, with the prompt
    directly under the top one. Input taller than the box hides rows: the top
    rule then counts them (``↑ N more``) and the row under it has no prompt
    (shell mode keeps ``!``). Typed rows other than the prompt's are indented, so
    quoted text cannot reproduce the frame.
    """
    for top in range(len(lines) - 3, -1, -1):
        if not _is_border(lines[top]):
            continue
        first = lines[top + 1]
        if not (
            first.startswith(_COMPOSER_PREFIXES)
            or (_HIDDEN_ABOVE_RE.match(lines[top]) and _is_input_row(first))
        ):
            continue
        bottom = top + 2
        while bottom < len(lines) and _is_input_row(lines[bottom]):
            bottom += 1
        if bottom < len(lines) and _is_border(lines[bottom]):
            return top, bottom
    return None


def _is_input_row(line: str) -> bool:
    """Blank or indented: an input row that carries no prompt."""
    return not line.strip() or line[0].isspace()


def holds_chip(row: str) -> bool:
    """Whether a composer row draws a chip in place of an image or a paste."""
    return _CHIP_RE.search(row) is not None


@dataclass(frozen=True)
class ComposerInput:
    """What the live composer holds, without its ghost text."""

    # Whether it is in shell mode, where the input runs as a command.
    shell: bool
    # The visible input rows, without the prompt.
    rows: tuple[str, ...]
    # The borders' counts of rows hidden above and below, each empty when none are.
    hidden: tuple[str, str]

    @property
    def overflows(self) -> bool:
        return any(self.hidden)

    @property
    def holds_input(self) -> bool:
        """Hidden rows are input, whatever the visible ones hold."""
        return self.overflows or any(self.rows)

    @property
    def clear(self) -> bool:
        return not (self.shell or self.holds_input)

    def holds_stranded(self, text: str) -> bool:
        """Whether ``text``, left by an unconfirmed send, may still be here. Hidden
        rows and shell mode count, as neither shows that it is gone."""
        if self.overflows or self.shell:
            return True
        sent = compact_as_typed(text)
        fragments = self._fragments()
        if not (sent and fragments):
            # A chip may be all that shows of it.
            return bool(sent) and any(map(holds_chip, self.rows))
        return (
            sent in "".join(fragments)
            or all(fragment in sent for fragment in fragments)
            or any(
                len(fragment) >= _STRANDED_FRAGMENT and fragment in sent
                for fragment in fragments
            )
        )

    @property
    def fingerprint(self) -> str:
        """Tells whether the composer holds what it did before. A rewrap does not
        change it while every row shows outside shell mode. Rows scrolled out of
        view are counted, not read."""
        if self.overflows or self.shell:
            return digest("\n".join([str(self.shell), *self.hidden, *self.rows]))
        return digest(_compact("".join(self.rows)))

    def holds_message(self, text: str) -> bool:
        """Whether the visible input is ``text``, contains all of a long ``text``,
        or is a long stretch of it."""
        sent = compact_as_typed(text)
        fragments = self._fragments()
        if not (sent and fragments):
            return False
        # A typed leading ``!`` switches to shell mode and is drawn as the prompt.
        visible = ("!" if self.shell else "") + "".join(fragments)
        if visible == sent or (len(sent) >= _UNRECORDED_FRAGMENT and sent in visible):
            return True
        return len(visible) >= _UNRECORDED_FRAGMENT and all(
            fragment in sent for fragment in fragments
        )

    def _fragments(self) -> list[str]:
        """The visible rows' text around any chips, without whitespace."""
        return [
            fragment
            for row in self.rows
            for piece in _CHIP_RE.split(row)
            if (fragment := _compact(piece))
        ]


def composer_input(screen: str) -> ComposerInput | None:
    """What the composer holds, or None when it is not drawn."""
    lines = _plain_lines(screen)
    if (frame := _drawn_frame(lines)) is None:
        return None
    top, bottom = frame
    first = lines[top + 1]
    typed = _plain_lines(blank_ghost(screen))[top + 1 : bottom]
    # Taken off by position, as the prompt may itself be drawn as ghost text.
    if first.startswith(_COMPOSER_PREFIXES):
        typed[0] = typed[0][1:]
    rows = tuple(row.strip() for row in typed)
    if _is_placeholder(" ".join(rows), idle_hint="\x1b" not in screen):
        rows = ()
    return ComposerInput(
        shell=first.startswith("!"), rows=rows, hidden=_hidden_labels(lines, frame)
    )


def _hidden_labels(lines: list[str], frame: tuple[int, int]) -> tuple[str, str]:
    """The frame's ``↑ N more`` and ``↓ N more``, each empty when absent."""
    top, bottom = frame
    above = _HIDDEN_ABOVE_RE.match(lines[top])
    below = _HIDDEN_BELOW_RE.match(lines[bottom])
    return (above[1] if above else "", below[1] if below else "")


def shows_idle_composer(screen: str) -> bool:
    """Whether the composer is drawn with no turn running."""
    footer = _footer_below_composer(screen)
    return footer is not None and not footer.has_all(_HINT_INTERRUPT)


def shows_running_turn(screen: str) -> bool:
    """Whether the composer is drawn with a turn running."""
    footer = _footer_below_composer(screen)
    return footer is not None and footer.has_all(_HINT_INTERRUPT)


def _footer_below_composer(screen: str) -> _Folded | None:
    """What is drawn under the composer, or None when it is not drawn."""
    lines = _plain_lines(screen)
    if (frame := _drawn_frame(lines)) is None:
        return None
    return _Folded.of(lines[frame[1] + 1 :])


def _active_region(lines: list[str]) -> list[str]:
    """The pane text below the live composer, where a live dialog or popup draws.

    Scoping here drops dialog signatures quoted higher in settled transcript.
    When the composer frame is drawn the region starts at its bottom border, so a
    typed message quoting a dialog is excluded. Otherwise it starts at the
    bottom-most composer prompt; a trailing run of blank / leading-``❯`` lines
    resting on a dialog footer is queued messages or a free-text answer field,
    so the scan skips it and continues above the footer.
    """
    if (frame := _live_composer_frame(lines)) is not None:
        return lines[frame[1] :]
    i = len(lines) - 1
    while i >= 0:
        if not _is_composer_line(lines[i]):
            i -= 1
            continue
        footer_idx = _rests_on_dialog_footer(lines, i)
        if footer_idx is None:
            return lines[i:]
        i = footer_idx - 1
    return lines


def composer_ready(screen: str) -> bool:
    """Whether the Claude TUI composer prompt is drawn and able to take input.

    True once the ``❯`` prompt line exists. A freshly relaunched pane (reattach
    or restart) shows the boot screen with no prompt for a beat; the tmux
    transport waits on this before pasting so the keystrokes are not dropped.
    """
    lines = _plain_lines(screen)
    return any(_COMPOSER_PROMPT in line for line in lines)


def composer_is_empty(screen: str) -> bool:
    """Whether the Claude TUI composer (input box) is empty, ghost text aside.

    Without the framed composer, the bottom-most prompt line is the live input (a
    submitted turn echoes above it with the same glyph). With no prompt line the
    pane is booting or dead and nothing has been submitted, so return False.
    """
    if (typed := composer_input(screen)) is not None:
        return typed.clear
    lines = _plain_lines(screen)
    prompt_lines = [line for line in lines if _COMPOSER_PROMPT in line]
    if not prompt_lines:
        return False
    after_prompt = prompt_lines[-1].split(_COMPOSER_PROMPT, 1)[1].strip()
    # Only the words tell a placeholder here: with no frame this line may echo a
    # sent message, which most themes draw grey.
    return after_prompt == "" or _is_placeholder(after_prompt, idle_hint=True)


def shows_no_request(screen: str) -> bool:
    """Whether the pane shows that no request waits on it: the session's own
    input box, empty, with no request over it, drawn or said to be coming.

    Claude keeps a request above a message being typed, and for a moment after
    the box is emptied.
    """
    lines = _plain_lines(screen)
    if (frame := _drawn_frame(lines)) is None or not composer_is_empty(screen):
        return False
    top = frame[0]
    above = lines[:top]
    status = [line for line in above if line.strip()][-_BOX_STATUS_ROWS:]
    return (
        _AGENTS_VIEW_PLACEHOLDER not in lines[top + 1]
        and not any(_PERMISSION_WAIT in line for line in status)
        and not _asks_above(above)
    )


def _asks_above(lines: list[str]) -> bool:
    """Whether a question with numbered options stands under the last rule, as
    in a request drawn above the input box. A tall request's top rule scrolls
    away, leaving the dashed one over its question."""
    if (ruled := _last_index(lines, _is_dashed_rule)) is None:
        return False
    asked = _first_index(lines, lambda line: line.rstrip().endswith("?"), ruled + 1)
    return _first_index(lines, _is_first_option, asked + 1) < len(lines)


def _bounds_question(line: str) -> bool:
    """Whether ``line`` sets a dialog's question apart from what it asks about: a
    blank line, a rule, or a row of a barred note."""
    return not line.strip() or _is_dashed_rule(line) or unboxed(line) != line


def _unwrap_asks(lines: list[str]) -> list[str]:
    """``lines`` with the dialog's question on one row where a narrow pane wrapped it.

    The question is the block right above the options, from the first row there
    that opens one. What the dialog asks about is set apart from that block, and
    may hold the same words.
    """
    if (opened := _last_index(lines, _ASK_OPENER_RE.match)) is None:
        return lines
    # The first option list under it: a later "1." is a label's or a message's.
    options = _first_index(lines, _is_first_option, opened)
    if (
        options == len(lines)
        or (end := _last_index(lines[:options], str.strip)) is None
    ):
        return lines
    top = end
    while top and not _bounds_question(lines[top - 1]):
        top -= 1
    start = _first_index(lines[: end + 1], _ASK_OPENER_RE.match, top)
    rows = lines[start : end + 1]
    # One question over several rows, which only its last row ends.
    if not 1 < len(rows) <= _ASK_ROWS or [
        row.rstrip().endswith("?") for row in rows
    ] != [False] * (len(rows) - 1) + [True]:
        return lines
    width = max(
        (len(line.rstrip()) for line in lines if _is_column0_rule(line)), default=0
    )
    asked = rows[0].rstrip()
    for above, row in pairwise(rows):
        # A row filled to the pane's edge cut its word in two.
        cut = width and len(above.rstrip()) >= width - 1
        asked += ("" if cut else " ") + row.strip()
    return [*lines[:start], asked, *lines[end + 1 :]]


def classify(screen: str) -> PaneScreen:
    # Match only within the active region (the bottom-most dialog/composer block),
    # not the whole pane: substring/compact matching against scrollback would let
    # a marker quoted in transcript content read as a live dialog.
    screen_lines = _strip_ansi(screen).splitlines()
    lines = _unwrap_asks(_active_region(screen_lines))
    region = _Folded.of(lines)
    # Read by structure before any marker: these quote no other dialog.
    if _read_model_dialog(lines) is not None:
        return PaneScreen.MODEL_DIALOG
    if _asks_permission(lines):
        return PaneScreen.APPROVAL
    # Read by structure before any other marker: a footer may be cut short or
    # absent, and the prompt may quote another dialog's text.
    if _is_ruled_approval(lines):
        return PaneScreen.APPROVAL
    if _asks_plan(lines):
        return PaneScreen.PLAN
    # A dialog takes the composer's place; an agent may quote this one above it.
    if _exit_plan_title(lines) is not None and not composer_drawn(screen):
        return PaneScreen.PLAN
    # Below the approval and plan checks, whose text may quote the popup's choices,
    # and above the question one, which this popup otherwise reads as.
    if _is_clipped_model_popup(lines):
        return PaneScreen.MODEL_DIALOG
    if region.has_all(*_QUESTION_SELECT_MARKERS) or _is_multiple_choice_tab(lines):
        return PaneScreen.QUESTION
    if region.has_all(_TRUST_MARKER) or region.has_all(_TRUST_OPTION, _HINT_CONFIRM):
        return PaneScreen.TRUST
    if region.has_all(*_MODEL_MARKERS):
        return PaneScreen.MODEL_SELECTOR
    if region.has_all(*_EFFORT_MARKERS):
        return PaneScreen.EFFORT_POPUP
    if _is_auto_mode_teaching(screen_lines, lines):
        return PaneScreen.AUTO_MODE_TEACHING
    return PaneScreen.OTHER


def _footer_below_options(
    lines: list[str], asks: Callable[[str], Any]
) -> list[str] | None:
    """The lines under the last option of the last line ``asks`` accepts, where a
    dialog's footer is. None when no option follows it or a rule does: a dialog
    quoted in the transcript above a popup is followed by that popup's own
    options, footer or top rule."""
    if (asked := _last_index(lines, asks)) is None:
        return None
    below = lines[asked + 1 :]
    # Queued messages below the footer are not options.
    while below and (not below[-1].strip() or below[-1].lstrip().startswith("❯")):
        below.pop()
    if (option := _last_index(below, _OPTION_RE.match)) is None:
        return None
    footer = below[option + 1 :]
    return None if any(map(_is_column0_rule, footer)) else footer


def _asks_permission(lines: list[str]) -> bool:
    """Whether the footer under the last "Do you want to …?" question's options is
    a permission dialog's."""
    footer = _footer_below_options(lines, _QUESTION_START_RE.match)
    return footer is not None and _Folded.of(footer).has_all(_HINT_AMEND, _HINT_CANCEL)


def _asks_plan(lines: list[str]) -> bool:
    """Whether the footer under the last "Would you like to proceed?" question's
    options is the plan dialog's. An agent may quote that dialog."""
    footer = _footer_below_options(lines, _PLAN_QUESTION_RE.search)
    return footer is not None and _Folded.of(footer).has_all(_PLAN_FOOTER)


def _exit_plan_title(lines: list[str]) -> int | None:
    """The row titling an "Exit plan mode?" dialog: the last such title, with the
    dialog's text, options and footer under it."""
    footer = _footer_below_options(lines, _EXIT_PLAN_RE.match)
    if footer is None or not _Folded.of(footer).has_all(_HINT_CONFIRM, _HINT_CANCEL):
        return None
    title = _last_index(lines, _EXIT_PLAN_RE.match)
    if title is None or not _Folded.of(lines[title + 1 :]).has_all(_EXIT_PLAN_BODY):
        return None
    return title


def _is_auto_mode_teaching(screen_lines: list[str], active: list[str]) -> bool:
    """Whether the popup below the last border is the auto-mode consent modal.

    Its highlighted row is an unnumbered ``❯`` one, which reads as a composer
    prompt and starts the active region below the title. Without a border, as in
    the boxed layout, the active region is the popup. A draft quoting the title
    lies above its composer's bottom border, labelled or not.
    """
    top = _last_index(screen_lines, _is_border)
    popup = screen_lines[top + 1 :] if top is not None else active
    return _Folded.of(popup).has_all(*_AUTO_MODE_TEACHING_MARKERS)


def _is_multiple_choice_tab(lines: list[str]) -> bool:
    """Whether the popup below the last rule (the whole region when no rule shows,
    as for a popup taller than the pane) is a multiple-choice tab; a footer or
    checkbox rows quoted above its top rule do not count."""
    top = _last_rule_index(lines)
    popup = lines[top + 1 :] if top is not None else lines
    return _Folded.of(popup).has_all(*_QUESTION_TOGGLE_MARKERS) and any(
        _CHECKBOX_OPTION_RE.match(line) for line in popup
    )


def _asked_index(lines: list[str], asks: Callable[[str], Any]) -> int | None:
    """The row the dialog asks its question on: the lowest ``asks`` accepts, below
    the rules that frame what it asks about, with no row under it opening another
    question. None where the dialog's own isn't read whole, as a higher one is
    then part of what it asks about, or of the transcript."""
    if (asked := _last_index(lines, asks)) is None:
        return None
    if (framed := _last_index(lines, _is_dashed_rule)) is not None and asked < framed:
        return None
    if _first_index(lines, _ASK_OPENER_RE.match, asked + 1) < len(lines):
        return None
    return asked


def _is_ruled_approval(lines: list[str]) -> bool:
    """A ruled block that sets its call between dashed rules above a "Do you want
    to …?" question, followed only by Yes … No options, their details, queued
    messages and a footer, if any. Reads a dialog whose footer is cut short or
    absent.

    The call's rules tell it from a question popup and from a startup prompt, and
    the last option must be "No": a question popup ends in its free-text row.
    """
    if (question := _asked_index(lines, _QUESTION_RE.match)) is None:
        return False
    top = _last_rule_index(lines[:question])
    if top is None or not any(map(_is_dashed_rule, lines[top + 1 : question])):
        return False
    below = [line for line in lines[question + 1 :] if line.strip()]
    options = _numbered_run(_parse_options(below))
    labels = [option.label.lower() for option in options]
    footer = [
        line
        for line in below
        if not (
            _OPTION_RE.match(line)
            or _is_composer_line(line)
            or line.startswith(_OPTION_DETAIL_INDENT)
            or _is_scroll_hint(line)
        )
    ]
    return (
        any(option.selected for option in options)
        and any(label.startswith("yes") for label in labels)
        and labels[-1].startswith("no")
        and (
            all(map(_is_approval_footer, footer))
            # A narrow pane breaks the footer between rows.
            or _is_approval_footer(" ".join(line.strip() for line in footer))
        )
    )


def _numbered_run(options: list[DialogOption]) -> list[DialogOption]:
    """The options up to the first number that does not follow the one before: a
    numbered queued message below the dialog starts a run of its own."""
    run: list[DialogOption] = []
    for option in options:
        if run and option.number != run[-1].number + 1:
            break
        run.append(option)
    return run


def _is_approval_footer(line: str) -> bool:
    """Whether every ``·``-separated hint on ``line`` is a permission dialog's, or
    the start of one cut short with "…". A question popup's footer offers keys
    that a permission dialog's never does."""
    return all(
        any(
            hint == part
            or (len(part) > 1 and part.endswith("…") and hint.startswith(part[:-1]))
            for hint in _APPROVAL_FOOTER_HINTS
        )
        for part in (part.strip().casefold() for part in line.split("·"))
    )


def _is_scroll_hint(line: str) -> bool:
    """A "↑ …" line that is no footer: a popup's footer can start with ↑/↓ too."""
    return line.strip().startswith(_MORE_LINES_PREFIX) and not _shows_any(
        line, *_DIALOG_FOOTER_TOKENS
    )


def composer_drawn(screen: str) -> bool:
    """Whether the composer's bordered input box is on screen.

    A dialog or panel replaces it, so no composer means keystrokes would land in
    something else.
    """
    return _drawn_frame(_plain_lines(screen)) is not None


def _drawn_frame(lines: list[str]) -> tuple[int, int] | None:
    """The live composer's frame, unless a popup below it has taken its place and
    the box is left over from earlier in the scrollback."""
    if (frame := _live_composer_frame(lines)) is None or any(
        _is_border(line) or _is_interactive_line(line) for line in lines[frame[1] + 1 :]
    ):
        return None
    return frame


def _is_interactive_line(line: str) -> bool:
    return bool(
        _OPTION_PROMPT_RE.match(line)
        or _QUESTION_RE.match(line)
        or _shows_any(line, *_INTERACTIVE_HINTS)
    )


def _is_border(line: str) -> bool:
    stripped = line.rstrip()
    return (
        len(stripped) >= _MIN_RULE_WIDTH
        and stripped.startswith(_RULE_CHAR * 2)
        and stripped.endswith(_RULE_CHAR)
    )


def _looks_interactive(screen: str) -> bool:
    return any(
        _is_interactive_line(line)
        for line in _active_region(_strip_ansi(screen).splitlines())
    )


def trust_option_offset(screen: str) -> int | None:
    """Rows from the trust prompt's highlighted option to its trust option.

    Positive means the trust option is below the highlight. None when either
    row is missing. Callers classify the screen as the trust prompt first.
    """
    rows = [line for line in _strip_ansi(screen).splitlines() if line.strip()]
    selected = max(
        (i for i, row in enumerate(rows) if _COMPOSER_PROMPT_RE.match(row)),
        default=None,
    )
    trust = max(
        (i for i, row in enumerate(rows) if _shows_any(row, _TRUST_OPTION)),
        default=None,
    )
    if selected is None or trust is None:
        return None
    return trust - selected


def composer_holds_input(screen: str) -> bool:
    """Whether the live composer holds an unsent message or shell command that
    ``Enter`` submits.

    Read from the framed composer only: a panel replaces it, and earlier prompts
    echo above with the same ``❯`` glyph.
    """
    typed = composer_input(screen)
    return typed is not None and typed.holds_input and not shows_blocking_dialog(screen)


def shows_blocking_dialog(screen: str) -> bool:
    """Whether a modal popup is on screen that would capture ``Enter``.

    The composer prompt glyph ``❯`` also marks the selected option of an
    approval/trust dialog, so a snapshot showing a dialog looks "ready" to the
    composer probes. The tmux transport consults this to avoid pasting or
    submitting a message into a dialog (which would select an option — e.g.
    auto-approve a tool). A popup `classify` does not know counts too, by its
    options or key hints standing where the composer should be.
    """
    if classify(screen) is not PaneScreen.OTHER:
        return True
    return not composer_drawn(screen) and _looks_interactive(screen)


def _parse_options(lines: list[str]) -> list[DialogOption]:
    options: list[DialogOption] = []
    for line in lines:
        match = _OPTION_RE.match(line)
        if match is None:
            continue
        options.append(
            DialogOption(
                number=int(match.group(2)),
                label=match.group(3),
                selected=match.group(1) is not None,
            )
        )
    return options


def _parse_wrapped_options(lines: list[str]) -> list[DialogOption]:
    """``_parse_options`` for a dialog whose labels a narrow pane wraps: a row
    indented to the label's column goes on it. A label is how a plan's options
    are told apart."""
    options: list[DialogOption] = []
    column: int | None = None
    for line in lines:
        if match := _OPTION_RE.match(line):
            options.extend(_parse_options([line]))
            column = match.start(3)
        elif (
            column is not None
            and line.strip()
            and len(line) - len(line.lstrip()) >= column
        ):
            label = f"{options[-1].label} {line.strip()}"
            options[-1] = replace(options[-1], label=label)
        else:
            column = None
    return options


def parse_approval(screen: str) -> ApprovalDialog | None:
    """Parse a tool-permission dialog, or None if the screen is not one."""
    screen = _strip_ansi(screen)
    if classify(screen) is not PaneScreen.APPROVAL:
        return None
    lines = _unwrap_asks(_active_region(screen.splitlines()))
    if (question_idx := _asked_index(lines, _QUESTION_RE.match)) is None:
        return None
    match = _QUESTION_RE.match(lines[question_idx])
    assert match is not None
    question = match.group(1)

    # Options live between the question and the footer; bounding the slice keeps
    # diff-preview lines like "  1 waypoint-probe" (no dot) and numbered list
    # content out of the option set.
    footer_idx = _first_index(
        lines, lambda line: _shows_any(line, *_APPROVAL_FOOTER_HINTS), question_idx
    )
    options = _numbered_run(_parse_options(lines[question_idx + 1 : footer_idx]))
    above, auto_blocks = _without_countdown(lines[:question_idx])
    width, heading, agent, matchable, header, body, extra = _split_dialog(above)
    tool_name, target = _read_tool_target(heading, header, body, question)

    return ApprovalDialog(
        tool_name=tool_name,
        target=target or None,
        question=question,
        options=options,
        heading=heading,
        agent=agent,
        header=header,
        body=body,
        extra=extra,
        matchable=matchable,
        width=width,
        auto_blocks=auto_blocks,
    )


def _names_a_tool(heading: str) -> bool:
    return (
        heading in _HEADING_TOOLS
        or heading == TOOL_USE_HEADING
        or SKILL_HEADING_RE.match(heading) is not None
    )


def _read_heading(lines: list[str], start: int) -> tuple[str, str | None, int, bool]:
    """The heading at ``start``, the agent it names, the line after it, and
    whether it was fully read.

    A subagent's suffix is a column beside the title and wraps within it, so its
    later lines are indented to where its ``·`` stands. Text below a heading
    without one is the call's, which the model wrote.
    """
    first = _REPORT_HINT_RE.sub("", lines[start]).rstrip()
    first = _COUNTER_RE.sub("", first)
    if (mark := _AGENT_MARK_RE.search(first)) is None:
        below = lines[start + 1].strip() if start + 1 < len(lines) else ""
        # A suffix on a line of its own is no known layout.
        return first.strip(), None, start + 1, not below.startswith("· from")
    column = mark.start()
    title, suffix = first[:column].strip(), first[column:]
    end = start + 1
    while (
        (agent := _AGENT_SUFFIX_RE.fullmatch(suffix)) is None
        and end < len(lines)
        and len(lines[end]) - len(lines[end].lstrip(" ")) == column
    ):
        suffix = f"{suffix} {lines[end].strip()}"
        end += 1
    # A pane too narrow for the title wraps it in its own column, leaving only
    # part of it here.
    if agent is None or not _names_a_tool(title):
        return first.strip(), None, start + 1, False
    return title, agent.group(1), end, True


def _without_countdown(lines: list[str]) -> tuple[list[str], bool]:
    """The ``lines`` above a question without the countdown that may end them, and
    whether it does."""
    end = len(lines)
    while end and not lines[end - 1].strip():
        end -= 1
    text = ""
    for start in range(end - 1, -1, -1):
        if not lines[start].strip() or len(text) > 2 * len(AUTO_BLOCK_NOTE):
            break
        text = _compact(unboxed(lines[start])) + text
        if _AUTO_BLOCK_RE.fullmatch(text):
            return lines[:start], True
    return lines, False


def _split_dialog(
    lines: list[str],
) -> tuple[int, str | None, str | None, bool, list[str], list[str] | None, list[str]]:
    """Split the lines above a dialog's question into its parts."""
    top = _last_rule_index(lines)
    heading: str | None = None
    agent: str | None = None
    matchable = False
    width = 0
    if top is not None:
        width = len(lines[top].rstrip())
        start = _first_index(lines, str.strip, top + 1)
        if start < len(lines):
            heading, agent, end, matchable = _read_heading(lines, start)
            lines = lines[end:]
    rules = [i for i, line in enumerate(lines) if _is_dashed_rule(line)]
    header, body, extra = lines, None, []
    if len(rules) >= 2:
        first, last = rules[0], rules[-1]
        header, body, extra = lines[:first], lines[first + 1 : last], lines[last + 1 :]
    elif rules and heading is None:
        # Only the bottom rule is left of a dialog whose top scrolled away.
        header, body, extra = [], lines[: rules[0]], lines[rules[0] + 1 :]
    return width, heading, agent, matchable, _trim(header), body, _trim(extra)


def _trim(lines: list[str]) -> list[str]:
    kept = [i for i, line in enumerate(lines) if line.strip()]
    return lines[kept[0] : kept[-1] + 1] if kept else []


def parse_plan_dialog(screen: str) -> PlanDialog | None:
    """Parse the ExitPlanMode dialog, or None if the screen is not one.

    The interactive options follow the "Would you like to proceed?" question; the
    saved-plan path is named in the footer. Both are scoped to the active region
    and anchored to the bottom-most question so a plan an agent quoted earlier in
    the transcript cannot be parsed in its place.
    """
    screen = _strip_ansi(screen)
    if classify(screen) is not PaneScreen.PLAN:
        return None
    lines = _unwrap_asks(_active_region(screen.splitlines()))
    if not _asks_plan(lines) and (title := _exit_plan_title(lines)) is not None:
        options = _numbered_run(_parse_wrapped_options(lines[title + 1 :]))
        return PlanDialog(options=options, plan_path=None, exit_only=True)
    if (question_idx := _asked_index(lines, _PLAN_QUESTION_RE.search)) is None:
        return None

    # Bound the option slice on the sub-hint that sits directly below the
    # options, not on the plan-path line: the path is collected in its own pass
    # below, and keying the bound on it would slice the options away if a future
    # build rendered the path above them.
    footer_idx = _first_index(
        lines, lambda line: _shows_any(line, _PLAN_FOOTER), question_idx
    )
    options = _parse_wrapped_options(lines[question_idx + 1 : footer_idx])

    # Below the sub-hint, where a long path wraps onto the following lines.
    below = lines[footer_idx + 1 if footer_idx < len(lines) else question_idx + 1 :]
    paths = _PLAN_PATH_RE.findall(joined(below))

    return PlanDialog(options=options, plan_path=paths[-1] if paths else None)


# Dialog headings that name the tool by themselves.
_HEADING_TOOLS: dict[str, str] = {
    "Bash command": "Bash",
    UNSANDBOXED_BASH_HEADING: "Bash",
    "Create file": "Write",
    "Write file": "Write",
    "Overwrite file": "Write",
    "Edit file": "Edit",
    "Update file": "Edit",
    "Edit notebook": "NotebookEdit",
    "Read file": "Read",
    "Fetch": "WebFetch",
}
_FILE_QUESTION_RE = re.compile(
    r"Do you want to (create|overwrite|write to|make this edit to|edit|update)"
    r" (.+?)\?$"
)
_NOTEBOOK_CHANGE_RE = re.compile(r"^\s*(Replace|Insert|Delete) ")


def _extract_bash_command(header: list[str], body: list[str] | None) -> str | None:
    if body is not None:
        # Hints and descriptions sit outside the ruled command body.
        end = _first_index(body, _is_dashed_rule)
        return dedent("\n".join(unboxed(line) for line in body[:end])).strip() or None
    # Without a ruled body the command is the first line, unless a lone rule or
    # the tip shows the dialog was read short.
    if any(map(_is_dashed_rule, header)):
        return None
    if _compact("\n".join(header)).startswith(
        _compact("Tip: auto mode handles these prompts for you")
    ):
        return None
    return next((line.strip() for line in header if line.strip()), None)


def _header_path(header: list[str]) -> str | None:
    """The path under a file dialog's title. A narrow pane wraps it over rows it
    marks with a bar."""
    rows = [line for line in header if line.strip()]
    if not rows:
        return None
    if unboxed(rows[0]) == rows[0]:
        return rows[0].strip()
    return joined([unboxed(r) for r in takewhile(lambda r: unboxed(r) != r, rows)])


def notebook_path_rows(header: list[str]) -> list[str]:
    """The header rows above the last that reads as the change made: a folder's
    name can read as one too."""
    return header[: _last_index(header, _NOTEBOOK_CHANGE_RE.match)]


def _read_tool_target(
    heading: str | None, header: list[str], body: list[str] | None, question: str
) -> tuple[str | None, str | None]:
    """The tool and target the dialog reads as. Nothing above the dialog is
    consulted: a call echoed there may be another one."""
    shown = [*header, *(body or [])]
    text = "\n".join(unboxed(line).strip() for line in shown if line.strip())
    if heading is not None:
        if skill := SKILL_HEADING_RE.match(heading):
            return "Skill", skill.group(1)
        match _HEADING_TOOLS.get(heading):
            case "Bash":
                return "Bash", _extract_bash_command(header, body)
            case "Write" | "Edit" as tool:
                return tool, _header_path(header)
            case "NotebookEdit":
                return "NotebookEdit", joined(notebook_path_rows(header))
            case "Read":
                call = joined(body or [])
                return "Read", call.removeprefix("Read(").removesuffix(")")
            case "WebFetch":
                return "WebFetch", text
        if heading == TOOL_USE_HEADING:
            first = joined(body or [])
            if first.startswith("Web Search("):
                return "WebSearch", text
            if first.startswith("Agent("):
                return "Agent", text
            return None, text
    # File operations name the path in the question itself.
    if file_question := _FILE_QUESTION_RE.match(question):
        verb = file_question.group(1)
        tool = "Write" if verb in {"create", "overwrite", "write to"} else "Edit"
        return tool, file_question.group(2)
    return None, text if heading is not None else None


class ModelRow(NamedTuple):
    """One row of the ``/model`` selector."""

    # The name column, without the mark of the running model.
    name: str
    # The rest of the row, its wrapped lines joined.
    description: str
    # Whether the cursor is on it.
    selected: bool


def parse_model_selector(screen: str) -> list[DialogOption] | None:
    """Parse the ``/model`` selector's choices, or None if not on that screen."""
    lines = _model_selector_lines(screen)
    return None if lines is None else _parse_options(lines)


def _model_selector_lines(screen: str) -> list[str] | None:
    """The ``/model`` selector's lines from its title to its footer, or None if
    not on that screen."""
    screen = _strip_ansi(screen)
    if classify(screen) is not PaneScreen.MODEL_SELECTOR:
        return None
    # Scope to the active region and anchor to the bottom-most "Select model" so
    # the live popup's options win over any the transcript quoted above it.
    lines = _active_region(screen.splitlines())
    start = _last_index(lines, lambda line: _shows_any(line, _MODEL_TITLE)) or 0
    end = _first_index(lines, lambda line: _shows_any(line, _HINT_CANCEL), start)
    return lines[start:end]


def parse_model_rows(screen: str) -> list[ModelRow] | None:
    """The ``/model`` selector's rows, each split into its name and description,
    or None if not on that screen."""
    if (lines := _model_selector_lines(screen)) is None:
        return None
    rows: list[ModelRow] = []
    # The column the last row's name starts in, while its description may go on.
    column: int | None = None
    for line in lines:
        if match := _OPTION_RE.match(line):
            name, *description = re.split(r"\s{2,}", match.group(3))
            rows.append(
                ModelRow(
                    name=name.removesuffix("✔").strip(),
                    description=" ".join(description),
                    selected=match.group(1) is not None,
                )
            )
            column = match.start(3)
        elif column is not None and len(line) - len(line.lstrip()) > column:
            wrapped = f"{rows[-1].description} {line.strip()}"
            rows[-1] = rows[-1]._replace(description=wrapped)
        else:
            column = None
    return rows


def _region(screen: str) -> list[str]:
    """The bottom-most dialog or composer block of ``screen``, unstyled."""
    return _active_region(_strip_ansi(screen).splitlines())


def offers_session_only_pick(screen: str) -> bool:
    """Whether the ``/model`` selector can pick for this session alone."""
    return _Folded.of(_region(screen)).has_all(_HINT_SESSION_ONLY)


def shows_switch_confirm(screen: str) -> bool:
    """Whether the "Switch model?" confirmation of a ``/model`` pick is up."""
    # Another dialog, such as an approval, may quote these words.
    return classify(screen) is PaneScreen.OTHER and _Folded.of(_region(screen)).has_all(
        "Switch model?", _HINT_CONFIRM
    )


def switch_confirm_highlights_yes(screen: str) -> bool:
    """Whether Enter on the "Switch model?" confirmation would switch."""
    return any(
        option.selected and option.label.startswith("Yes,")
        for option in _parse_options(_region(screen))
    )


def shows_session_pick(screen: str, names: Iterable[str]) -> bool:
    """Whether the last ``/model`` above the composer reports that one of
    ``names`` was set for this session only."""
    lines = _plain_lines(screen)
    if (frame := _drawn_frame(lines)) is None:
        return False
    above = lines[: frame[0]]
    if (asked := _last_index(above, _MODEL_ECHO_RE.match)) is None:
        return False
    report = _Folded.of(above[asked + 1 :])
    return report.has_all("for this session only") and any(
        report.has_all(f"Set model to {name}") for name in names
    )


@dataclass(frozen=True)
class ModelDialog:
    """A safeguard dialog with its two choices, in Claude's words. The popup's
    free-text row is not one: Claude discards what is typed there."""

    # Its heading, without the popup's widget label.
    title: str
    # The prose above the choices, its wrapped rows joined.
    text: str
    # The first switches models; the second ends the turn and keeps the model.
    options: tuple[InteractionChoice, InteractionChoice]
    # Whether neither choice is highlighted: the popup's free-text row then
    # takes a digit as text. Holding only blanks, that row reads as no row.
    on_text_row: bool

    @property
    def identity(self) -> str:
        """A digest of what it asks, unchanged by the highlight, the free-text
        row or the pane's width."""
        parts = [
            self.title,
            self.text,
            *(f"{o.label}.{o.description or ''}" for o in self.options),
        ]
        return digest(_compact("\n".join(parts)))


def parse_model_dialog(screen: str) -> ModelDialog | None:
    """Parse a safeguard dialog, or None if the screen is not one."""
    return _read_model_dialog(_active_region(_plain_lines(screen)))


def _read_model_dialog(lines: list[str]) -> ModelDialog | None:
    """The safeguard dialog drawn below the lowest rule: its title, prose, two
    choices and footer.

    The popup is drawn by the widget AskUserQuestion uses, so its heading together
    with its own two choices tells it apart. Neither dialog is known by its prose,
    which the transcript repeats after a switch.
    """
    lines = [line.replace("\xa0", " ") for line in lines]
    if (top := _last_rule_index(lines)) is None:
        return None
    block = lines[top + 1 :]
    start = _first_index(block, str.strip)
    if start == len(block):
        return None
    match " ".join(block[start].split()):
        case "Ask · Model switch":
            popup = True
        case "Session paused":
            popup = False
        case _:
            return None
    block = block[start + 1 :]
    first = _first_index(block, _is_first_option)
    if first == len(block):
        return None
    rows, highlighted, footer = _read_dialog_rows(block[first:])
    if sum(1 for line in footer if line.strip()) > _MODEL_FOOTER_LINES:
        return None
    hints = _Folded.of(footer)
    if not hints.has_all(_HINT_CANCEL):
        return None
    if popup:
        if not (2 <= len(rows) <= 3):
            return None
        if not (hints.has_all(_HINT_SELECT) or hints.has_all(_HINT_SUBMIT)):
            return None
        title, wanted = "Model switch", ("Switch automatically", "Stay on ")
        # The third row is free text, and a person may have typed over it.
        options = [
            InteractionChoice(label=row[0], description=" ".join(row[1:]) or None)
            for row in rows[:2]
        ]
    else:
        if len(rows) != 2 or not hints.has_all(_HINT_CONFIRM):
            return None
        title, wanted = "Session paused", ("Switch to ", "Edit prompt and retry with ")
        options = [InteractionChoice(label=" ".join(row)) for row in rows]
    if not all(
        _compact(option.label).startswith(_compact(start_of))
        for option, start_of in zip(options, wanted, strict=True)
    ):
        return None
    return ModelDialog(
        title=title,
        text=_paragraphs(block[:first], columns(lines[top].rstrip())),
        options=(options[0], options[1]),
        on_text_row=highlighted is None or highlighted > len(options),
    )


def _is_first_option(line: str) -> bool:
    return (match := _OPTION_RE.match(line)) is not None and match.group(2) == "1"


def _is_clipped_model_popup(lines: list[str]) -> bool:
    """The safeguard popup on a pane too short to draw its title: a choice still
    shows with its description, under no rule. It reads as a question otherwise,
    whose dismissal would cancel the turn."""
    if any(map(_is_column0_rule, lines)):
        return False
    lines = [_SCROLL_MARK_RE.sub(r"\1", line) for line in lines]
    for row, below in zip(lines, lines[1:], strict=False):
        if (match := _OPTION_RE.match(row)) is None:
            continue
        label, detail = match.group(3), below.strip()
        if (label == "Switch automatically" and detail.startswith("Continue on ")) or (
            label.startswith("Stay on ") and detail.startswith("Stop here without")
        ):
            return _Folded.of(lines).has_all(_HINT_CANCEL)
    return False


def _read_dialog_rows(
    lines: list[str],
) -> tuple[list[list[str]], int | None, list[str]]:
    """Each numbered row's label and the indented lines under it, the number of
    the highlighted row, and the lines from the footer down."""
    rows: list[list[str]] = []
    highlighted: int | None = None
    for index, line in enumerate(lines):
        line = _SCROLL_MARK_RE.sub(r"\1", line)
        if not line.strip() or _HIDDEN_LINES_RE.match(line):
            continue
        if (match := _OPTION_RE.match(line)) and int(match.group(2)) == len(rows) + 1:
            rows.append([match.group(3)])
            if match.group(1):
                highlighted = len(rows)
        elif rows and line.startswith(_OPTION_DETAIL_INDENT):
            rows[-1].append(line.strip())
        else:
            return rows, highlighted, lines[index:]
    return rows, highlighted, []


def _paragraphs(lines: list[str], width: int) -> str:
    """A dialog's prose, its wrapped rows joined into paragraphs. A link wider
    than the pane is cut mid-way and joined without a space."""
    paragraphs: list[str] = []
    current = ""
    previous = ""
    for line in lines:
        text = unboxed(line).strip()
        if not text:
            if current:
                paragraphs.append(current)
            current = previous = ""
            continue
        cut_link = (
            bool(words := previous.split())
            and words[-1].startswith("http")
            and columns(previous.rstrip()) >= width - 2
        )
        current = f"{current}{'' if cut_link else ' '}{text}" if current else text
        previous = line
    if current:
        paragraphs.append(current)
    return "\n\n".join(paragraphs)
