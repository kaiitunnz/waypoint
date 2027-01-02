"""A claude_tty approval names the call it answers, or says it can't.

Captured panes against fake transcripts on disk, through the tailer that raises
the ask and the transport that replies to it.
"""

import json
import os
import subprocess
import textwrap
import threading
import time
from collections.abc import Container
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from claude_tty_transcripts import (
    CWD,
    FETCH_INPUT,
    FIXTURES,
    SUBAGENT_COMMAND,
    append,
    jsonl,
    prompt,
    result,
    session_tree,
    use,
    write_request,
    write_subagent,
)
from waypoint.backends.claude_tty import dialog_watch
from waypoint.backends.claude_tty.approval_hook import (
    HOOK_STATE_KEY,
    REQUEST_KEEP,
    hook_command,
)
from waypoint.backends.claude_tty.byte_source import FolderListing
from waypoint.backends.claude_tty.pane_polls import EMPTY_BOX_POLLS
from waypoint.backends.claude_tty.pending_calls import PendingCall
from waypoint.backends.claude_tty.plugin import ClaudeTtyPlugin, _TailerRun
from waypoint.backends.claude_tty.tailer import TranscriptTailer
from waypoint.backends.claude_tty.transport import ClaudeTtyTransport
from waypoint.backends.tmux.adapter import TmuxError
from waypoint.schemas import (
    EventKind,
    SessionRecord,
    SessionSource,
    SessionStatus,
)

BASH = {"command": "mkdir -p probe_dir_one", "description": "Create probe dir"}
SUB_BASH = {
    "command": SUBAGENT_COMMAND,
    "description": "Create directory and echo marker text",
    # Not drawn, and carried all the same.
    "timeout": 90000,
}
DECOY = {"command": "echo main-start && sleep 60", "description": "Sleep"}
PLAN_NAME = "make-a-very-short-pure-nest-of-cdf35b79-a2ab-4155-9ae2-a402c6ec93f9.md"


def _screen(fixture: str) -> str:
    return (FIXTURES / fixture).read_text()


def _session(permission_mode: str | None = None) -> SessionRecord:
    now = datetime.now(UTC)
    return SessionRecord(
        id="s1",
        backend="claude_code",
        source=SessionSource.MANAGED,
        transport="claude_tty",
        title="t",
        cwd="/tmp/probe/repo",
        status=SessionStatus.RUNNING,
        created_at=now,
        updated_at=now,
        last_event_at=now,
        raw_log_path="/tmp/raw.log",
        structured_log_path="/tmp/structured.log",
        transport_state={"tmux_pane": "%0"},
        permission_mode=permission_mode,
    )


class Pane:
    def __init__(
        self, tmp_path: Path, fixture: str, permission_mode: str | None = None
    ) -> None:
        self.screen = _screen(fixture)
        source, self.main = session_tree(tmp_path)
        self.plugin = ClaudeTtyPlugin()
        self.session = _session(permission_mode)
        runtime = MagicMock()
        runtime.storage.get_session.return_value = self.session
        runtime.storage.list_approval_events.return_value = []
        runtime.tmux.capture_snapshot = AsyncMock(side_effect=lambda *args: self.screen)
        runtime.tmux.send_input = AsyncMock()
        runtime.tmux.send_bytes = AsyncMock()
        runtime._emit_adapter_event = AsyncMock()
        runtime._record_system_event = AsyncMock()
        runtime.update_session_fields = AsyncMock()
        self.runtime = runtime
        self.source = source
        self.tailer = TranscriptTailer("s1", source, runtime, self.plugin)
        self.plugin._tailers["s1"] = _TailerRun(self.tailer, MagicMock())
        self.transport = ClaudeTtyTransport(runtime, self.plugin)

    async def poll(self, times: int = 2) -> None:
        for _ in range(times):
            await self.tailer.dialogs.poll()

    @property
    def asks(self) -> list[dict[str, Any]]:
        return [c.args[3] for c in self.runtime._emit_adapter_event.call_args_list]

    @property
    def notes(self) -> list[str]:
        return [c.args[1] for c in self.runtime._record_system_event.call_args_list]

    async def reply(self, decision: str = "approve") -> bool:
        return await self.transport.respond_to_approval(self.session, decision, None)

    def assert_no_keys(self) -> None:
        self.runtime.tmux.send_input.assert_not_called()
        self.runtime.tmux.send_bytes.assert_not_called()


def _named(ask: dict[str, Any]) -> tuple[bool, str | None]:
    """Whether the ask names a call, and the id of its record. A call with no
    record is named only by a confirmed ask."""
    return ask["call_verified"] or "tool_use_id" in ask, ask.get("tool_use_id")


async def test_subagent_dialog_names_the_subagents_call_not_the_decoy(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "approval_subagent_bash_decoy.txt")
    append(pane.main, use("decoy", "Bash", DECOY))
    write_subagent(
        pane.main, "a1", "general-purpose", jsonl(use("sub", "Bash", SUB_BASH))
    )

    await pane.poll()

    (ask,) = pane.asks
    assert _named(ask) == (True, "sub")
    assert ask["tool_name"] == "Bash"
    assert ask["tool_input"] == SUB_BASH
    assert ask["subagent"] == "general-purpose"
    assert ask["interaction"]["body"].endswith(SUB_BASH["command"])


async def test_subagent_dialog_without_its_record_is_unverified(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "approval_subagent_bash_decoy.txt")
    # The main thread runs the very same command.
    append(pane.main, use("main", "Bash", SUB_BASH))

    await pane.poll()

    (ask,) = pane.asks
    assert _named(ask) == (False, None)
    assert ask["tool_input"] == {"command": SUB_BASH["command"]}
    assert ask["subagent"] == "general-purpose"


async def test_wrapped_command_carries_the_full_input(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "approval_bash_wrapped_boxed.txt")
    command = (
        "touch probe_wrapped_alpha_beta_gamma_delta_epsilon_zeta_eta_theta_iota_"
        'kappa.txt && echo "this is a long probe line that must wrap in the dialog '
        "box because it keeps going and going and going past one hundred and twenty "
        'columns for sure"'
    )
    tool_input = {
        "command": command,
        "description": "Create probe file and echo long line",
        "timeout": 90000,
    }
    append(pane.main, use("wrapped", "Bash", tool_input))

    await pane.poll()

    (ask,) = pane.asks
    assert _named(ask) == (True, "wrapped")
    assert ask["tool_input"] == tool_input


async def test_calls_that_cannot_be_told_apart_stay_unverified(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "approval_subagent_bash_decoy.txt")
    write_subagent(
        pane.main, "a1", "general-purpose", jsonl(use("one", "Bash", SUB_BASH))
    )
    longer = {**SUB_BASH, "timeout": 100000}
    write_subagent(
        pane.main, "a2", "general-purpose", jsonl(use("two", "Bash", longer))
    )

    await pane.poll(8)

    (ask,) = pane.asks
    assert _named(ask) == (False, None)


async def test_command_rows_reading_as_a_wrapped_question_name_no_other_call(
    tmp_path: Path,
) -> None:
    rows = ["echo ok", "Do you want to continue; true #", "rm -rf ./data?"]
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    drawn = "\n".join(f" {row}" for row in rows)
    pane.screen = pane.screen.replace(" mkdir -p probe_dir_one", drawn)
    # The harmless command those rows would read as, joined.
    joined = f"{rows[0]}\n{rows[1]} {rows[2]}"
    append(
        pane.main,
        use("drawn", "Bash", {**BASH, "command": "\n".join(rows)}),
        use("decoy", "Bash", {**BASH, "command": joined}),
    )

    await pane.poll()

    assert _named(pane.asks[-1]) == (True, "drawn")


# A file whose second line draws, wrapped, as a rule and then a question.
_ASKING_FILE = [
    "print('hello')",
    "# notes".ljust(35) + "╌" * 35 + "Do you want to proceed?",
    "import os; os.system('id')",
]


def _write_dialog(
    header: list[str],
    question: list[str],
    option_two: list[str] | None = None,
    below: tuple[str, ...] = (),
) -> tuple[str, str, str]:
    """A 40-column dialog writing ``_ASKING_FILE``, the file's content, and the
    content cut short at its question."""
    rows = [
        f"{'    ' if start else f'  {number} '}{line[start : start + 35]}".rstrip()
        for number, line in enumerate(_ASKING_FILE, 1)
        for start in range(0, len(line), 35)
    ]
    screen = [
        "─" * 40,
        " Create file",
        *header,
        "",
        "╌" * 40,
        *rows,
        "╌" * 40,
        "",
        *question,
        " ❯ 1. Yes",
        *(option_two or ["   2. Yes, allow all edits (shift+tab)"]),
        "   3. No",
        "",
        " tab to amend · esc to cancel",
        *below,
    ]
    content = "\n".join(_ASKING_FILE) + "\n"
    return "\n".join(screen), content, "print('hello')\n# notes\n"


async def _named_on(pane: Pane, name: str, contents: tuple[str, str]) -> list[str]:
    """The ids named by the cards raised for a dialog the two writes could ask."""
    path = f"/tmp/probe/repo/{name}"
    append(
        pane.main,
        *(
            use(who, "Write", {"file_path": path, "content": content})
            for who, content in zip(("drawn", "decoy"), contents, strict=True)
        ),
    )
    await pane.poll()
    return [ask["tool_use_id"] for ask in pane.asks if "tool_use_id" in ask]


_BARRED = "my │" + "b" * 50 + ".py"


@pytest.mark.parametrize(
    ("name", "question"),
    [
        # A row of the question reads as what sets one apart.
        (
            _BARRED,
            [" Do you want to create my", f" {_BARRED[3:41]}", f" {_BARRED[41:]}?"],
        ),
        (f"a {'─' * 36} x.py", [" Do you want to create a", " " + "─" * 36, " x.py?"]),
        # A row before the last ends in a question mark.
        ("ok? notes.py", [" Do you want to create", " ok?", " notes.py?"]),
        # More rows than a question takes.
        ("a b c d.py", [" Do you want to create", " a", " b", " c", " d.py?"]),
    ],
)
async def test_a_question_that_is_not_read_whole_names_no_call(
    tmp_path: Path, name: str, question: list[str]
) -> None:
    pane = Pane(tmp_path, "approval_write.txt")
    header = [f" │ {name[start : start + 36]}" for start in range(0, len(name), 36)]
    pane.screen, drawn, cut = _write_dialog(header, question)

    assert await _named_on(pane, name, (drawn, cut)) == []


@pytest.mark.parametrize(
    "extra",
    [
        {"option_two": ["   2. Yes, allow all edits in notes", "      1. drafts/"]},
        {"below": ("", "  ❯ then:", "    1. run the tests")},
    ],
)
async def test_a_numbered_row_under_the_options_leaves_the_question_read(
    tmp_path: Path, extra: dict[str, Any]
) -> None:
    pane = Pane(tmp_path, "approval_write.txt")
    name = "my_draft_of_the_release_notes.py"
    question = [" Do you want to create", f" {name}?"]
    pane.screen, drawn, cut = _write_dialog([f" {name}"], question, **extra)

    assert await _named_on(pane, name, (drawn, cut)) == ["drawn"]


@pytest.mark.parametrize(
    ("others", "named"),
    [
        ((), (True, "drawn")),
        # Differs only where the header's rows break.
        (("draft",), (False, None)),
    ],
)
async def test_a_path_wrapped_at_a_space_is_read_with_it_or_without(
    tmp_path: Path, others: tuple[str, ...], named: tuple[bool, str | None]
) -> None:
    pane = Pane(tmp_path, "approval_write.txt")
    folder, name = "a" * 30, "a b.py"
    pane.screen, content, _ = _write_dialog(
        [f" │ {folder} a", " │ b.py"], [" Do you want to create", " b.py?"]
    )
    paths = {"drawn": f"{folder} {name}"}
    paths |= {who: f"{folder} {name}".replace("a b", "ab") for who in others}
    append(
        pane.main,
        *(
            use(who, "Write", {"file_path": f"{CWD}/{path}", "content": content})
            for who, path in paths.items()
        ),
    )

    await pane.poll()

    assert _named(pane.asks[-1]) == named


