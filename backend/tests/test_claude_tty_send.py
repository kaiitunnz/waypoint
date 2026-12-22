"""A claude_tty session takes keystrokes only into a drawn composer, and a send
succeeds only once its text has left it."""

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from claude_tty_transcripts import FIXTURES
from test_claude_tty_questions import ask
from test_held import _build, _client, make_session
from waypoint.backends.claude_code.pane_input import CLAUDE_PANE_TYPING
from waypoint.backends.claude_code.plugin import ClaudeCodePlugin
from waypoint.backends.claude_code.turn_boundaries import ExpectedInterrupt
from waypoint.backends.claude_tty import transport as transport_mod
from waypoint.backends.claude_tty.plugin import ClaudeTtyPlugin
from waypoint.backends.claude_tty.transport import ClaudeTtyTransport
from waypoint.backends.tmux.adapter import TmuxError
from waypoint.schemas import SessionStatus
from waypoint.transports import (
    InputBlockedError,
    InputNotSubmittedError,
    InputOccupiedError,
    Leftover,
)

RULE = "─" * 100
# Popups nothing classifies, in place of the composer.
UNKNOWN_POPUPS = [
    f"❯ earlier prompt\n\n{RULE}\n What do you want to do?\n\n ❯ 1. Stop\n   2. Go\n",
    f"❯ earlier prompt\n\n{RULE}\n Pick one\n\n ❯ This\n   That\n",
    "booting",
]
# A panel a slash command opens in the composer's place.
PANEL = (
    f"❯ /status\n\n{'▔' * 100}\n  Settings  Status\n  ←/→ to switch · Esc to close\n"
)
PLACEHOLDER = "\x1b[2mPress up to edit queued messages\x1b[0m"
APPROVAL = (FIXTURES / "approval_mcp.txt").read_text()
LONG_MESSAGE = "\n".join(f"Line {number} of a long brief" for number in range(1, 201))
# Rows the fake composer shows before it hides some.
ROWS = 19


class Pane:
    """A fake pane that draws the composer and takes keystrokes as the TUI does."""

    def __init__(self, text: str = "") -> None:
        self.text = text
        self.shell = False
        self.submitted: list[str] = []
        # The submitted texts that ran as ``!`` commands.
        self.commands: list[str] = []
        # Another screen in the composer's place.
        self.screen: str | None = None
        # Snapshots before typed text shows.
        self.render_delay = 0
        self._pending = 0
        self._shown = text
        self.swallow_typing = False
        self.swallow_enter = False
        self.swallow_delete = False
        # Rows each round of deletes removes at most.
        self.rows_per_round = transport_mod._CLEAR_BATCH
        self.enters = 0
        self.deletions = 0
        self.tmux = MagicMock()
        self.tmux.capture_snapshot = AsyncMock(side_effect=self._capture)
        self.tmux.type_input = AsyncMock(side_effect=self._type)
        self.tmux.send_input = AsyncMock()
        self.tmux.submit = AsyncMock(side_effect=self._enter)
        self.tmux.send_bytes = AsyncMock(side_effect=self._keys)
        self.tmux.resume = AsyncMock()

    def draw(self) -> str:
        if self.screen is not None:
            return self.screen
        prompt = "!" if self.shell else "❯"
        rows = self._shown.split("\n") if self._shown else [PLACEHOLDER]
        if len(rows) > ROWS:
            top = f"─── ↑ {len(rows) - ROWS} more {RULE[:60]}"
            first = "! " if self.shell else "  "
            box = [first + rows[-ROWS], *(f"  {row}" for row in rows[-ROWS + 1 :])]
        else:
            top = RULE
            box = [f"{prompt} {rows[0]}", *(f"  {row}" for row in rows[1:])]
        return "\n".join(["● done", "", top, *box, RULE, "  ⏸ manual mode on"])

    def _capture(self, *_: Any) -> str:
        if self._pending:
            self._pending -= 1
        else:
            self._shown = self.text
        return self.draw()

    def _type(self, _target: str, segments: Any, *_: Any, **__: Any) -> None:
        if self.swallow_typing:
            return
        typed = "".join(chunk for chunk, _paste in segments)
        # A ``!`` typed into an empty input turns the TUI's input to shell mode.
        if not self.text and not self.shell and typed.startswith("!"):
            self.shell, typed = True, typed[1:]
        self.text += typed
        self._pending = self.render_delay

    def _enter(self, *_: Any) -> None:
        self.enters += 1
        # An Enter while the typed text is still being taken in is dropped.
        ignored = self.swallow_enter or self._pending or self.screen is not None
        if ignored or not self.text:
            return
        self.submitted.append(self.text)
        if self.shell:
            self.commands.append(self.text)
        self.text, self.shell = "", False

    def _keys(self, _target: str, data: bytes) -> None:
        # Unframed, the TUI would read the run as a paste.
        delete = b"\x15" + CLAUDE_PANE_TYPING.event_separator
        assert data == delete * transport_mod._CLEAR_BATCH
        if self.swallow_delete:
            return
        for _ in range(self.rows_per_round * 2):
            if not self.text:
                self.shell = False
                return
            self.deletions += 1
            head, newline, tail = self.text.rpartition("\n")
            # A row's text, then the line break before it.
            self.text = head + newline if tail else head