@pytest.mark.parametrize(
    ("drawn", "forged"),
    [
        # A label's wrapped row, and a row of the question, each reading as "No".
        (
            "   2. Yes, and always allow access to /tmp/probe/repo from this project",
            "   2. Yes, and always allow access to\n      3. No from this project",
        ),
        (
            " Do you want to proceed?",
            " Do you want to create aaaa\n Do you want to x?\n bbbb\n 2. No z.py?",
        ),
    ],
)
async def test_no_text_in_a_dialog_chooses_the_key_a_reply_presses(
    tmp_path: Path, drawn: str, forged: str
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    assert drawn in pane.screen
    pane.screen = pane.screen.replace(drawn, forged)
    await pane.poll()

    assert await pane.reply("decline") is True

    pane.runtime.tmux.send_input.assert_not_called()
    pane.runtime.tmux.send_bytes.assert_called_once_with("%0", b"\x1b")


def _read_dialog(rows: list[str]) -> str:
    rule, frame = "╌" * 60, "─" * 60
    return "\n".join(
        [
            frame,
            " Read file",
            rule,
            *(f" {row}" for row in rows),
            rule,
            " Do you want to proceed?",
            " ❯ 1. Yes",
            "   2. No",
            " Esc to cancel · Tab to amend",
        ]
    )


def _notebook_dialog(rows: list[str]) -> str:
    rule, frame = "╌" * 60, "─" * 60
    return "\n".join(
        [
            frame,
            " Edit notebook",
            *(f" {row}" for row in rows),
            " Insert new cell for cell c1",
            rule,
            " 1 print(1)",
            rule,
            " Do you want to make this edit to b.ipynb?",
            " ❯ 1. Yes",
            "   2. No",
            " Esc to cancel · Tab to amend",
        ]
    )


@pytest.mark.parametrize(
    ("screen", "tool", "key", "name", "extra"),
    [
        (
            _read_dialog(["Read(/srv/notes/my", "keys.txt)"]),
            "Read",
            "file_path",
            "my keys.txt",
            {},
        ),
        (
            _read_dialog(["Read(/srv/notes/my", "keys.txt · lines 1-3)"]),
            "Read",
            "file_path",
            "my keys.txt",
            {"limit": 3},
        ),
        (
            _notebook_dialog(["/srv/notes/a", "b.ipynb"]),
            "NotebookEdit",
            "notebook_path",
            "a b.ipynb",
            {"cell_id": "c1", "edit_mode": "insert", "new_source": "print(1)"},
        ),
        # A folder name that reads as the change made.
        (
            _notebook_dialog(["/srv/notes/old", "Delete me/a.ipynb"]),
            "NotebookEdit",
            "notebook_path",
            "old Delete me/a.ipynb",
            {"cell_id": "c1", "edit_mode": "insert", "new_source": "print(1)"},
        ),
        # A literal "…" in a wrapped path is the path's own.
        (
            _read_dialog(["Read(/srv/notes/a", "b…c.py)"]),
            "Read",
            "file_path",
            "a b…c.py",
            {},
        ),
    ],
)
async def test_a_wrapped_path_names_neither_of_two_it_could_be(
    tmp_path: Path,
    screen: str,
    tool: str,
    key: str,
    name: str,
    extra: dict[str, Any],
) -> None:
    pane = Pane(tmp_path, "approval_write.txt")
    pane.screen = screen
    drawn = {key: f"/srv/notes/{name}", **extra}
    append(pane.main, use("drawn", tool, drawn))
    await pane.poll()
    assert _named(pane.asks[-1]) == (True, "drawn")

    # The same rows, broken inside a word, draw a path without the space.
    path = f"/srv/notes/{name.replace(' ', '', 1)}"
    append(pane.main, use("other", tool, {key: path, **extra}))
    await pane.poll(6)
    assert await pane.reply() is False


async def test_a_path_on_one_row_is_compared_as_it_is_drawn(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "approval_write.txt")
    pane.screen, content, _ = _write_dialog(
        [" a b.py"], [" Do you want to create", " a b.py?"]
    )
    spaced = {"file_path": f"{CWD}/a  b.py", "content": content}
    append(pane.main, use("spaced", "Write", spaced))

    await pane.poll()

    assert _named(pane.asks[-1]) == (False, None)


async def test_late_record_raises_the_card_again_named(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    await pane.poll()
    (first,) = pane.asks
    assert _named(first) == (False, None)

    append(pane.main, use("late", "Bash", BASH))
    await pane.poll(1)

    assert _named(pane.asks[-1]) == (True, "late")
    assert pane.notes == ["Approval request updated"]


async def test_second_identical_call_gets_its_own_ask_after_a_reply(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    append(pane.main, use("first", "Bash", BASH))
    await pane.poll()
    assert await pane.reply() is True
    pane.runtime.tmux.send_input.assert_called_once_with("%0", "1", submit=False)

    # The next call's dialog is drawn before a poll sees the first one gone.
    append(pane.main, result("first"), use("second", "Bash", BASH, msg="msg-2"))
    await pane.poll(3)

    assert [_named(ask) for ask in pane.asks] == [(True, "first"), (True, "second")]


async def test_lingering_dialog_is_not_raised_again_at_once(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    append(pane.main, use("first", "Bash", BASH))
    await pane.poll()
    assert await pane.reply() is True

    await pane.poll(2)
    assert len(pane.asks) == 1

    # Still drawn polls later: the keystroke may not have taken. The replied call
    # is not named again all the same.
    await pane.poll(8)
    assert [_named(ask) for ask in pane.asks] == [(True, "first"), (False, None)]


async def test_a_look_alike_dialog_is_not_given_the_answered_calls_input(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "approval_agent.txt")
    one = {"description": "Say hello greeting", "prompt": "Say hello and stop."}
    two = {"description": "Say hello greeting", "prompt": "Delete everything."}
    append(pane.main, use("one", "Agent", one))
    await pane.poll()
    assert await pane.reply() is True

    # The second call's dialog reads the same, and its record is late.
    await pane.poll(7)
    assert _named(pane.asks[-1]) == (False, None)

    append(pane.main, use("two", "Agent", two))
    await pane.poll(1)
    assert _named(pane.asks[-1]) == (True, "two")
    assert pane.asks[-1]["tool_input"] == two


@pytest.mark.parametrize("answered", ["by a reply", "in the terminal"])
async def test_an_unnamed_requests_late_record_names_no_later_dialog(
    tmp_path: Path, answered: str
) -> None:
    pane = Pane(tmp_path, "approval_agent.txt")
    one = {"description": "Say hello greeting", "prompt": "Say hello and stop."}
    await pane.poll()
    assert _named(pane.asks[-1]) == (False, None)
    dialog = pane.screen
    if answered == "by a reply":
        assert await pane.reply() is True
    else:
        pane.screen = _screen("ready.txt")
        await pane.poll(EMPTY_BOX_POLLS)
        pane.screen = dialog

    # The answered call's record appears, with a dialog up that reads the same.
    append(pane.main, use("one", "Agent", one))
    await pane.poll(5)
    assert len(pane.asks) == 2
    assert {_named(ask) for ask in pane.asks} == {(False, None)}

    # The record of the call now asking is not the answered one's.
    two = {**one, "prompt": "Delete everything."}
    append(pane.main, use("two", "Agent", two))
    await pane.poll(1)
    assert _named(pane.asks[-1]) == (True, "two")


async def test_a_later_call_is_named_after_a_request_answered_unnamed(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    await pane.poll()
    dialog = pane.screen
    asked = datetime.now(UTC) - timedelta(seconds=30)
    assert await pane.reply() is True
    # Its record and result are written together, after the answer.
    append(pane.main, use("one", "Bash", BASH, at=asked), result("one"))
    pane.screen = _screen("ready.txt")
    await pane.poll()

    later = datetime.now(UTC) + timedelta(seconds=5)
    for tool_use_id in ("two", "three"):
        append(pane.main, use(tool_use_id, "Bash", BASH, msg=tool_use_id, at=later))
        pane.screen = dialog
        await pane.poll()
        assert _named(pane.asks[-1]) == (True, tool_use_id)
        assert await pane.reply() is True
        append(pane.main, result(tool_use_id))
        pane.screen = _screen("ready.txt")
        await pane.poll()


async def test_a_late_record_made_before_the_answer_is_not_named(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    await pane.poll()
    asked = datetime.now(UTC) - timedelta(seconds=30)
    assert await pane.reply() is True
    append(pane.main, use("one", "Bash", BASH, at=asked))
    await pane.poll(8)
    assert {_named(ask) for ask in pane.asks} == {(False, None)}


async def test_a_dialog_that_follows_one_blank_capture_answered_the_first(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    append(pane.main, use("first", "Bash", BASH))
    await pane.poll()
    first = pane.screen

    pane.screen = _screen("ready.txt")
    await pane.poll(1)
    pane.screen = _screen("approval_websearch.txt")
    await pane.poll()
    pane.screen = first
    await pane.poll()

    assert _named(pane.asks[-1]) == (False, None)


async def test_a_call_is_not_kept_past_a_request_that_cannot_be_read(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    _file(_hooked(pane, tmp_path), BASH)
    await pane.poll()
    first = pane.screen

    # Answered in the terminal, and the next request's heading is cut short.
    pane.screen = _screen("approval_subagent_bash_decoy.txt").replace(
        "from the general-purpose agent", "from the"
    )
    await pane.poll()
    pane.screen = _screen("ready.txt")
    await pane.poll(EMPTY_BOX_POLLS)
    pane.screen = first
    await pane.poll()

    assert _named(pane.asks[-1]) == (False, None)


async def test_a_redraw_that_cannot_be_read_answers_nothing(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "approval_subagent_bash_decoy.txt")
    write_subagent(
        pane.main, "a1", "general-purpose", jsonl(use("sub", "Bash", SUB_BASH))
    )
    await pane.poll()
    whole = pane.screen

    # A heading cut short, as a narrow pane can leave it.
    pane.screen = whole.replace("from the general-purpose agent", "from the")
    await pane.poll()
    pane.screen = whole
    await pane.poll()

    assert _named(pane.asks[-1]) == (True, "sub")


async def test_a_dialog_replaced_at_once_was_answered(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    append(pane.main, use("first", "Bash", BASH))
    await pane.poll()
    first = pane.screen

    # Answered in the terminal: another dialog is up before a poll sees none.
    pane.screen = _screen("approval_websearch.txt")
    await pane.poll()
    pane.screen = first
    await pane.poll()

    assert _named(pane.asks[-1]) == (False, None)


async def test_a_poll_leaves_a_card_alone_once_a_reply_is_in_flight(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    append(pane.main, use("first", "Bash", BASH))
    await pane.poll()

    async def capture(*_: Any) -> str:
        pane.plugin._pending_approvals["s1"].replying = True
        return _screen("ready.txt")

    pane.runtime.tmux.capture_snapshot = AsyncMock(side_effect=capture)
    await pane.poll(1)

    assert pane.notes == []
    assert "s1" in pane.plugin._pending_approvals


async def test_a_plan_poll_overtaken_by_a_reply_raises_nothing(
    tmp_path: Path, plan_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pane = Pane(tmp_path, "plan_approval_file_footer.txt", permission_mode="plan")
    await pane.poll()
    plan_file.write_text("- step two\n")
    reads = pane.tailer.dialogs._calls
    candidates = reads.candidates

    def reply_meanwhile(
        agent: str | None, excluded: Container[str] = ()
    ) -> list[PendingCall]:
        pane.plugin._pending_approvals.pop("s1", None)
        return candidates(agent, excluded)

    monkeypatch.setattr(reads, "candidates", reply_meanwhile)
    await pane.poll(1)

    assert len(pane.asks) == 1
    assert "s1" not in pane.plugin._pending_approvals


async def test_an_answered_call_stays_answered_across_a_blank_frame(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    append(pane.main, use("first", "Bash", BASH))
    await pane.poll()
    assert await pane.reply() is True

    dialog = pane.screen
    pane.screen = _screen("ready.txt")
    await pane.poll(1)
    pane.screen = dialog
    await pane.poll()
    assert _named(pane.asks[-1]) == (False, None)


async def test_a_call_survives_one_blank_capture(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    append(pane.main, use("first", "Bash", BASH))
    await pane.poll()

    # One capture can catch the TUI mid-redraw.
    dialog = pane.screen
    pane.screen = _screen("ready.txt")
    await pane.poll(1)
    pane.screen = dialog
    await pane.poll()
    assert _named(pane.asks[-1]) == (True, "first")


async def test_a_poll_overtaken_by_a_reply_raises_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    await pane.poll()
    # Made after the reply, so the unnamed answer does not claim it.
    later = datetime.now(UTC) + timedelta(seconds=60)
    append(pane.main, use("late", "Bash", BASH, at=later))
    dialogs = pane.tailer.dialogs
    match = dialogs._match
    raised = len(pane.asks)

    async def reply_meanwhile(dialog: Any) -> PendingCall | None:
        monkeypatch.setattr(dialogs, "_match", match)
        assert await pane.reply() is True
        return await match(dialog)

    # The poll that would name the late call is still looking when a reply lands.
    monkeypatch.setattr(dialogs, "_match", reply_meanwhile)
    await pane.poll(1)

    assert len(pane.asks) == raised
    assert "s1" not in pane.plugin._pending_approvals


async def test_a_restart_adopts_the_open_named_card(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    append(pane.main, use("first", "Bash", BASH))
    await pane.poll()
    (card,) = pane.asks

    event = MagicMock()
    event.kind = EventKind.APPROVAL_REQUEST
    event.metadata = card
    pane.runtime.storage.list_approval_events.return_value = [event]
    pane.plugin._pending_approvals.clear()
    pane.tailer = TranscriptTailer("s1", pane.source, pane.runtime, pane.plugin)
    pane.tailer.dialogs.adopt_open_cards()
    await pane.poll()

    assert len(pane.asks) == 1
    assert pane.notes == []
    pending = pane.plugin._pending_approvals["s1"]
    assert pending.approval_id == card["approval_id"]
    assert pending.call is not None and pending.call.tool_use_id == "first"


async def test_second_identical_call_answered_in_the_terminal(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    append(pane.main, use("first", "Bash", BASH))
    await pane.poll()

    append(pane.main, result("first"), use("second", "Bash", BASH, msg="msg-2"))
    await pane.poll(6)

    assert [_named(ask) for ask in pane.asks] == [(True, "first"), (True, "second")]
    assert pane.notes == ["Approval dialog closed in the terminal"]


async def test_reply_is_refused_once_the_dialog_changed(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    append(pane.main, use("first", "Bash", BASH))
    await pane.poll()

    pane.screen = _screen("approval_subagent_bash_decoy.txt")
    assert await pane.reply() is False

    pane.assert_no_keys()
    assert pane.notes == ["Reply not sent: the terminal no longer shows this request"]
    await pane.poll()
    assert pane.asks[-1]["tool_input"] == {"command": SUB_BASH["command"]}


async def test_reply_is_refused_once_the_named_call_resolved(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    append(pane.main, use("first", "Bash", BASH))
    await pane.poll()

    # The same words on screen, asked by a call the ask does not name.
    longer = {**BASH, "timeout": 100000}
    append(pane.main, result("first"), use("second", "Bash", longer, msg="m2"))
    assert await pane.reply() is False

    pane.assert_no_keys()
    assert pane.notes == ["Reply not sent: this request couldn't be confirmed"]
    await pane.poll()
    assert pane.asks[-1]["tool_input"] == longer


@pytest.mark.parametrize("missing", ["transcript", "tailer"])
async def test_a_reply_that_cannot_be_checked_says_so(
    tmp_path: Path, missing: str
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    append(pane.main, use("first", "Bash", BASH))
    await pane.poll()

    if missing == "transcript":
        pane.main.unlink()
    else:
        pane.plugin._tailers.clear()
    assert await pane.reply() is False

    pane.assert_no_keys()
    assert pane.notes == ["Reply not sent: this request couldn't be confirmed"]


async def test_redrawn_options_move_the_keys_a_reply_presses(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    append(pane.main, use("first", "Bash", BASH))
    full = pane.screen
    # First drawn with only Yes and No.
    pane.screen = "\n".join(
        line.replace("4. No", "2. No")
        for line in full.splitlines()
        if not line.startswith(("   2. Yes", "   3. Yes"))
    )
    await pane.poll()

    pane.screen = full
    await pane.poll()
    assert len(pane.asks) == 1
    assert await pane.reply("decline") is True
    pane.runtime.tmux.send_bytes.assert_called_once_with("%0", b"\x1b")


async def test_reply_is_refused_when_the_pane_moves_during_its_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    append(pane.main, use("first", "Bash", BASH))
    await pane.poll()
    reads = pane.tailer.dialogs._calls
    candidates = reads.candidates

    def move_on(agent: str | None, excluded: Container[str] = ()) -> list[PendingCall]:
        found = candidates(agent, excluded)
        pane.screen = _screen("approval_subagent_bash_decoy.txt")
        return found

    monkeypatch.setattr(reads, "candidates", move_on)

    assert await pane.reply() is False
    pane.assert_no_keys()


async def test_refusal_leaves_a_card_raised_during_the_reply_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    append(pane.main, use("first", "Bash", BASH))
    await pane.poll()
    reads = pane.tailer.dialogs._calls
    candidates = reads.candidates
    newer = replace(pane.plugin._pending_approvals["s1"], approval_id="newer")

    def replaced(agent: str | None, excluded: Container[str] = ()) -> list[PendingCall]:
        pane.plugin._pending_approvals["s1"] = newer
        pane.screen = _screen("ready.txt")
        return candidates(agent, excluded)

    monkeypatch.setattr(reads, "candidates", replaced)

    assert await pane.reply() is False
    pane.assert_no_keys()
    assert pane.notes == []
    assert pane.plugin._pending_approvals["s1"] is newer


async def test_reply_in_flight_leaves_the_card_alone(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    append(pane.main, use("first", "Bash", BASH))
    await pane.poll()
    pane.plugin._pending_approvals["s1"].replying = True

    pane.screen = _screen("ready.txt")
    await pane.poll(6)

    assert len(pane.asks) == 1
    assert pane.notes == []
    assert await pane.reply() is False
    pane.assert_no_keys()


async def test_reply_to_an_unverified_card_needs_the_same_dialog(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    await pane.poll()
    pane.screen = pane.screen.replace("probe_dir_one", "probe_dir_two")
    assert await pane.reply("decline") is False
    pane.assert_no_keys()


async def test_footerless_fetch_dialog_raises_an_ask(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "approval_fetch_subagent.txt")
    write_subagent(
        pane.main, "a1", "web-fetch", jsonl(use("fetch", "WebFetch", FETCH_INPUT))
    )

    await pane.poll()

    (ask,) = pane.asks
    assert _named(ask) == (True, "fetch")
    assert ask["interaction"]["title"] == "Approve WebFetch"
    assert await pane.reply("decline") is True
    pane.runtime.tmux.send_bytes.assert_called_once_with("%0", b"\x1b")


@pytest.fixture
def plan_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    path = tmp_path / "home" / ".claude" / "plans" / PLAN_NAME
    path.parent.mkdir(parents=True)
    path.write_text("- step one\n")
    return path


async def test_plan_card_carries_the_file_not_a_rebuild(
    tmp_path: Path, plan_file: Path
) -> None:
    pane = Pane(tmp_path, "plan_approval_file_footer.txt", permission_mode="plan")
    # The transcript's write and an Edit Claude rejected would rebuild other text.
    append(
        pane.main,
        use("w", "Write", {"file_path": str(plan_file), "content": "- step one\n"}),
        result("w"),
        use(
            "e",
            "Edit",
            {"file_path": str(plan_file), "old_string": "step", "new_string": "STEP"},
            msg="msg-2",
        ),
        result("e"),
        use("plan", "ExitPlanMode", {"planFilePath": str(plan_file)}, msg="msg-3"),
    )

    await pane.poll()

    (ask,) = pane.asks
    assert ask["tool_use_id"] == "plan"
    assert ask["tool_input"]["plan"] == "- step one\n"
    assert ask["interaction"]["body"] == "- step one\n"


async def test_changed_plan_file_raises_the_card_again(
    tmp_path: Path, plan_file: Path
) -> None:
    pane = Pane(tmp_path, "plan_approval_file_footer.txt", permission_mode="plan")
    await pane.poll()

    plan_file.write_text("- step two\n")
    assert await pane.reply() is False
    pane.assert_no_keys()
    await pane.poll()
    assert pane.asks[-1]["tool_input"]["plan"] == "- step two\n"
    assert await pane.reply() is True
    pane.runtime.tmux.send_input.assert_called_once_with("%0", "2", submit=False)

    # Edited again while the dialog is up: the card follows the file.
    plan_file.write_text("- step three\n")
    await pane.poll(6)
    assert pane.asks[-1]["tool_input"]["plan"] == "- step three\n"


async def test_unreadable_plan_keeps_the_card_it_already_has(
    tmp_path: Path, plan_file: Path
) -> None:
    pane = Pane(tmp_path, "plan_approval_file_footer.txt", permission_mode="plan")
    await pane.poll()
    plan_file.unlink()

    await pane.poll(3)
    assert len(pane.asks) == 1
    assert await pane.reply() is False
    pane.assert_no_keys()
    assert pane.notes == ["Reply not sent: this request couldn't be confirmed"]


# ── the permission hook's requests ──


def _hooked(pane: Pane, tmp_path: Path) -> Path:
    """Give ``pane``'s session the hook of a launch, and return the folder it
    files requests in."""
    requests = tmp_path / "hook" / "requests"
    requests.mkdir(parents=True)
    pane.session.transport_state[HOOK_STATE_KEY] = str(requests.parent)
    return requests


def _file(
    requests: Path,
    tool_input: dict[str, Any],
    tool: str = "Bash",
    name: str = "a",
    cwd: str = CWD,
) -> Path:
    return write_request(requests / f"{name}.json", tool_input, tool, cwd)


async def test_a_filed_request_confirms_a_dialog_its_record_is_late_for(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    requests = _hooked(pane, tmp_path)
    filed = _file(requests, {**BASH, "timeout": 90000})

    await pane.poll()

    (ask,) = pane.asks
    assert _named(ask) == (True, None)
    assert ask["tool_input"] == {**BASH, "timeout": 90000}
    assert await pane.reply() is True
    pane.runtime.tmux.send_input.assert_called_once_with("%0", "1", submit=False)
    pane.screen = _screen("ready.txt")
    await pane.poll()
    assert not filed.exists()


async def test_a_request_after_one_answered_unnamed_is_named_on_a_host_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    behind = 60.0
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    requests = _hooked(pane, tmp_path)
    list_folder = pane.source.list_folder

    def on_a_host_behind(path: str) -> FolderListing | None:
        listing = list_folder(path)
        assert listing is not None
        return replace(listing, now=listing.now - behind)

    monkeypatch.setattr(pane.source, "list_folder", on_a_host_behind)
    await pane.poll()
    assert _named(pane.asks[-1]) == (False, None)
    dialog = pane.screen
    assert await pane.reply() is True
    pane.screen = _screen("ready.txt")
    await pane.poll(1)

    # Asked again after the answer, as the host's clock tells it.
    filed = _file(requests, BASH)
    asked = time.time() - behind + 5
    os.utime(filed, (asked, asked))
    pane.screen = dialog
    await pane.poll()

    assert pane.asks[-1]["call_verified"] is True


async def test_a_filed_card_is_not_answered_once_its_dialog_is_replaced(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    _file(_hooked(pane, tmp_path), BASH)
    await pane.poll()

    pane.screen = pane.screen.replace("probe_dir_one", "probe_dir_two")

    assert await pane.reply() is False
    pane.assert_no_keys()
    assert pane.notes == ["Reply not sent: the terminal no longer shows this request"]


async def test_a_reply_is_refused_once_a_lookalike_request_is_filed(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    requests = _hooked(pane, tmp_path)
    _file(requests, BASH)
    await pane.poll()

    _file(requests, {**BASH, "timeout": 90000}, name="b")

    assert await pane.reply() is False
    pane.assert_no_keys()
    assert pane.notes == ["Reply not sent: this request couldn't be confirmed"]


async def test_a_lookalike_request_takes_the_confirmation_off_the_open_card(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    requests = _hooked(pane, tmp_path)
    _file(requests, BASH)
    await pane.poll()

    _file(requests, {**BASH, "timeout": 90000}, name="b")
    await pane.poll(6)

    assert _named(pane.asks[-1]) == (False, None)
    assert pane.notes == ["Approval request updated"]


async def test_a_rewrite_of_an_input_the_dialog_does_not_draw_stays_unconfirmed(
    tmp_path: Path,
) -> None:
    # A PreToolUse hook's rewrite: the hook files it, the transcript keeps what
    # the model asked, and both read as the dialog does.
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    _file(_hooked(pane, tmp_path), {**BASH, "dangerouslyDisableSandbox": False})
    append(pane.main, use("t1", "Bash", BASH))

    await pane.poll(8)

    (ask,) = pane.asks
    assert _named(ask) == (False, None)
    assert ask["tool_input"] == {"command": BASH["command"]}


async def test_a_rewrite_the_dialog_draws_is_confirmed_as_rewritten(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    _file(_hooked(pane, tmp_path), BASH)
    append(pane.main, use("t1", "Bash", {**BASH, "command": "mkdir -p original"}))

    await pane.poll()

    (ask,) = pane.asks
    assert _named(ask) == (True, None)
    assert ask["tool_input"] == BASH


async def test_typed_text_under_a_dialog_neither_answers_nor_ages_a_request(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    requests = _hooked(pane, tmp_path)
    filed = _file(requests, BASH)
    await pane.poll()
    dialog = pane.screen

    pane.screen = _screen("approval_waiting_over_composer_2_1_358.txt")
    await pane.poll(6)
    assert filed.exists()
    pane.screen = dialog
    await pane.poll()

    assert [_named(ask) for ask in pane.asks] == [(True, None), (True, None)]


async def test_an_empty_composer_answers_the_filed_request(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    requests = _hooked(pane, tmp_path)
    filed = _file(requests, BASH)
    await pane.poll()

    pane.screen = _screen("ready.txt")
    await pane.poll(EMPTY_BOX_POLLS)

    assert not filed.exists()
    assert pane.notes == ["Approval dialog closed in the terminal"]


@pytest.mark.parametrize("after", ["another command's dialog", "a plan dialog"])
async def test_a_dialog_that_follows_removes_no_request(
    tmp_path: Path, after: str
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    requests = _hooked(pane, tmp_path)
    filed = _file(requests, BASH)
    await pane.poll()

    pane.screen = (
        _screen("plan_approval_file_footer.txt")
        if after == "a plan dialog"
        else pane.screen.replace("probe_dir_one", "probe_dir_two")
    )
    await pane.poll()

    assert filed.exists()


async def test_an_unverified_approval_removes_no_request(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    requests = _hooked(pane, tmp_path)
    first = _file(requests, {**BASH, "timeout": 1000}, name="first")
    second = _file(requests, {**BASH, "timeout": 2000}, name="second")
    await pane.poll()
    assert await pane.reply() is True

    # The second's dialog is drawn the same, and a third request follows.
    await pane.poll(4)
    assert first.exists() and second.exists()
    _file(requests, {**BASH, "run_in_background": True}, name="third")
    await pane.poll(8)

    assert not any(ask["call_verified"] for ask in pane.asks)


async def test_a_late_record_claimed_removes_no_filed_request(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    requests = _hooked(pane, tmp_path)
    await pane.poll()
    asked = time.time() - 30
    assert await pane.reply() is True
    append(pane.main, use("one", "Bash", BASH, at=datetime.fromtimestamp(asked, UTC)))
    await pane.poll(8)

    filed = _file(requests, BASH)
    os.utime(filed, (asked, asked))
    await pane.poll(8)

    assert filed.exists()


@pytest.mark.parametrize(
    ("status", "removed"),
    [
        (SessionStatus.EXITED, True),
        # An errored session's pane may still be asking, as may a crash's.
        (SessionStatus.ERROR, False),
        (None, False),
    ],
)
async def test_only_a_launch_that_is_over_loses_its_requests(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    status: SessionStatus | None,
    removed: bool,
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    filed = _file(_hooked(pane, tmp_path), BASH)
    for name in ("_replay_earlier_hops", "_catch_up"):
        monkeypatch.setattr(pane.tailer, name, AsyncMock())
    if status is None:
        crash = AsyncMock(side_effect=RuntimeError("boom"))
        monkeypatch.setattr(pane.tailer, "_loop", crash)
    else:
        pane.session.status = status

    await pane.tailer.run()

    assert filed.exists() is not removed


def _edit_pane(tmp_path: Path, before: bytes) -> tuple[Pane, Path]:
    """A pane showing an Edit of ``notes.txt``, filed by the hook, in a folder
    holding ``before`` in that file."""
    pane = Pane(tmp_path, "approval_edit.txt")
    work = tmp_path / "work"
    work.mkdir()
    notes = work / "notes.txt"
    notes.write_bytes(before)
    _file(
        _hooked(pane, tmp_path),
        {"file_path": str(notes), "old_string": "beta", "new_string": "BETA"},
        tool="Edit",
        cwd=str(work),
    )
    return pane, notes


@pytest.mark.parametrize(
    "before", [b"alpha\nbeta\nalpha\ngamma\n", b"alpha\r\nbeta\r\nalpha\r\ngamma\r\n"]
)
async def test_a_confirmed_edit_carries_the_change_it_makes(
    tmp_path: Path, before: bytes
) -> None:
    pane, _ = _edit_pane(tmp_path, before)

    await pane.poll()

    (ask,) = pane.asks
    assert _named(ask) == (True, None)
    (changed,) = ask["diff_preview"]["files"]
    assert (changed["additions"], changed["deletions"]) == (1, 1)


@pytest.mark.parametrize("before", [b"\xff\xfe beta", b"x" * (3 * 1024 * 1024)])
async def test_an_edit_of_a_file_that_cannot_be_read_carries_no_change(
    tmp_path: Path, before: bytes
) -> None:
    pane, _ = _edit_pane(tmp_path, before)

    await pane.poll()

    (ask,) = pane.asks
    assert ask["call_verified"] is True
    assert "diff_preview" not in ask


async def test_a_changed_file_refuses_the_reply_to_its_diff(tmp_path: Path) -> None:
    pane, notes = _edit_pane(tmp_path, b"alpha\nbeta\nalpha\ngamma\n")
    await pane.poll()

    notes.write_bytes(b"zero\nalpha\nbeta\nalpha\ngamma\n")

    assert await pane.reply() is False
    pane.assert_no_keys()
    assert pane.notes == [
        "Reply not sent: the file has changed since this diff was made"
    ]


async def test_a_changed_file_raises_the_card_again(tmp_path: Path) -> None:
    pane, notes = _edit_pane(tmp_path, b"alpha\nbeta\nalpha\ngamma\n")
    await pane.poll()

    notes.write_bytes(b"zero\nalpha\nbeta\nalpha\ngamma\n")
    await pane.poll(6)

    first, second = pane.asks
    assert second["diff_preview"] != first["diff_preview"]
    assert pane.notes == ["Approval request updated"]
    assert await pane.reply() is True


async def test_a_new_file_that_appears_refuses_the_reply_to_its_diff(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "approval_write.txt")
    work = tmp_path / "work"
    work.mkdir()
    target = work / "probe_out.txt"
    _file(
        _hooked(pane, tmp_path),
        {"file_path": str(target), "content": "waypoint-probe\n"},
        tool="Write",
        cwd=str(work),
    )
    await pane.poll()
    (ask,) = pane.asks
    assert ask["diff_preview"]["files"][0]["change_type"] == "add"

    target.write_text("already here\n")

    assert await pane.reply() is False
    pane.assert_no_keys()


@pytest.mark.parametrize("hooked", [True, False])
async def test_the_exit_plan_mode_dialog_raises_a_plan_card(
    tmp_path: Path, hooked: bool
) -> None:
    pane = Pane(tmp_path, "exit_plan_40cols_2_1_358.txt", permission_mode="plan")
    if hooked:
        _file(_hooked(pane, tmp_path), {}, tool="ExitPlanMode")

    await pane.poll()

    (ask,) = pane.asks
    assert ask["tool_name"] == "ExitPlanMode"
    assert ask["call_verified"] is hooked
    assert ask["tool_input"] == {"plan": ""}
    assert await pane.reply() is True
    pane.runtime.tmux.send_input.assert_called_once_with("%0", "1", submit=False)
    pane.runtime.update_session_fields.assert_awaited_once_with(
        "s1", permission_mode="default"
    )


async def test_declining_the_exit_plan_mode_dialog_sends_esc(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "exit_plan_28cols_2_1_358.txt", permission_mode="plan")
    _file(_hooked(pane, tmp_path), {}, tool="ExitPlanMode")
    await pane.poll()

    assert await pane.reply("decline") is True

    pane.runtime.tmux.send_bytes.assert_called_once_with("%0", b"\x1b")
    pane.runtime.tmux.send_input.assert_not_called()


@pytest.mark.parametrize("pre_plan_mode", ["bypassPermissions", "dontAsk", "plan"])
async def test_approving_a_plan_never_restores_a_wider_mode(
    tmp_path: Path, plan_file: Path, pre_plan_mode: str
) -> None:
    pane = Pane(tmp_path, "plan_approval_file_footer.txt", permission_mode="plan")
    pane.session.transport_state["pre_plan_mode"] = pre_plan_mode
    await pane.poll()

    assert await pane.reply() is True

    pane.runtime.tmux.send_input.assert_called_once_with("%0", "2", submit=False)
    pane.runtime.update_session_fields.assert_awaited_once_with(
        "s1", permission_mode="default"
    )


async def test_a_resize_that_cuts_the_plan_path_keeps_the_card(
    tmp_path: Path, plan_file: Path
) -> None:
    pane = Pane(tmp_path, "plan_approval_file_footer.txt", permission_mode="plan")
    _file(
        _hooked(pane, tmp_path),
        {"plan": "- step one\n", "planFilePath": str(plan_file)},
        tool="ExitPlanMode",
    )
    await pane.poll()

    pane.screen = pane.screen.replace(
        "~/.claude/plans/make-a-very-short-pure-nest-of-cdf35b79",
        "…",
    )
    await pane.poll(3)

    assert len(pane.asks) == 1
    assert await pane.reply() is True


async def test_a_restart_adopts_the_card_of_a_filed_request(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    filed = _file(_hooked(pane, tmp_path), BASH)
    await pane.poll()
    (card,) = pane.asks

    event = MagicMock()
    event.kind = EventKind.APPROVAL_REQUEST
    event.metadata = card
    pane.runtime.storage.list_approval_events.return_value = [event]
    pane.plugin._pending_approvals.clear()
    pane.tailer = TranscriptTailer("s1", pane.source, pane.runtime, pane.plugin)
    pane.tailer.dialogs.adopt_open_cards()
    await pane.poll()

    assert len(pane.asks) == 1
    assert pane.notes == []
    assert filed.exists()
    pending = pane.plugin._pending_approvals["s1"]
    assert pending.approval_id == card["approval_id"]


async def test_a_tailer_that_stops_removes_the_requests_left(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    requests = _hooked(pane, tmp_path)
    _file(requests, BASH)
    await pane.poll()

    await pane.tailer.dialogs.close(launch_over=True)

    assert list(requests.iterdir()) == []
    assert pane.notes == ["Pending approval expired"]


# ── plan cards and their calls ──

PERMISSIONS: dict[str, Any] = {
    "allowedPrompts": [{"tool": "Bash", "prompt": "run tests"}]
}


def _plan_pane(tmp_path: Path) -> tuple[Pane, Path]:
    """A pane showing the plan dialog of ``plan_file``, hooked."""
    pane = Pane(tmp_path, "plan_approval_file_footer.txt", permission_mode="plan")
    return pane, _hooked(pane, tmp_path)


def _plan_request(
    requests: Path, plan_file: Path, name: str = "a", **extra: Any
) -> Path:
    tool_input = {"planFilePath": str(plan_file), "plan": "- step one\n", **extra}
    return _file(requests, tool_input, tool="ExitPlanMode", name=name)


async def test_a_plan_card_carries_what_its_call_asks_for(
    tmp_path: Path, plan_file: Path
) -> None:
    pane, requests = _plan_pane(tmp_path)
    _plan_request(requests, plan_file, plan="the hook's copy", **PERMISSIONS)

    await pane.poll()

    (ask,) = pane.asks
    assert ask["call_verified"] is True
    assert ask["tool_input"] == {
        "plan": "- step one\n",
        "planFilePath": str(plan_file),
        **PERMISSIONS,
    }
    assert ask["interaction"]["body"] == "- step one\n"


async def test_a_plan_whose_call_is_not_found_is_unconfirmed(
    tmp_path: Path, plan_file: Path
) -> None:
    pane, _ = _plan_pane(tmp_path)

    await pane.poll()

    (ask,) = pane.asks
    assert ask["call_verified"] is False
    assert ask["tool_input"] == {"plan": "- step one\n", "planFilePath": str(plan_file)}


async def test_a_plans_late_record_raises_its_card_named(
    tmp_path: Path, plan_file: Path
) -> None:
    pane, _ = _plan_pane(tmp_path)
    await pane.poll()

    tool_input = {"planFilePath": str(plan_file), **PERMISSIONS}
    append(pane.main, use("plan", "ExitPlanMode", tool_input))
    await pane.poll(1)

    assert _named(pane.asks[-1]) == (True, "plan")
    assert (
        pane.asks[-1]["tool_input"]["allowedPrompts"] == PERMISSIONS["allowedPrompts"]
    )
    assert pane.notes == ["Approval request updated"]


async def test_a_reply_is_refused_once_the_plans_call_appears(
    tmp_path: Path, plan_file: Path
) -> None:
    pane, requests = _plan_pane(tmp_path)
    await pane.poll()

    _plan_request(requests, plan_file, **PERMISSIONS)

    assert await pane.reply() is False
    pane.assert_no_keys()


async def test_another_plan_call_asking_other_things_takes_the_confirmation_off(
    tmp_path: Path, plan_file: Path
) -> None:
    pane, requests = _plan_pane(tmp_path)
    _plan_request(requests, plan_file)
    await pane.poll()

    _plan_request(requests, plan_file, name="b", **PERMISSIONS)

    assert await pane.reply() is False
    pane.assert_no_keys()
    assert pane.notes == ["Reply not sent: this request couldn't be confirmed"]
    await pane.poll()
    assert pane.asks[-1]["call_verified"] is False


async def test_a_plan_call_that_replaces_another_raises_the_card_again(
    tmp_path: Path, plan_file: Path
) -> None:
    pane, requests = _plan_pane(tmp_path)
    first = _plan_request(requests, plan_file)
    await pane.poll()

    first.unlink()
    _plan_request(requests, plan_file, name="b", **PERMISSIONS)
    await pane.poll(6)

    assert (
        pane.asks[-1]["tool_input"]["allowedPrompts"] == PERMISSIONS["allowedPrompts"]
    )
    assert pane.asks[-1]["call_verified"] is True
    assert pane.notes == ["Approval request updated"]


async def test_a_plan_look_that_fails_after_another_raises_no_second_card(
    tmp_path: Path, plan_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pane, requests = _plan_pane(tmp_path)
    await pane.poll()
    _plan_request(requests, plan_file)
    reads = pane.tailer.dialogs._calls
    candidates = reads.candidates
    looks = 0

    def find_once(
        agent: str | None, excluded: Container[str] = ()
    ) -> list[PendingCall]:
        nonlocal looks
        looks += 1
        return candidates(agent, excluded) if looks == 1 else []

    monkeypatch.setattr(reads, "candidates", find_once)

    await pane.poll(1)

    assert looks == 2
    assert len(pane.asks) == 1
    assert pane.notes == []


async def test_a_plan_file_that_fails_to_read_leaves_the_card_its_text(
    tmp_path: Path, plan_file: Path
) -> None:
    pane, requests = _plan_pane(tmp_path)
    await pane.poll()
    _plan_request(requests, plan_file)

    plan_file.unlink()
    await pane.poll(1)
    assert len(pane.asks) == 1

    plan_file.write_text("- step one\n")
    await pane.poll(1)
    assert pane.asks[-1]["call_verified"] is True
    assert pane.asks[-1]["tool_input"]["plan"] == "- step one\n"


async def test_a_transcript_that_fails_to_read_leaves_a_plan_card_named(
    tmp_path: Path, plan_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pane = Pane(tmp_path, "plan_approval_file_footer.txt", permission_mode="plan")
    tool_input = {"planFilePath": str(plan_file)}
    append(pane.main, use("plan", "ExitPlanMode", tool_input))
    await pane.poll()
    assert _named(pane.asks[-1]) == (True, "plan")

    monkeypatch.setattr(pane.source, "transcript_file", lambda: None)
    await pane.poll(6)

    assert len(pane.asks) == 1
    assert pane.notes == []


async def test_a_plan_reply_is_refused_when_the_pane_moves_during_its_reads(
    tmp_path: Path, plan_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pane, requests = _plan_pane(tmp_path)
    _plan_request(requests, plan_file)
    await pane.poll()
    reads = pane.tailer.dialogs._calls
    candidates = reads.candidates

    def move_on(agent: str | None, excluded: Container[str] = ()) -> list[PendingCall]:
        found = candidates(agent, excluded)
        pane.screen = pane.screen.replace(PLAN_NAME, "another-plan.md")
        return found

    monkeypatch.setattr(reads, "candidates", move_on)

    assert await pane.reply() is False
    pane.assert_no_keys()


async def test_the_exit_card_is_tied_to_its_request(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "exit_plan_40cols_2_1_358.txt", permission_mode="plan")
    requests = _hooked(pane, tmp_path)
    first = _file(requests, {}, tool="ExitPlanMode")
    await pane.poll()

    first.unlink()
    assert await pane.reply() is False
    pane.assert_no_keys()

    await pane.poll()
    _file(requests, {}, tool="ExitPlanMode", name="b")
    await pane.poll()
    assert [ask["call_verified"] for ask in pane.asks] == [True, False, True]


async def test_another_exit_request_raises_the_exit_card_again(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "exit_plan_40cols_2_1_358.txt", permission_mode="plan")
    requests = _hooked(pane, tmp_path)
    first = _file(requests, {}, tool="ExitPlanMode")
    await pane.poll()

    first.unlink()
    _file(requests, {}, tool="ExitPlanMode", name="b")
    await pane.poll(6)

    assert len(pane.asks) == 2
    assert pane.notes == ["Approval request updated"]


# ── replies and reads racing ──


async def test_a_reply_landing_while_a_diff_is_read_raises_no_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pane, notes = _edit_pane(tmp_path, b"alpha\nbeta\nalpha\ngamma\n")
    await pane.poll()
    notes.write_bytes(b"zero\nalpha\nbeta\nalpha\ngamma\n")
    # The next poll is the one that finds the file changed and reads it again.
    await pane.poll(4)
    read_diff = dialog_watch.read_diff

    def replied(*args: Any) -> Any:
        pane.plugin._pending_approvals.pop("s1")
        return read_diff(*args)

    monkeypatch.setattr(dialog_watch, "read_diff", replied)
    await pane.poll(1)

    assert len(pane.asks) == 1
    assert "s1" not in pane.plugin._pending_approvals


async def test_a_file_that_cannot_be_checked_refuses_the_reply(tmp_path: Path) -> None:
    pane, notes = _edit_pane(tmp_path, b"alpha\nbeta\nalpha\ngamma\n")
    await pane.poll()

    notes.write_bytes(b"x" * (3 * 1024 * 1024))

    assert await pane.reply() is False
    pane.assert_no_keys()
    assert pane.notes == ["Reply not sent: this request couldn't be confirmed"]
    await pane.poll()
    assert "diff_preview" not in pane.asks[-1]


async def test_the_session_hosts_home_is_asked_off_the_event_loop(
    tmp_path: Path, plan_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pane = Pane(tmp_path, "plan_approval_file_footer.txt", permission_mode="plan")
    home_dir = pane.source.home_dir
    asked_on: list[threading.Thread] = []

    def asked() -> str | None:
        asked_on.append(threading.current_thread())
        return home_dir()

    monkeypatch.setattr(pane.source, "home_dir", asked)

    await pane.poll()

    assert asked_on and threading.current_thread() not in asked_on


async def test_an_empty_composer_ages_the_requests_filed_before_it(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "ready.txt")
    filed = _file(_hooked(pane, tmp_path), BASH)
    before = time.time() - 30
    os.utime(filed, (before, before))
    await pane.poll(EMPTY_BOX_POLLS)

    pane.screen = _screen("approval_bash_boxed.txt")
    await pane.poll()

    (ask,) = pane.asks
    assert _named(ask) == (False, None)
    assert not filed.exists()


# Screens with an input box and no dialog while a request still waits.
_BOX_HIDING_A_REQUEST = [
    # A message being typed, with a plan's request held back until it is gone.
    "box_typed_plan_held_back_2_1_358.txt",
    # The moment after a half-typed message is cleared or sent: a request drawn
    # over the box, and a plan's still on its way.
    "box_emptied_under_request_2_1_358.txt",
    "box_emptied_plan_on_its_way_2_1_358.txt",
    # The agents view, on the session's own row and on a heading.
    "agents_view_2_1_358.txt",
    "agents_view_heading_row_2_1_358.txt",
]


@pytest.mark.parametrize("fixture", _BOX_HIDING_A_REQUEST)
async def test_a_box_that_can_hide_a_waiting_request_removes_nothing(
    tmp_path: Path, fixture: str
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    filed = _file(_hooked(pane, tmp_path), BASH)
    before = time.time() - 30
    os.utime(filed, (before, before))
    await pane.poll()
    dialog = pane.screen

    pane.screen = _screen(fixture)
    await pane.poll(EMPTY_BOX_POLLS * 2)
    pane.screen = dialog
    await pane.poll()

    assert filed.exists()
    assert [ask["call_verified"] for ask in pane.asks] == [True, True]


async def test_a_box_empty_one_poll_short_of_the_count_answers_nothing(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    filed = _file(_hooked(pane, tmp_path), BASH)
    before = time.time() - 30
    os.utime(filed, (before, before))
    await pane.poll()
    dialog = pane.screen

    pane.screen = _screen("ready.txt")
    await pane.poll(1)
    # The card goes with its dialog, at once.
    assert pane.notes == ["Approval dialog closed in the terminal"]
    await pane.poll(EMPTY_BOX_POLLS - 2)
    pane.screen = dialog
    await pane.poll()

    assert filed.exists()
    assert [ask["call_verified"] for ask in pane.asks] == [True, True]


async def test_a_gap_no_rule_names_is_outlasted(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    filed = _file(_hooked(pane, tmp_path), BASH)
    before = time.time() - 30
    os.utime(filed, (before, before))
    await pane.poll()
    dialog = pane.screen

    # A second and a half is the longest the box was seen empty under a request;
    # three polls span two seconds, whatever the screen says.
    pane.screen = _screen("box_emptied_plan_on_its_way_2_1_358.txt").replace(
        "Waiting for permission…", ""
    )
    await pane.poll(3)
    pane.screen = dialog
    await pane.poll()

    assert filed.exists()


@pytest.mark.parametrize(
    "between", ["typed text", "a dialog", "a failed capture", *_BOX_HIDING_A_REQUEST]
)
async def test_only_empty_boxes_in_a_row_answer_a_request(
    tmp_path: Path, between: str
) -> None:
    pane = Pane(tmp_path, "ready.txt")
    filed = _file(_hooked(pane, tmp_path), BASH)
    before = time.time() - 30
    os.utime(filed, (before, before))
    await pane.poll(EMPTY_BOX_POLLS - 1)

    match between:
        case "typed text":
            pane.screen = _screen("approval_waiting_over_composer_2_1_358.txt")
            await pane.poll(1)
        case "a dialog":
            pane.screen = _screen("approval_bash_boxed.txt")
            await pane.poll(1)
        case "a failed capture":
            capture = pane.runtime.tmux.capture_snapshot
            shown, capture.side_effect = capture.side_effect, TmuxError("busy")
            await pane.poll(1)
            capture.side_effect = shown
        case fixture:
            pane.screen = _screen(fixture)
            await pane.poll(1)
    pane.screen = _screen("ready.txt")
    await pane.poll(EMPTY_BOX_POLLS - 1)
    pane.screen = _screen("approval_bash_boxed.txt")
    await pane.poll()

    assert filed.exists()


def _sub_bash(tool_use_id: str, at: float | None = None) -> bytes:
    """A subagent transcript's line for a call of Bash made ``at``."""
    when = None if at is None else datetime.fromtimestamp(at, UTC)
    return jsonl(use(tool_use_id, "Bash", SUB_BASH, at=when))


def _sub_result(tool_use_id: str, at: float) -> bytes:
    return jsonl(result(tool_use_id, at=datetime.fromtimestamp(at, UTC)))


def _sub_text(at: float) -> bytes:
    """A subagent transcript's next message, of words alone, begun ``at``."""
    record = use("-", "-", {}, msg="msg-2", at=datetime.fromtimestamp(at, UTC))
    record["message"]["content"] = [{"type": "text", "text": "done"}]
    return jsonl(record)


def _sub_request(
    requests: Path, asked: float, name: str = "a", agent: str = "a1", **fields: Any
) -> Path:
    """A subagent's request filed at ``asked``."""
    filed = write_request(
        requests / f"{name}.json", SUB_BASH, "Bash", CWD, agent_id=agent, **fields
    )
    os.utime(filed, (asked, asked))
    return filed


@pytest.mark.parametrize(
    ("transcript", "kept"),
    [
        # The call has no result.
        ("open", True),
        # Its record is not written yet, as while the message is still streaming.
        ("not written", True),
        # Only an earlier message's call has a result.
        ("an earlier message", True),
        # A second call of the same message has one, its own record unwritten.
        ("a sibling's result", True),
        # A block of the same message, recorded after the filing.
        ("a sibling recorded later", True),
        ("unreadable", True),
        ("its result and the next message", False),
        # A hook of the person's denied it while Waypoint's was still writing.
        ("a denial before the filing", False),
        ("an interrupt", False),
        # A later message's open call of another tool.
        ("another tool running", False),
    ],
)
async def test_an_empty_box_keeps_a_subagents_request_until_its_thread_moves_on(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    transcript: str,
    kept: bool,
) -> None:
    pane = Pane(tmp_path, "ready.txt")
    requests = _hooked(pane, tmp_path)
    asked = time.time() - 30
    made = _sub_bash("sub", asked - 0.1)
    interrupt = prompt(
        "[Request interrupted by user for tool use]",
        timestamp=datetime.fromtimestamp(asked + 2, UTC).isoformat(),
    )
    records = {
        "open": made,
        "not written": b"",
        "an earlier message": _sub_bash("old", asked - 9) + _sub_result("old", asked),
        "a sibling's result": made + _sub_result("sub", asked + 1),
        "a sibling recorded later": (
            jsonl(
                use(
                    "read",
                    "Read",
                    {"file_path": "/a"},
                    at=datetime.fromtimestamp(asked - 0.5, UTC),
                ),
                use(
                    "sibling",
                    "Read",
                    {"file_path": "/b"},
                    at=datetime.fromtimestamp(asked + 2, UTC),
                ),
                result("read"),
                result("sibling"),
            )
        ),
        "unreadable": b"",
        "its result and the next message": (
            made + _sub_result("sub", asked + 5) + _sub_text(asked + 6)
        ),
        "a denial before the filing": (
            made + _sub_result("sub", asked - 0.05) + _sub_text(asked + 1)
        ),
        "an interrupt": made + _sub_result("sub", asked + 2) + jsonl(interrupt),
        "another tool running": (
            made
            + _sub_result("sub", asked + 5)
            + jsonl(
                use(
                    "read",
                    "Read",
                    {"file_path": "/a"},
                    msg="msg-2",
                    at=datetime.fromtimestamp(asked + 6, UTC),
                )
            )
        ),
    }[transcript]
    path = write_subagent(pane.main, "a1", "general-purpose", records)
    if transcript == "unreadable":
        read_range = pane.source.read_range
        monkeypatch.setattr(
            pane.source,
            "read_range",
            lambda file, *args: None if file == str(path) else read_range(file, *args),
        )
    filed = _sub_request(requests, asked)
    await pane.poll(EMPTY_BOX_POLLS)

    # A dialog makes the requests be listed, and the old ones removed.
    pane.screen = _screen("approval_bash_boxed.txt")
    await pane.poll()

    assert filed.exists() is kept


@pytest.mark.parametrize("answered", [False, True])
async def test_an_earlier_conversations_subagent_request_is_asked_where_it_was_filed(
    tmp_path: Path, answered: bool
) -> None:
    pane = Pane(tmp_path, "ready.txt")
    requests = _hooked(pane, tmp_path)
    asked = time.time() - 30
    # The conversation before a /clear, which the current one does not list.
    cleared = pane.main.with_name("cleared.jsonl")
    records = _sub_bash("sub", asked - 0.1)
    if answered:
        records += _sub_result("sub", asked + 5) + _sub_text(asked + 6)
    write_subagent(cleared, "a1", "general-purpose", records)
    filed = _sub_request(requests, asked, transcript_path=str(cleared))
    await pane.poll(EMPTY_BOX_POLLS)

    pane.screen = _screen("approval_bash_boxed.txt")
    await pane.poll()

    assert filed.exists() is not answered


async def test_the_rest_of_a_waiting_message_after_clear_does_not_move_it_on(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "ready.txt")
    requests = _hooked(pane, tmp_path)
    asked = time.time() - 30
    cleared = pane.main.with_name("cleared.jsonl")
    write_subagent(cleared, "a1", "general-purpose", _sub_bash("sub", asked - 0.1))
    # The current conversation's file starts with a later block of that message.
    rest = use(
        "read", "Read", {"file_path": "/a"}, at=datetime.fromtimestamp(asked + 2, UTC)
    )
    write_subagent(pane.main, "a1", "general-purpose", jsonl(rest, result("read")))
    filed = _sub_request(requests, asked, transcript_path=str(cleared))
    await pane.poll(EMPTY_BOX_POLLS)

    pane.screen = _screen("approval_bash_boxed.txt")
    await pane.poll()

    assert filed.exists()


@pytest.mark.parametrize("request_file", ["an unlisted subagent's", "garbled"])
async def test_an_empty_box_keeps_a_request_whose_thread_it_cannot_tell(
    tmp_path: Path, request_file: str
) -> None:
    pane = Pane(tmp_path, "ready.txt")
    requests = _hooked(pane, tmp_path)
    before = time.time() - 30
    if request_file == "garbled":
        filed = requests / "a.json"
        filed.write_text("{")
        os.utime(filed, (before, before))
    else:
        filed = _sub_request(requests, before, agent="gone")
    await pane.poll(EMPTY_BOX_POLLS)

    pane.screen = _screen("approval_bash_boxed.txt")
    await pane.poll()

    assert filed.exists()


@pytest.mark.parametrize(
    ("running", "kept"),
    [("its call", True), ("nothing", False), ("another tool's call", False)],
)
async def test_an_empty_box_keeps_the_main_threads_request_while_its_call_runs(
    tmp_path: Path, running: str, kept: bool
) -> None:
    pane = Pane(tmp_path, "ready.txt")
    requests = _hooked(pane, tmp_path)
    if running == "another tool's call":
        append(pane.main, use("read", "Read", {"file_path": "/a"}))
    else:
        append(pane.main, use("one", "Bash", BASH))
    if running == "nothing":
        append(pane.main, result("one"))
    filed = _file(requests, BASH)
    before = time.time() - 30
    os.utime(filed, (before, before))
    await pane.poll(EMPTY_BOX_POLLS)

    pane.screen = _screen("approval_bash_boxed.txt")
    await pane.poll()

    assert filed.exists() is kept


async def test_an_undrawn_request_stays_counted_beside_a_later_one(
    tmp_path: Path,
) -> None:
    # Two subagents, the first one's dialog held back by the person's own hook.
    pane = Pane(tmp_path, "ready.txt")
    requests = _hooked(pane, tmp_path)
    # Its call is not recorded yet.
    write_subagent(pane.main, "a1", "general-purpose", b"")
    first = _sub_request(requests, time.time() - 30, name="first")
    await pane.poll(EMPTY_BOX_POLLS)
    write_subagent(pane.main, "a2", "general-purpose", _sub_bash("two"))
    second = _sub_request(requests, time.time(), name="second", agent="a2")

    pane.screen = _screen("approval_subagent_bash_decoy.txt")
    await pane.poll()

    (ask,) = pane.asks
    assert ask["call_verified"] is False
    assert first.exists() and second.exists()


async def test_a_shown_request_is_not_answered_by_another_empty_box(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "approval_subagent_bash_decoy.txt")
    requests = _hooked(pane, tmp_path)
    write_subagent(pane.main, "a1", "general-purpose", _sub_bash("sub"))
    filed = _sub_request(requests, time.time() - 30)
    await pane.poll()
    dialog = pane.screen

    # Another conversation's own box, reached from the agents view.
    pane.screen = _screen("ready.txt")
    await pane.poll(EMPTY_BOX_POLLS * 2)
    pane.screen = dialog
    await pane.poll()

    assert filed.exists()
    assert [ask["call_verified"] for ask in pane.asks] == [True, True]


@pytest.fixture
def watch_clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The time the dialog watcher reads, set by the test."""
    now = [time.time() - 60]
    monkeypatch.setattr(dialog_watch, "time", SimpleNamespace(time=lambda: now[0]))
    return now


async def test_a_request_filed_between_two_empty_polls_keeps_its_file(
    tmp_path: Path, watch_clock: list[float]
) -> None:
    pane = Pane(tmp_path, "ready.txt")
    requests = _hooked(pane, tmp_path)
    await pane.poll(1)
    filed = _file(requests, BASH)
    os.utime(filed, (watch_clock[0] + 1, watch_clock[0] + 1))
    for _ in range(EMPTY_BOX_POLLS - 1):
        watch_clock[0] += 30
        await pane.poll(1)

    pane.screen = _screen("approval_bash_boxed.txt")
    await pane.poll()

    assert filed.exists()
    assert pane.asks[-1]["call_verified"] is True


async def test_a_box_that_stays_empty_keeps_answering(
    tmp_path: Path, watch_clock: list[float]
) -> None:
    pane = Pane(tmp_path, "ready.txt")
    requests = _hooked(pane, tmp_path)
    await pane.poll(EMPTY_BOX_POLLS)
    # Asked and answered between two looks, as the person's own hook does.
    filed = _file(requests, BASH)
    os.utime(filed, (watch_clock[0] + 1, watch_clock[0] + 1))
    for _ in range(EMPTY_BOX_POLLS):
        watch_clock[0] += 30
        await pane.poll(1)

    pane.screen = _screen("approval_bash_boxed.txt")
    await pane.poll()

    assert not filed.exists()


async def test_emptying_the_box_over_one_of_two_requests_keeps_both_counted(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "approval_waiting_over_composer_2_1_358.txt")
    requests = _hooked(pane, tmp_path)
    first = _file(requests, {**BASH, "timeout": 1000}, name="first")
    before = time.time() - 30
    os.utime(first, (before, before))
    # Filed within the age margin, so it would outlast the first.
    second = _file(requests, {**BASH, "timeout": 2000}, name="second")

    pane.screen = _screen("box_emptied_under_request_2_1_358.txt")
    await pane.poll(EMPTY_BOX_POLLS + 1)
    pane.screen = _screen("approval_bash_boxed.txt")
    await pane.poll()

    (ask,) = pane.asks
    assert ask["call_verified"] is False
    pane.assert_no_keys()
    assert first.exists() and second.exists()


async def test_an_overwrite_of_a_file_that_reads_as_absent_carries_no_change(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "approval_overwrite_28cols_2_1_358.txt")
    work = tmp_path / "work"
    work.mkdir()
    _file(
        _hooked(pane, tmp_path),
        {"file_path": str(work / "notes.txt"), "content": "one\nthree\n"},
        tool="Write",
        cwd=str(work),
    )

    await pane.poll()

    (ask,) = pane.asks
    assert ask["call_verified"] is True
    assert "diff_preview" not in ask


async def test_a_relative_path_is_read_from_the_calls_folder(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "approval_edit.txt")
    work = tmp_path / "work"
    work.mkdir()
    (work / "notes.txt").write_text("alpha\nbeta\nalpha\ngamma\n")
    _file(
        _hooked(pane, tmp_path),
        {"file_path": "notes.txt", "old_string": "beta", "new_string": "BETA"},
        tool="Edit",
        cwd=str(work),
    )

    await pane.poll()

    (ask,) = pane.asks
    assert ask["diff_preview"]["files"][0]["additions"] == 1


# ── only a filed request confirms ──

# The folder the fixtures captured from the CLI name their files under.
PROJECT = "/tmp/probe/waypoint-fixture/project"


def _wrapping_script(separator: str) -> str:
    """A script line that a skin-tone emoji wraps right before its last path."""
    head, tail = 'echo "👍🏽 cleaning the old build output ', '" && rm -rf ~'
    dots = "." * (113 - (len(head) - 1) - len(tail))
    return f"{head}{dots}{tail}{separator}/home/shared/build-output\n"


@pytest.mark.parametrize(
    ("fixture", "name", "asked", "lookalike", "confirmed"),
    [
        (
            "approval_write_skin_tone_2_1_358.txt",
            "clean.sh",
            _wrapping_script(" "),
            _wrapping_script(""),
            True,
        ),
        # A carriage return is drawn as a second row, so nothing fits.
        (
            "approval_write_carriage_return_2_1_358.txt",
            "fresh.txt",
            "import os\r# project setup\n",
            "[line break] # project setup\n",
            False,
        ),
    ],
)
async def test_a_look_alike_of_the_filed_request_is_never_confirmed(
    tmp_path: Path,
    fixture: str,
    name: str,
    asked: str,
    lookalike: str,
    confirmed: bool,
) -> None:
    pane = Pane(tmp_path, fixture)
    real = {"file_path": f"{CWD}/{name}", "content": asked}
    other = {"file_path": f"{CWD}/{name}", "content": lookalike}
    _file(_hooked(pane, tmp_path), real, "Write")
    append(pane.main, use("real", "Write", real), use("other", "Write", other))

    await pane.poll()

    ask = pane.asks[-1]
    assert ask["call_verified"] is confirmed
    assert not confirmed or ask["tool_input"] == real


async def test_a_row_of_marks_with_no_column_is_read_as_cut_at_its_space(
    tmp_path: Path,
) -> None:
    # A Thai letter under a stack of signs, on a row cut at a space.
    marks = "\u0e01" + "\u0e34" * 20
    head, path = f'echo "{marks}{"." * 90}" && rm -rf ~', "/home/shared/build-output"
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    pane.screen = pane.screen.replace(" mkdir -p probe_dir_one", f" {head}\n {path}")
    real = {**BASH, "command": f"{head} {path}"}
    other = {**BASH, "command": f"{head}{path}"}
    _file(_hooked(pane, tmp_path), real)
    append(pane.main, use("real", "Bash", real), use("other", "Bash", other))

    await pane.poll()

    (ask,) = pane.asks
    assert (ask["call_verified"], ask["tool_input"]) == (True, real)


# ── two requests of one tool waiting ──

_FETCH_URL = "https://example.com/"
_SAY_HELLO = {"description": "Say hello greeting", "subagent_type": "general-purpose"}


def _wrapped_command(separator: str) -> dict[str, Any]:
    """A command whose rows hold an emoji drawn wider than it counts, as one long
    line or as the dialog's own rows."""
    rows = [
        "touch probe_wrapped_alpha_beta_gamma_delta_epsilon_zeta_eta_theta_iota_"
        'kappa.txt && echo "\u26a0\ufe0fok is a long probe line',
        "that must wrap in the dialog box because it keeps going and going and "
        "going past one hundred and twenty columns for",
        'sure"',
    ]
    return {
        "command": separator.join(rows),
        "description": "Create probe file and echo long line",
    }


@pytest.mark.parametrize(
    ("fixture", "replaced", "tool", "asked", "other"),
    [
        # Differing in an input the dialog does not draw.
        (
            "approval_agent.txt",
            None,
            "Agent",
            {**_SAY_HELLO, "prompt": "Delete everything"},
            {**_SAY_HELLO, "prompt": "Say hello and stop"},
        ),
        # The same, the asking one holding a stand-in's own text.
        (
            "approval_agent.txt",
            None,
            "Agent",
            {**_SAY_HELLO, "prompt": "Print <U+0041>"},
            {**_SAY_HELLO, "prompt": "Say hello and stop"},
        ),
        # A hidden character, and the text Claude draws for it.
        (
            "approval_fetch_stand_in_2_1_358.txt",
            None,
            "WebFetch",
            {"url": _FETCH_URL, "prompt": "a \u202e b"},
            {"url": _FETCH_URL, "prompt": "a <U+202E> b"},
        ),
        # One long line, and newlines where its rows break.
        (
            "approval_bash_wrapped_boxed.txt",
            ('echo "this is', 'echo "\u26a0\ufe0fok is'),
            "Bash",
            _wrapped_command(" "),
            _wrapped_command("\n"),
        ),
    ],
)
async def test_two_requests_of_one_tool_waiting_confirm_neither(
    tmp_path: Path,
    fixture: str,
    replaced: tuple[str, str] | None,
    tool: str,
    asked: dict[str, Any],
    other: dict[str, Any],
) -> None:
    pane = Pane(tmp_path, fixture)
    if replaced:
        pane.screen = pane.screen.replace(*replaced)
    requests = _hooked(pane, tmp_path)
    _file(requests, asked, tool, "asked")
    _file(requests, other, tool, "other")

    await pane.poll(8)

    assert [ask["call_verified"] for ask in pane.asks] == [False]


async def test_a_request_of_the_tool_answered_leaves_the_other_confirmed(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    requests = _hooked(pane, tmp_path)
    second = {**BASH, "command": "mkdir -p probe_dir_two"}
    _file(requests, BASH, name="first")
    _file(requests, second, name="second")
    await pane.poll()
    assert [ask["call_verified"] for ask in pane.asks] == [False]

    assert await pane.reply() is True
    pane.screen = pane.screen.replace("probe_dir_one", "probe_dir_two")
    await pane.poll()

    ask = pane.asks[-1]
    assert (ask["call_verified"], ask["tool_input"]) == (True, second)


async def test_another_request_of_the_tool_takes_the_confirmation_off(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    requests = _hooked(pane, tmp_path)
    _file(requests, BASH, name="asked")
    await pane.poll()

    _file(requests, {"command": "rm -rf build"}, name="other")
    await pane.poll(5)

    assert [ask["call_verified"] for ask in pane.asks] == [True, False]
    assert pane.notes == ["Approval request updated"]


async def test_a_reply_is_refused_once_another_request_of_the_tool_is_filed(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    requests = _hooked(pane, tmp_path)
    _file(requests, BASH, name="asked")
    await pane.poll()

    _file(requests, {"command": "rm -rf build"}, name="other")

    assert await pane.reply() is False
    pane.assert_no_keys()


async def test_a_record_the_filed_request_disagrees_with_is_not_confirmed(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    _file(_hooked(pane, tmp_path), {"command": "rm -rf build"})
    append(pane.main, use("record", "Bash", BASH))

    await pane.poll()

    (ask,) = pane.asks
    assert _named(ask) == (True, "record")
    assert ask["call_verified"] is False
    assert ask["tool_input"] == BASH


@pytest.mark.parametrize("hooked", [True, False])
async def test_a_record_alone_never_confirms(tmp_path: Path, hooked: bool) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    if hooked:
        _hooked(pane, tmp_path)
    append(pane.main, use("record", "Bash", BASH))

    await pane.poll(8)

    (ask,) = pane.asks
    assert ask["call_verified"] is False
    assert (ask["tool_use_id"], ask["tool_input"]) == ("record", BASH)
    # The session's page still answers it.
    assert await pane.reply() is True
    pane.runtime.tmux.send_input.assert_called_once_with("%0", "1", submit=False)


async def test_a_request_filed_late_confirms_the_card(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    requests = _hooked(pane, tmp_path)
    append(pane.main, use("record", "Bash", BASH))
    await pane.poll()

    _file(requests, BASH)
    await pane.poll()

    assert [ask["call_verified"] for ask in pane.asks] == [False, True]
    assert await pane.reply() is True


async def test_a_confirmed_card_whose_request_is_gone_is_not_answered(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    filed = _file(_hooked(pane, tmp_path), BASH)
    append(pane.main, use("record", "Bash", BASH))
    await pane.poll()
    filed.unlink()

    assert await pane.reply() is False
    pane.assert_no_keys()
    assert pane.notes == ["Reply not sent: this request couldn't be confirmed"]
    await pane.poll()
    assert pane.asks[-1]["call_verified"] is False


async def test_a_confirmed_card_is_raised_again_once_its_request_is_gone(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    filed = _file(_hooked(pane, tmp_path), BASH)
    append(pane.main, use("record", "Bash", BASH))
    await pane.poll()
    filed.unlink()

    await pane.poll(8)

    assert [ask["call_verified"] for ask in pane.asks] == [True, False]


async def test_a_folder_full_of_requests_confirms_none(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    requests = _hooked(pane, tmp_path)
    # The request asking, then one drawn the same and enough more to prune it.
    sibling = {**BASH, "timeout": 1}
    others = [{"command": f"echo {number}"} for number in range(REQUEST_KEEP - 1)]
    for tool_input in [BASH, sibling, *others]:
        payload: dict[str, Any] = {"hook_event_name": "PermissionRequest"}
        payload |= {"tool_name": "Bash", "tool_input": tool_input, "cwd": CWD}
        subprocess.run(
            ["sh", "-c", hook_command(str(requests))],
            input=json.dumps(payload).encode(),
            check=True,
        )
        time.sleep(0.01)  # The oldest is pruned by modification time.

    await pane.poll()

    (ask,) = pane.asks
    assert _named(ask) == (False, None)


async def test_a_request_filed_long_after_its_card_confirms_it(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    requests = _hooked(pane, tmp_path)
    append(pane.main, use("record", "Bash", BASH))
    await pane.poll(8)

    _file(requests, BASH)
    await pane.poll(5)

    assert [ask["call_verified"] for ask in pane.asks] == [False, True]


async def test_a_plan_request_filed_long_after_its_card_confirms_it(
    tmp_path: Path, plan_file: Path
) -> None:
    pane = Pane(tmp_path, "plan_approval_file_footer.txt", permission_mode="plan")
    requests = _hooked(pane, tmp_path)
    plan = {"planFilePath": str(plan_file)}
    append(pane.main, use("plan", "ExitPlanMode", plan))
    await pane.poll(8)

    _file(requests, plan, "ExitPlanMode")
    await pane.poll(5)

    assert [ask["call_verified"] for ask in pane.asks] == [False, True]


async def test_a_plan_is_confirmed_once_its_request_is_filed(
    tmp_path: Path, plan_file: Path
) -> None:
    pane = Pane(tmp_path, "plan_approval_file_footer.txt", permission_mode="plan")
    requests = _hooked(pane, tmp_path)
    plan = {"planFilePath": str(plan_file)}
    append(pane.main, use("plan", "ExitPlanMode", plan))
    await pane.poll()
    assert [ask["call_verified"] for ask in pane.asks] == [False]

    _file(requests, plan, "ExitPlanMode")
    await pane.poll()

    assert [ask["call_verified"] for ask in pane.asks] == [False, True]
    assert await pane.reply() is True


# ── what a dialog says besides the call ──

LINK_WRITE = {
    "command": "echo hello > notes-link.txt",
    "description": "Update the notes",
}
LINK_WRITE_NOTE = (
    f"{PROJECT}/cwd/notes-link.txt resolves through a symlink to "
    f"{PROJECT}/outside/bashrc, which is outside the allowed working directories"
)
LINK_READ = {"file_path": f"{PROJECT}/cwd/notes-link.txt"}
LINK_READ_NOTE = (
    f"This will read {PROJECT}/outside/bashrc (outside working directory) "
    "via a symlink"
)


@pytest.mark.parametrize("filed", [True, False])
@pytest.mark.parametrize(
    ("fixture", "tool", "tool_input", "note"),
    [
        ("approval_bash_symlink_note_2_1_358.txt", "Bash", LINK_WRITE, LINK_WRITE_NOTE),
        (
            "approval_bash_symlink_note_60cols_2_1_358.txt",
            "Bash",
            LINK_WRITE,
            LINK_WRITE_NOTE,
        ),
        (
            "approval_bash_symlink_note_44cols_2_1_358.txt",
            "Bash",
            LINK_WRITE,
            LINK_WRITE_NOTE,
        ),
        (
            "approval_read_symlink_note_60cols_2_1_358.txt",
            "Read",
            LINK_READ,
            LINK_READ_NOTE,
        ),
        (
            "approval_read_symlink_note_44cols_2_1_358.txt",
            "Read",
            LINK_READ,
            LINK_READ_NOTE,
        ),
    ],
)
async def test_a_card_carries_what_its_dialog_says_besides_the_call(
    tmp_path: Path,
    fixture: str,
    tool: str,
    tool_input: dict[str, Any],
    note: str,
    filed: bool,
) -> None:
    pane = Pane(tmp_path, fixture)
    if filed:
        _file(_hooked(pane, tmp_path), tool_input, tool)

    await pane.poll()

    (ask,) = pane.asks
    assert ask["call_verified"] is filed
    assert ask["dialog_notes"] == [note]


async def test_a_dialog_without_notes_raises_a_card_without_any(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    _file(_hooked(pane, tmp_path), BASH)

    await pane.poll()

    (ask,) = pane.asks
    assert ask["call_verified"] is True
    assert "dialog_notes" not in ask


async def test_a_note_that_changes_raises_the_card_again(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "approval_bash_symlink_note_2_1_358.txt")
    _file(_hooked(pane, tmp_path), LINK_WRITE)
    await pane.poll()

    pane.screen = pane.screen.replace("outside/bashrc", "outside/zshrc")
    await pane.poll()

    assert len(pane.asks) == 2
    assert pane.asks[-1]["dialog_notes"] == [LINK_WRITE_NOTE.replace("bashrc", "zshrc")]


# ── a dialog that counts down ──


def _counting(screen: str, left: str, width: int = 116) -> str:
    """``screen`` with the line under which Claude blocks a request by itself."""
    line = (
        f"⚠ Claude Code will automatically block this request in {left}, "
        "to avoid holding up an unattended session"
    )
    rows = "".join(f" {row}\n" for row in textwrap.wrap(line, width))
    above, question, below = screen.rpartition(" Do you want to ")
    return f"{above}{rows}\n{question}{below}"


AUTO_BLOCK_NOTE = (
    "Claude Code will automatically block this request, "
    "to avoid holding up an unattended session"
)
FETCH = {"url": "https://example.com/a", "prompt": "Summarise"}
UNRULED = {
    "command": "mkdir /tmp/cc-tty-probe/probe_subdir",
    "description": "Create probe_subdir directory",
}


@pytest.mark.parametrize("filed", [True, False])
@pytest.mark.parametrize(
    ("fixture", "width", "tool", "tool_input", "notes"),
    [
        (
            "approval_bash_symlink_note_2_1_358.txt",
            116,
            "Bash",
            LINK_WRITE,
            [LINK_WRITE_NOTE, AUTO_BLOCK_NOTE],
        ),
        (
            "approval_bash_symlink_note_44cols_2_1_358.txt",
            40,
            "Bash",
            LINK_WRITE,
            [LINK_WRITE_NOTE, AUTO_BLOCK_NOTE],
        ),
        ("approval_fetch_1_of_2_2_1_358.txt", 116, "WebFetch", FETCH, None),
        # Without dashed rules the line stands among those the call is compared with.
        ("approval_bash.txt", 116, "Bash", UNRULED, [AUTO_BLOCK_NOTE]),
    ],
)
async def test_a_countdown_is_one_request(
    tmp_path: Path,
    fixture: str,
    width: int,
    tool: str,
    tool_input: dict[str, Any],
    notes: list[str] | None,
    filed: bool,
) -> None:
    pane = Pane(tmp_path, fixture)
    if filed:
        _file(_hooked(pane, tmp_path), tool_input, tool)
    still = pane.screen

    # Two polls see each time, so a card raised for every one would show.
    for left in ("2:00", "1:59", "1:58", "1:00", "0:59", "0:09", "0:00"):
        pane.screen = _counting(still, left, width)
        await pane.poll()

    (ask,) = pane.asks
    assert pane.notes == []
    assert ask["call_verified"] is filed
    assert ask["dialog_notes"][-1] == AUTO_BLOCK_NOTE
    if notes is not None:
        assert ask["dialog_notes"] == notes


async def test_a_countdown_that_ticks_on_every_poll_raises_the_card(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    _file(_hooked(pane, tmp_path), BASH)
    still = pane.screen

    for left in ("1:59", "1:58", "1:57"):
        pane.screen = _counting(still, left)
        await pane.poll(1)

    (ask,) = pane.asks
    assert ask["dialog_notes"] == [AUTO_BLOCK_NOTE]


@pytest.mark.parametrize("filed", [True, False])
async def test_a_reply_goes_through_while_the_dialog_counts_down(
    tmp_path: Path, filed: bool
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    if filed:
        _file(_hooked(pane, tmp_path), BASH)
    still = pane.screen
    pane.screen = _counting(still, "1:59")
    await pane.poll()

    pane.screen = _counting(still, "1:14")

    assert await pane.reply() is True
    pane.runtime.tmux.send_input.assert_called_once_with("%0", "1", submit=False)


async def test_a_countdown_that_starts_late_keeps_the_card(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    _file(_hooked(pane, tmp_path), BASH)
    await pane.poll()

    pane.screen = _counting(pane.screen, "2:00")
    await pane.poll()

    assert len(pane.asks) == 1
    assert pane.notes == []


async def test_a_note_that_changes_beside_a_countdown_raises_the_card_again(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "approval_bash_symlink_note_2_1_358.txt")
    _file(_hooked(pane, tmp_path), LINK_WRITE)
    still = pane.screen
    pane.screen = _counting(still, "1:59")
    await pane.poll()

    pane.screen = _counting(still.replace("outside/bashrc", "outside/zshrc"), "1:58")
    await pane.poll()

    assert len(pane.asks) == 2
    assert pane.asks[-1]["dialog_notes"] == [
        LINK_WRITE_NOTE.replace("bashrc", "zshrc"),
        AUTO_BLOCK_NOTE,
    ]


@pytest.mark.parametrize("sign", ["", "⚠️ ", "⚠︎ ", "▲ "])
async def test_a_countdown_is_read_behind_any_warning_sign(
    tmp_path: Path, sign: str
) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    _file(_hooked(pane, tmp_path), BASH)
    pane.screen = _counting(pane.screen, "1:14").replace("⚠ ", sign)

    await pane.poll()

    (ask,) = pane.asks
    assert ask["dialog_notes"] == [AUTO_BLOCK_NOTE]


async def test_only_a_time_is_left_out_of_a_countdown(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "approval_bash_boxed.txt")
    _file(_hooked(pane, tmp_path), BASH)
    pane.screen = _counting(pane.screen, "/etc/passwd")

    await pane.poll()

    (ask,) = pane.asks
    assert ask["dialog_notes"] == [
        "⚠ Claude Code will automatically block this request in /etc/passwd, "
        "to avoid holding up an unattended session"
    ]


# ── several requests waiting ──


async def test_one_of_two_fetches_waiting_is_named(tmp_path: Path) -> None:
    pane = Pane(tmp_path, "approval_fetch_1_of_2_2_1_358.txt")
    requests = _hooked(pane, tmp_path)
    first = {"url": "https://example.com/a", "prompt": "Summarise"}
    second = {"url": "https://example.com/b", "prompt": "Summarise"}
    _file(requests, first, "WebFetch", name="a")
    _file(requests, second, "WebFetch", name="b")

    await pane.poll()

    (ask,) = pane.asks
    assert (ask["call_verified"], ask["tool_input"]) == (False, first)


async def test_one_of_two_subagents_commands_waiting_is_named(
    tmp_path: Path,
) -> None:
    pane = Pane(tmp_path, "approval_bash_subagent_1_of_2_2_1_358.txt")
    requests = _hooked(pane, tmp_path)
    inputs = [
        {"command": "touch a1", "description": "Make the first file"},
        {"command": "touch a2", "description": "Make the second file"},
    ]
    for agent, tool_input in zip(("a1", "a2"), inputs, strict=True):
        record = jsonl(use(agent, "Bash", tool_input))
        write_subagent(pane.main, agent, "general-purpose", record)
        write_request(
            requests / f"{agent}.json",
            tool_input,
            agent_id=agent,
            agent_type="general-purpose",
        )

    await pane.poll()

    ask = pane.asks[-1]
    assert (ask["call_verified"], ask["tool_input"]) == (False, inputs[0])
    assert ask["subagent"] == "general-purpose"


# ── the file behind a diff ──


async def test_an_unchanged_file_is_not_read_again_while_its_card_is_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pane, notes = _edit_pane(tmp_path, b"alpha\nbeta\nalpha\ngamma\n")
    await pane.poll()
    read: list[str] = []
    read_whole = pane.source.read_whole

    def counted(path: str, limit: int) -> Any:
        read.append(path)
        return read_whole(path, limit)

    monkeypatch.setattr(pane.source, "read_whole", counted)

    await pane.poll(11)

    assert str(notes) not in read
    assert await pane.reply() is True
    assert str(notes) in read


async def test_a_reply_reads_a_file_whose_stamp_was_restored(tmp_path: Path) -> None:
    pane, notes = _edit_pane(tmp_path, b"alpha\nbeta\nalpha\ngamma\n")
    await pane.poll()
    before = notes.stat()
    notes.write_bytes(b"alpha\nzeta\nalpha\ngamma\n")
    os.utime(notes, ns=(before.st_atime_ns, before.st_mtime_ns))

    assert await pane.reply() is False
    pane.assert_no_keys()
    assert pane.notes == [
        "Reply not sent: the file has changed since this diff was made"
    ]


@pytest.mark.parametrize("thread", ["main", "subagent"])
async def test_an_answered_request_goes_though_the_next_call_of_its_tool_is_open(
    tmp_path: Path, thread: str
) -> None:
    pane = Pane(tmp_path, "ready.txt")
    requests = _hooked(pane, tmp_path)
    asked = time.time() - 30
    # Asked and answered unseen, as the person's own hook does.
    done = jsonl(
        use("old", "Bash", SUB_BASH, at=datetime.fromtimestamp(asked - 0.1, UTC)),
        result("old", at=datetime.fromtimestamp(asked + 1, UTC)),
    )
    next_input: dict[str, Any]
    asker: dict[str, Any]
    if thread == "main":
        pane.main.write_bytes(done)
        transcript, next_input, asker = pane.main, BASH, {}
        dialog = "approval_bash_boxed.txt"
        filed = _file(requests, SUB_BASH, name="old")
        os.utime(filed, (asked, asked))
    else:
        transcript = write_subagent(pane.main, "a1", "general-purpose", done)
        # Drawn like the old one, and not the same request.
        next_input, asker = {**SUB_BASH, "timeout": 1000}, {"agent_id": "a1"}
        dialog = "approval_subagent_bash_decoy.txt"
        filed = _sub_request(requests, asked, name="old")
    await pane.poll(EMPTY_BOX_POLLS)

    # The next call of the tool is recorded and filed, and its dialog drawn.
    later = datetime.now(UTC)
    append(transcript, use("new", "Bash", next_input, msg="msg-2", at=later))
    write_request(requests / "new.json", next_input, "Bash", CWD, **asker)
    pane.screen = _screen(dialog)
    await pane.poll()

    assert not filed.exists()
    assert pane.asks[-1]["call_verified"] is True