def _transport(pane: Pane) -> tuple[ClaudeTtyTransport, MagicMock]:
    runtime = MagicMock()
    runtime.tmux = pane.tmux
    # A claude_tty session's backend is the agent, which reads its composer and
    # says how to type.
    runtime.registry.get.return_value = ClaudeCodePlugin()
    session = MagicMock()
    session.id = "s1"
    session.backend = "claude_code"
    session.transport_state = {"tmux_pane": "%0"}
    return ClaudeTtyTransport(runtime, ClaudeTtyPlugin()), session


def _screen_transport(screen: str) -> tuple[ClaudeTtyTransport, MagicMock, MagicMock]:
    """A transport whose pane shows ``screen`` whatever is sent to it."""
    pane = Pane()
    pane.screen = screen
    transport, session = _transport(pane)
    return transport, pane.tmux, session


async def _failure(
    transport: ClaudeTtyTransport, session: Any, text: str
) -> InputNotSubmittedError:
    with pytest.raises(InputNotSubmittedError) as error:
        await transport.send_input(session, text)
    return error.value


async def _unsent(transport: ClaudeTtyTransport, session: Any, text: str) -> str:
    return str((await _failure(transport, session, text)).detail)


@pytest.fixture(autouse=True)
def _short_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(transport_mod.asyncio, "sleep", AsyncMock())


def _assert_untouched(tmux: MagicMock) -> None:
    for name in ("send_input", "type_input", "submit", "resume", "send_bytes"):
        getattr(tmux, name).assert_not_called()


@pytest.mark.parametrize(
    "screen",
    [
        *UNKNOWN_POPUPS,
        (FIXTURES / "approval_fetch_subagent.txt").read_text(),
        APPROVAL,
        (FIXTURES / "plan_approval.txt").read_text(),
    ],
    ids=["numbered", "unnumbered", "booting", "fetch", "mcp", "plan"],
)
async def test_nothing_is_typed_without_the_composer(screen: str) -> None:
    transport, tmux, session = _screen_transport(screen)
    with pytest.raises(InputBlockedError):
        await transport.send_input(session, "hello")
    with pytest.raises(InputBlockedError):
        await transport.resume(session)
    _assert_untouched(tmux)


@pytest.mark.parametrize("message", ["hello", LONG_MESSAGE], ids=["short", "long"])
async def test_a_message_is_typed_and_submitted(message: str) -> None:
    pane = Pane()
    transport, session = _transport(pane)

    await transport.send_input(session, message)

    assert pane.submitted == [message]
    assert pane.enters == 1
    assert pane.tmux.type_input.await_count == 1


class CapturedPane(Pane):
    """A pane mid-turn in a light theme, drawn by real captures: the queued hint
    while its box is empty, and the typed text while it holds one."""

    def __init__(self, theme: str) -> None:
        super().__init__()
        self._empty = (FIXTURES / f"composer_{theme}_queued.txt").read_text()
        self._typed = (FIXTURES / f"composer_{theme}_typed.txt").read_text()

    def draw(self) -> str:
        return self._typed if self._shown else self._empty


@pytest.mark.parametrize("theme", ["light", "light_ansi"])
async def test_a_mid_turn_send_in_a_light_theme_confirms_on_the_first_empty_box(
    theme: str,
) -> None:
    pane = CapturedPane(theme)
    transport, session = _transport(pane)

    await transport.send_input(session, "then say done")

    assert pane.submitted == ["then say done"]
    assert pane.enters == 1


async def test_a_blank_message_has_nothing_to_wait_for_before_enter() -> None:
    pane = Pane()
    transport, session = _transport(pane)

    await transport.send_input(session, " ")

    assert pane.enters == 1


async def test_enter_waits_for_the_typed_text_to_show() -> None:
    pane = Pane()
    pane.render_delay = 3
    transport, session = _transport(pane)

    await transport.send_input(session, "hello")

    assert pane.submitted == ["hello"]
    assert pane.enters == 1


async def test_an_unconfirmed_submit_fails_and_clears_what_it_typed() -> None:
    pane = Pane()
    pane.swallow_enter = True
    transport, session = _transport(pane)

    error = await _failure(transport, session, LONG_MESSAGE)

    assert "typed into the session's input but not submitted" in error.detail
    assert "cleared" in error.detail
    assert error.leftover is Leftover.REMOVED
    assert pane.text == ""
    assert not await transport.holds_unsubmitted_input(session)

    pane.swallow_enter = False
    await transport.send_input(session, LONG_MESSAGE)
    assert pane.submitted == [LONG_MESSAGE]


async def test_text_that_never_shows_is_not_entered() -> None:
    pane = Pane()
    pane.swallow_typing = True
    transport, session = _transport(pane)

    error = await _failure(transport, session, "hello")

    assert "did not show" in error.detail
    assert error.leftover is Leftover.LEFT
    assert pane.enters == 0


async def test_input_the_send_did_not_type_is_left_and_the_retry_refused() -> None:
    pane = Pane("a draft left here")
    pane.swallow_enter = True
    transport, session = _transport(pane)

    error = await _failure(transport, session, "a message to send")

    assert "send or clear it in the Terminal view" in error.detail
    assert error.leftover is Leftover.LEFT
    assert pane.deletions == 0
    assert "a message to send" in pane.text
    pane.swallow_enter = False

    same = await _failure(transport, session, "a message to send")
    other = await _failure(transport, session, "another message")

    assert "still holds an earlier send's text" in same.detail
    assert other.detail == same.detail
    # Only another send's text makes the refused one worth sending later.
    assert not isinstance(same, InputOccupiedError)
    assert isinstance(other, InputOccupiedError)
    assert same.leftover is Leftover.ALREADY_THERE
    assert other.leftover is Leftover.UNTYPED
    assert pane.tmux.type_input.await_count == 1
    assert await transport.holds_unsubmitted_input(session)


async def test_a_dialog_before_the_first_enter_leaves_the_text_untouched() -> None:
    pane = Pane()

    def type_then_dialog(_target: str, segments: Any, *_: Any, **__: Any) -> None:
        pane.text += segments[0][0]
        pane.screen = APPROVAL

    pane.tmux.type_input.side_effect = type_then_dialog
    transport, session = _transport(pane)

    error = await _failure(transport, session, "a message to send")

    assert "a dialog opened first" in error.detail
    assert error.leftover is Leftover.LEFT
    assert pane.enters == 0
    assert pane.deletions == 0
    pane.screen = None
    assert await transport.holds_unsubmitted_input(session)


@pytest.mark.parametrize(
    "screen", [APPROVAL, UNKNOWN_POPUPS[1], PANEL], ids=["dialog", "popup", "panel"]
)
async def test_what_takes_the_composer_after_enter_took_the_message(
    screen: str,
) -> None:
    pane = Pane()
    transport, session = _transport(pane)

    def take_over(*_: Any) -> None:
        pane.enters += 1
        pane.screen = screen

    pane.tmux.submit.side_effect = take_over

    await transport.send_input(session, "hello")

    assert pane.enters == 1


@pytest.mark.parametrize("screen", [APPROVAL, PANEL], ids=["dialog", "panel"])
async def test_text_left_under_what_took_the_composer_refuses_the_next_send(
    screen: str,
) -> None:
    pane = Pane()

    def take_over(*_: Any) -> None:
        pane.screen = screen

    pane.tmux.submit.side_effect = take_over
    transport, session = _transport(pane)
    await transport.send_input(session, "first message")
    pane.screen = None

    error = await _failure(transport, session, "second message")

    assert isinstance(error, InputOccupiedError)
    assert pane.tmux.type_input.await_count == 1


def _before_clearing(
    monkeypatch: pytest.MonkeyPatch,
    transport: ClaudeTtyTransport,
    change: Callable[[], None],
) -> None:
    """Change the pane between the last poll and the clearing of the composer."""
    clear = transport._clear_composer

    async def changed(*args: Any) -> Any:
        change()
        return await clear(*args)

    monkeypatch.setattr(transport, "_clear_composer", changed)


async def test_an_enter_landing_late_is_a_submission_not_a_cleared_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pane = Pane()
    pane.swallow_enter = True
    transport, session = _transport(pane)

    def enter_lands() -> None:
        pane.swallow_enter = False
        pane._enter()

    _before_clearing(monkeypatch, transport, enter_lands)

    await transport.send_input(session, "hello")

    assert pane.submitted == ["hello"]
    pane.tmux.send_bytes.assert_not_called()


@pytest.mark.parametrize(
    "swallow_delete, rows_per_round, rounds",
    # Deletes with no effect are given up on; slow ones run out of rounds.
    [(True, 1, 2), (False, 1, transport_mod._CLEAR_ROUNDS)],
    ids=["stalled", "out-of-rounds"],
)
async def test_a_composer_that_cannot_be_cleared_is_left_and_the_retry_refused(
    swallow_delete: bool, rows_per_round: int, rounds: int
) -> None:
    pane = Pane()
    pane.swallow_enter = True
    pane.swallow_delete = swallow_delete
    pane.rows_per_round = rows_per_round
    transport, session = _transport(pane)

    detail = await _unsent(transport, session, LONG_MESSAGE)

    assert "send or clear it in the Terminal view" in detail
    assert "cleared from the input" not in detail
    assert pane.text
    assert pane.tmux.send_bytes.await_count == rounds
    assert "still holds" in await _unsent(transport, session, LONG_MESSAGE)
    assert pane.tmux.type_input.await_count == 1


@pytest.mark.parametrize("replaces_composer", [True, False])
async def test_no_delete_goes_into_a_dialog_that_opens_before_clearing(
    monkeypatch: pytest.MonkeyPatch, replaces_composer: bool
) -> None:
    pane = Pane()
    pane.swallow_enter = True
    transport, session = _transport(pane)

    def open_dialog() -> None:
        if replaces_composer:
            pane.screen = UNKNOWN_POPUPS[1]
        else:
            # One the agent reports with the composer still on screen.
            monkeypatch.setattr(
                ClaudeCodePlugin, "pane_shows_blocking_dialog", lambda *_: True
            )

    _before_clearing(monkeypatch, transport, open_dialog)

    detail = await _unsent(transport, session, "a message to send")

    assert "send or clear it in the Terminal view" in detail
    pane.tmux.send_bytes.assert_not_called()


@pytest.mark.parametrize("swallow_enter", [False, True], ids=["submitted", "cleared"])
async def test_a_send_that_left_nothing_behind_refuses_no_later_one(
    swallow_enter: bool,
) -> None:
    pane = Pane()
    pane.swallow_enter = swallow_enter
    transport, session = _transport(pane)
    if swallow_enter:
        assert "cleared" in await _unsent(transport, session, "hello")
    else:
        await transport.send_input(session, "hello")

    # Shell mode shows no sign that an earlier text is gone.
    pane.text, pane.shell, pane.swallow_enter = "ls", True, False

    await transport.send_input(session, " -l")
    assert pane.submitted[-1] == "ls -l"


async def test_a_send_still_typing_is_not_read_as_having_left_nothing() -> None:
    pane = Pane()
    transport, session = _transport(pane)
    typing, finish = asyncio.Event(), asyncio.Event()

    async def slow_type(target: str, segments: Any, *_: Any, **__: Any) -> None:
        typing.set()
        await finish.wait()
        pane._type(target, segments)

    pane.tmux.type_input.side_effect = slow_type
    send = asyncio.create_task(transport.send_input(session, "hello"))
    await typing.wait()
    held = asyncio.create_task(transport.holds_unsubmitted_input(session))

    done, _ = await asyncio.wait({held}, timeout=0.05)
    assert not done
    finish.set()
    await send
    assert not await held


@pytest.mark.parametrize(
    "left, probed",
    [("", True), ("an unrelated new draft", False)],
    ids=["emptied-probed", "replaced-sent"],
)
async def test_the_refusal_lifts_once_the_text_is_gone(left: str, probed: bool) -> None:
    pane = Pane("someone's draft")
    pane.swallow_enter = True
    transport, session = _transport(pane)
    await _unsent(transport, session, "a message to send")
    pane.swallow_enter = False

    pane.text = left

    # A held message probes first; a direct send reads the pane itself.
    if probed:
        assert not await transport.holds_unsubmitted_input(session)
        # Forgotten: not even shell mode brings the refusal back.
        pane.shell = True
        assert not await transport.holds_unsubmitted_input(session)
        pane.shell = False
    await transport.send_input(session, "a second message")
    assert pane.submitted == [f"{left}a second message"]


@pytest.mark.parametrize("terminated", [True, False], ids=["terminate", "restart"])
async def test_what_a_gone_pane_held_is_forgotten(
    monkeypatch: pytest.MonkeyPatch, terminated: bool
) -> None:
    pane = Pane("a draft")
    pane.swallow_enter = True
    transport, session = _transport(pane)
    await _unsent(transport, session, "a message to send")
    plugin = transport._plugin

    if terminated:
        monkeypatch.setattr(plugin, "_tmux", MagicMock(terminate_session=AsyncMock()))
        monkeypatch.setattr(plugin, "drop_pending_approval", AsyncMock())
        await plugin.terminate_session(MagicMock(), session)
    else:
        # A relaunch for new settings cancels the old pane's tailer.
        await plugin._cancel_tailer(session.id)

    assert not await transport.holds_unsubmitted_input(session)


async def test_an_input_already_holding_the_message_is_not_typed_into() -> None:
    # As after a backend restart, which forgets what earlier sends left.
    pane = Pane(LONG_MESSAGE)
    transport, session = _transport(pane)

    detail = await _unsent(transport, session, LONG_MESSAGE)

    assert "still holds an earlier send's text" in detail
    pane.tmux.type_input.assert_not_called()


async def test_a_shell_prompt_left_behind_takes_no_message() -> None:
    pane = Pane("a draft")
    pane.swallow_enter = True
    transport, session = _transport(pane)
    await _unsent(transport, session, "!rm -r build")

    pane.text, pane.shell, pane.swallow_enter = "", True, False

    await _unsent(transport, session, "an ordinary message")
    assert pane.tmux.type_input.await_count == 1


async def test_a_tmux_failure_mid_send_leaves_the_text_known() -> None:
    pane = Pane()
    transport, session = _transport(pane)

    def type_then_fail(_target: str, segments: Any, *_: Any, **__: Any) -> None:
        pane.text += segments[0][0][:20]
        raise TmuxError("command too long")

    pane.tmux.type_input.side_effect = type_then_fail

    error = await _failure(transport, session, "a message long enough to be known")

    assert "command too long" in error.detail
    assert error.leftover is Leftover.LEFT
    assert await transport.holds_unsubmitted_input(session)


async def test_an_unsubmitted_answer_is_a_409_and_the_question_stays_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, runtime, auth = _build(tmp_path)
    record = make_session(runtime.settings, "s1").model_copy(
        update={
            "backend": "claude_code",
            "transport": "claude_tty",
            "status": SessionStatus.WAITING_INPUT,
        }
    )
    runtime.storage.create_session(record)
    await ask(runtime, "q1")
    pane = Pane()
    pane.swallow_enter = True
    transport, _session = _transport(pane)
    monkeypatch.setattr(runtime, "transport_for", lambda session: transport)

    async with _client(app) as client:
        response = await client.post(
            "/api/sessions/s1/answer-question",
            json={"answer": '"Q"="A"', "tool_use_id": "q1"},
            headers=auth,
        )

    assert response.status_code == 409
    assert "not submitted" in response.json()["detail"]
    assert runtime.storage.open_question_tool_use_ids("s1") == ["q1"]


def _resumable(holds_input: bool) -> tuple[ClaudeTtyTransport, MagicMock, MagicMock]:
    ready = (FIXTURES / "ready.txt").read_text()
    # The prompt is followed by a no-break space.
    typed = ready.replace('❯\xa0Try "fix typecheck errors"', "❯\xa0msg")
    assert typed != ready
    return _screen_transport(typed if holds_input else ready)


def _expect_interrupt(transport: ClaudeTtyTransport) -> ExpectedInterrupt:
    expected = ExpectedInterrupt()
    expected.arm()
    transport._plugin.expected_interrupt = MagicMock(return_value=expected)  # type: ignore[method-assign]
    return expected


@pytest.mark.parametrize("holds_input", [True, False])
async def test_resume_supersedes_an_interrupt_only_when_it_submits(
    holds_input: bool,
) -> None:
    transport, _tmux, session = _resumable(holds_input)
    expected = _expect_interrupt(transport)

    assert await transport.resume(session) is holds_input
    assert expected.unanswered is not holds_input


async def test_a_failed_resume_leaves_the_interrupt_expected() -> None:
    transport, tmux, session = _resumable(True)
    tmux.resume.side_effect = TmuxError("pane gone")
    expected = _expect_interrupt(transport)

    with pytest.raises(TmuxError):
        await transport.resume(session)
    assert expected.unanswered


async def test_the_submit_budget_outlasts_image_ingestion() -> None:
    # The TUI drops Enters while it turns pasted image paths into chips.
    pane = Pane()
    transport, session = _transport(pane)

    def ingest(*_: Any) -> None:
        pane.enters += 1
        if pane.enters == 20:
            pane.text = ""

    pane.tmux.submit.side_effect = ingest
    await transport.send_input(session, "[Image #1] msg")
    assert pane.enters == 20


async def test_a_shell_command_is_typed_behind_a_bang_and_submitted() -> None:
    pane = Pane()
    transport, session = _transport(pane)

    await transport.run_shell_command(session, "ls -l | wc -l")

    assert pane.commands == ["ls -l | wc -l"]
    assert pane.enters == 1
    assert not pane.shell
    assert pane.text == ""


async def test_a_shell_command_is_refused_while_a_dialog_is_open() -> None:
    transport, tmux, session = _screen_transport(APPROVAL)
    with pytest.raises(InputBlockedError):
        await transport.run_shell_command(session, "ls")
    _assert_untouched(tmux)


async def test_a_shell_command_is_refused_while_an_earlier_send_is_in_the_input() -> (
    None
):
    pane = Pane()
    pane.swallow_enter = True
    pane.swallow_delete = True
    transport, session = _transport(pane)
    await _failure(transport, session, "unfinished")

    with pytest.raises(InputOccupiedError):
        await transport.run_shell_command(session, "ls")
    assert pane.submitted == []
