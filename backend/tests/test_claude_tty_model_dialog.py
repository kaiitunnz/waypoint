"""Claude's safeguard dialogs on a claude_tty session: read by their structure,
raised as a question, and answered by their option key. The safeguard screens are
captures of Claude Code 2.1.358."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from claude_tty_transcripts import (
    FIXTURES,
    FedSource,
    append,
    jsonl,
    prompt,
    session_tree,
)
from test_claude_model_fallback import make_runtime
from test_claude_tty_send import Pane
from waypoint.backends.claude_tty import model_dialog, pane_dialog
from waypoint.backends.claude_tty import transport as transport_mod
from waypoint.backends.claude_tty.byte_source import LocalTranscriptByteSource
from waypoint.backends.claude_tty.plugin import ClaudeTtyPlugin, _TailerRun
from waypoint.backends.claude_tty.tailer import TranscriptTailer
from waypoint.questions import QuestionLiveness
from waypoint.refusals import RefusalError
from waypoint.schemas import (
    EventKind,
    EventRecord,
    PendingQuestionAsk,
    SessionRecord,
    SessionStatus,
)


def screen(name: str) -> str:
    return (FIXTURES / name).read_text()


POPUP = screen("model_switch_popup.txt")
PAUSED = screen("session_paused_ansi.txt")
# The popup with its free-text row highlighted: untouched, typed on, and holding
# only blanks.
TEXT_ROW = screen("model_switch_popup_text_row.txt")
TYPED_ROW = screen("model_switch_popup_free_text.txt")
BLANK_ROW = screen("model_switch_popup_blank_row.txt")
RETURNED = screen("returned_prompt_composer_ansi.txt")
IDLE = screen("fallback_idle_composer_ansi.txt")
RUNNING = screen("composer_light_queued.txt")
QUESTION = screen("fallback_question.txt")
PROMPT = "please FLAGME now"
STAY = "Stay on Opus 5.6"
SWITCH = "Switch automatically"


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(transport_mod, "_SUBMIT_POLL_SECONDS", 0)
    monkeypatch.setattr(transport_mod, "_INTERRUPT_ESC_POLL_SECONDS", 0)


# ── reading the screen ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "name, title, labels",
    [
        (name, "Model switch", [SWITCH, STAY])
        for name in (
            "model_switch_popup.txt",
            "model_switch_popup_ansi.txt",
            "model_switch_popup_narrow.txt",
            "model_switch_popup_free_text.txt",
        )
    ]
    + [
        (
            name,
            "Session paused",
            ["Switch to Opus 5", "Edit prompt and retry with Opus 5.6"],
        )
        for name in (
            "session_paused.txt",
            "session_paused_ansi.txt",
            "session_paused_narrow.txt",
        )
    ],
)
def test_the_dialogs_are_read_with_their_choices(
    name: str, title: str, labels: list[str]
) -> None:
    assert pane_dialog.classify(screen(name)) is pane_dialog.PaneScreen.MODEL_DIALOG
    dialog = pane_dialog.parse_model_dialog(screen(name))

    assert dialog is not None
    assert dialog.title == title
    assert [option.label for option in dialog.options] == labels
    assert dialog.text.startswith("Opus 5.6's safeguards flagged this message.")
    assert "\x1b" not in dialog.text


@pytest.mark.parametrize(
    "names",
    [
        (
            "model_switch_popup.txt",
            "model_switch_popup_ansi.txt",
            "model_switch_popup_narrow.txt",
            "model_switch_popup_free_text.txt",
            "model_switch_popup_text_row.txt",
            "model_switch_popup_blank_row.txt",
        ),
        (
            "session_paused.txt",
            "session_paused_ansi.txt",
            "session_paused_narrow.txt",
        ),
    ],
    ids=["popup", "paused"],
)
def test_a_dialog_keeps_its_identity_however_it_is_drawn(
    names: tuple[str, ...],
) -> None:
    dialogs = [pane_dialog.parse_model_dialog(screen(name)) for name in names]

    assert all(dialogs)
    assert len({d.identity for d in dialogs if d is not None}) == 1


@pytest.mark.parametrize(
    "name, expected",
    [
        ("fallback_question.txt", pane_dialog.PaneScreen.QUESTION),
        ("fallback_approval.txt", pane_dialog.PaneScreen.APPROVAL),
        ("fallback_model_picker.txt", pane_dialog.PaneScreen.MODEL_SELECTOR),
        ("fallback_idle_composer_ansi.txt", pane_dialog.PaneScreen.OTHER),
        ("returned_prompt_composer_ansi.txt", pane_dialog.PaneScreen.OTHER),
    ],
)
def test_screens_under_the_switch_notice_are_no_dialog(
    name: str, expected: pane_dialog.PaneScreen
) -> None:
    assert pane_dialog.classify(screen(name)) is expected
    assert pane_dialog.parse_model_dialog(screen(name)) is None


def test_the_switch_notice_changes_no_question_screen() -> None:
    notice = [line for line in QUESTION.splitlines() if "safeguards flagged" in line]
    spliced = "\n".join([*notice, "  Switched to Opus 5.", ""])
    questions = sorted(FIXTURES.glob("question_*.txt"))

    assert notice and questions
    for path in questions:
        captured = path.read_text()
        assert pane_dialog.classify(spliced + captured) is pane_dialog.classify(
            captured
        ), path.name


# The popup's choices as a command, a plan or a question may quote them.
QUOTED_CHOICES = (
    "  ❯ 1. Switch automatically\n"
    "       Continue on Opus 5 now, and switch without asking from now on\n"
)


@pytest.mark.parametrize(
    "name, before, expected",
    [
        ("fallback_approval.txt", " touch probe-file.txt", "APPROVAL"),
        ("plan_approval_2_1_345.txt", "   Would you like to proceed?", "PLAN"),
        ("fallback_question.txt", "  ❯ 1. Red", "QUESTION"),
    ],
    ids=["approval", "plan", "question"],
)
def test_a_dialog_quoting_the_popups_choices_is_still_itself(
    name: str, before: str, expected: str
) -> None:
    captured = screen(name)
    assert before in captured
    quoted = captured.replace(before, QUOTED_CHOICES + before, 1)

    assert pane_dialog.classify(quoted) is pane_dialog.PaneScreen[expected]


def test_a_popup_with_its_title_scrolled_off_is_not_a_question() -> None:
    clipped = POPUP[POPUP.index("  ❯ 1. Switch automatically") :]

    assert pane_dialog.classify(clipped) is pane_dialog.PaneScreen.MODEL_DIALOG
    assert pane_dialog.parse_model_dialog(clipped) is None


@pytest.mark.parametrize(
    "captured, on_text_row",
    [
        (POPUP, False),
        (POPUP.replace("❯ 1.", "  1.").replace("  2. Stay", "❯ 2. Stay"), False),
        (PAUSED, False),
        (TEXT_ROW, True),
        (TYPED_ROW, True),
        (BLANK_ROW, True),
    ],
    ids=["first", "second", "paused", "text-row", "typed-on", "blank"],
)
def test_the_highlight_tells_whether_the_text_row_takes_the_keys(
    captured: str, on_text_row: bool
) -> None:
    dialog = pane_dialog.parse_model_dialog(captured)

    assert dialog is not None
    assert dialog.on_text_row is on_text_row


# ── answers and returned text ─────────────────────────────────────────────────


def card_for(labels: list[str]) -> EventRecord:
    question = {"question": "Flagged?", "options": [{"label": x} for x in labels]}
    return EventRecord(
        session_id="s1",
        ts=datetime.now(UTC),
        kind=EventKind.TOOL_CALL,
        text="",
        metadata={"payload": {"input": {"questions": [question]}}},
        sequence=1,
    )


@pytest.mark.parametrize(
    "answer, answers",
    [
        (STAY, None),
        (f'"Flagged?"="{STAY}"', None),
        ("ignored", [{"question": "Flagged?", "answer": STAY}]),
    ],
    ids=["label", "quoted", "structured"],
)
def test_an_answer_picks_a_listed_option(
    answer: str, answers: list[dict[str, Any]] | None
) -> None:
    card = card_for([SWITCH, STAY])

    assert model_dialog.chosen_option(card, answer, answers) == 2


@pytest.mark.parametrize(
    "answer, answers",
    [
        ("do something else", None),
        (STAY, [{"question": "Flagged?", "answer": STAY, "notes": "and wait"}]),
        (STAY, [{"answer": STAY}, {"answer": SWITCH}]),
    ],
    ids=["free-text", "notes", "two"],
)
def test_an_answer_outside_the_options_is_refused(
    answer: str, answers: list[dict[str, Any]] | None
) -> None:
    with pytest.raises(HTTPException) as refused:
        model_dialog.chosen_option(card_for([SWITCH, STAY]), answer, answers)

    assert refused.value.status_code == 400


def composer(name: str) -> pane_dialog.ComposerInput:
    drawn = pane_dialog.composer_input(screen(name))
    assert drawn is not None
    return drawn


@pytest.mark.parametrize(
    "name, prompts, returned",
    [
        ("returned_prompt_composer_ansi.txt", [PROMPT], PROMPT),
        ("returned_prompt_composer_ansi.txt", ["an earlier one", PROMPT], PROMPT),
        ("returned_prompt_composer_ansi.txt", ["something else entirely"], None),
        ("returned_prompt_composer_ansi.txt", [], None),
        ("fallback_idle_composer_ansi.txt", [PROMPT], None),
    ],
    ids=["one", "latest", "other-message", "unknown-turn", "empty"],
)
def test_returned_input_is_the_turns_message(
    name: str, prompts: list[str], returned: str | None
) -> None:
    assert model_dialog.returned_input(composer(name), prompts) == returned


def test_a_message_edited_in_the_box_is_not_the_returned_one() -> None:
    edited = pane_dialog.ComposerInput(False, (f"{PROMPT}, kindly",), ("", ""))

    assert model_dialog.returned_input(edited, [PROMPT]) is None


# ── the card ──────────────────────────────────────────────────────────────────


class Claude:
    """A claude_tty session whose pane shows ``shown``."""

    def __init__(self, tmp_path: Path) -> None:
        self.runtime = make_runtime(tmp_path)
        self.shown = POPUP
        # What the pane shows once it has taken a key.
        self.after_key: str | None = None
        self.tmux = MagicMock()
        self.tmux.capture_snapshot = AsyncMock(side_effect=lambda *_: self.shown)
        self.tmux.send_input = AsyncMock(side_effect=self._key)
        self.tmux.send_bytes = AsyncMock(side_effect=self._key)
        self.runtime.tmux = self.tmux
        plugin = self.runtime.registry.for_transport("claude_tty")
        assert isinstance(plugin, ClaudeTtyPlugin)
        # The plugin outlives a test, with what an earlier one left pending.
        plugin._pending_approvals.pop("s1", None)
        self.plugin = plugin
        self.tailer = self.new_tailer()

    def _key(self, *_: Any, **__: Any) -> None:
        if self.after_key is not None:
            self.shown = self.after_key

    def new_tailer(self, *, start_at_end: bool = False) -> TranscriptTailer:
        """What a backend restart leaves: a tailer that remembers nothing."""
        tailer = TranscriptTailer(
            session_id="s1",
            source=LocalTranscriptByteSource("/nonexistent", "thread-1", None),
            runtime=self.runtime,
            plugin=self.plugin,
            start_at_end=start_at_end,
        )
        self.plugin._tailers["s1"] = _TailerRun(tailer, MagicMock())
        return tailer

    async def read(self, *records: dict[str, Any]) -> None:
        """Hand the tailer a transcript holding ``records``."""
        source = FedSource()
        source.feed(jsonl(*records))
        self.tailer._source = source
        await self.tailer._drain()

    async def poll(self, shown: str | None = None, times: int = 2) -> None:
        if shown is not None:
            self.shown = shown
        for _ in range(times):
            await self.tailer.dialogs.poll()

    async def raise_card(self, shown: str = POPUP) -> str:
        self.tailer.dialogs.models.note_prompt("p1", PROMPT, queued=False)
        await self.poll(shown)
        [tool_use_id] = self.open
        return tool_use_id

    async def answer(self, label: str, tool_use_id: str) -> SessionRecord:
        return await self.runtime.answer_question("s1", label, tool_use_id, None)

    @property
    def session(self) -> SessionRecord:
        return self.runtime.get_session("s1")

    @property
    def open(self) -> list[str]:
        return self.runtime.storage.open_question_tool_use_ids("s1")

    @property
    def cards(self) -> list[EventRecord]:
        return [
            event
            for event in self.runtime.storage.list_events("s1")
            if model_dialog.is_model_dialog(event)
        ]

    @property
    def notes(self) -> list[str]:
        return [
            event.text
            for event in self.runtime.storage.list_events("s1")
            if event.kind is EventKind.SYSTEM_NOTE
        ]


@pytest.fixture
def claude(tmp_path: Path) -> Claude:
    return Claude(tmp_path)


async def test_a_dialog_is_raised_once_as_a_question(claude: Claude) -> None:
    await claude.poll(POPUP, times=1)
    assert claude.open == []

    await claude.poll(times=4)

    assert len(claude.cards) == 1
    assert claude.session.status is SessionStatus.WAITING_INPUT
    assert not claude.session.awaiting_answer
    [ask] = (await claude.runtime.asks.snapshot()).items
    assert isinstance(ask, PendingQuestionAsk)
    assert ask.availability == "actionable"
    [prompt] = ask.question.questions
    assert prompt.options_only
    assert [option.label for option in prompt.options] == [SWITCH, STAY]
    assert claude.tmux.send_bytes.await_count == 0


async def test_an_answer_presses_the_options_digit(claude: Claude) -> None:
    tool_use_id = await claude.raise_card()
    claude.after_key = RUNNING

    await claude.answer(SWITCH, tool_use_id)

    claude.tmux.send_input.assert_awaited_once_with("%0", "1", submit=False)
    assert claude.open == []
    await claude.poll()
    assert len(claude.cards) == 1


@pytest.mark.parametrize("cancels", [False, True], ids=["answer", "cancel"])
async def test_a_reply_after_the_terminal_stopped_the_turn_is_refused(
    claude: Claude, cancels: bool
) -> None:
    tool_use_id = await claude.raise_card()
    claude.shown = RETURNED

    with pytest.raises(HTTPException) as refused:
        if cancels:
            await claude.runtime.cancel_question("s1", tool_use_id)
        else:
            await claude.answer(SWITCH, tool_use_id)

    assert refused.value.status_code == 400
    claude.tmux.send_input.assert_not_called()
    claude.tmux.send_bytes.assert_not_called()
    # The turn still settles, with the message Claude returned noted.
    await claude.poll(times=4)
    assert claude.open == []
    assert claude.session.status is SessionStatus.IDLE
    assert claude.notes[-1].endswith(f":\n{PROMPT}")
    assert model_dialog.RETURNED_INPUT_KEY in claude.session.transport_state


async def test_a_new_dialog_is_not_answered_by_the_old_card(claude: Claude) -> None:
    tool_use_id = await claude.raise_card()
    claude.shown = PAUSED

    with pytest.raises(HTTPException):
        await claude.answer(SWITCH, tool_use_id)

    claude.tmux.send_input.assert_not_called()


async def test_staying_ends_the_turn_and_hands_the_message_back(
    claude: Claude,
) -> None:
    tool_use_id = await claude.raise_card()
    claude.after_key = RETURNED

    await claude.answer(STAY, tool_use_id)

    claude.tmux.send_input.assert_awaited_once_with("%0", "2", submit=False)
    assert claude.session.status is SessionStatus.IDLE
    assert claude.notes[-1].endswith(f":\n{PROMPT}")
    assert claude.runtime.storage.list_events("s1")[-1].metadata["visibility"] == (
        "important"
    )
    assert claude.runtime.questions.take_handed_back("s1") == PROMPT
    assert claude.runtime.questions.take_handed_back("s1") is None
    assert model_dialog.RETURNED_INPUT_KEY in claude.session.transport_state


@pytest.mark.parametrize(
    "held, deleted", [(PROMPT, True), (f"{PROMPT}, kindly", False)]
)
async def test_the_next_send_removes_only_the_returned_message(
    claude: Claude, held: str, deleted: bool
) -> None:
    tool_use_id = await claude.raise_card()
    claude.after_key = RETURNED
    await claude.answer(STAY, tool_use_id)
    pane = Pane(held)
    claude.runtime.tmux = pane.tmux

    await claude.runtime.transport_for(claude.session).send_input(
        claude.session, "next message"
    )

    assert bool(pane.deletions) is deleted
    if deleted:
        assert pane.submitted == ["next message"]
    assert model_dialog.RETURNED_INPUT_KEY not in claude.session.transport_state


@pytest.mark.parametrize(
    "shown", [TEXT_ROW, TYPED_ROW, BLANK_ROW], ids=["empty", "typed", "blank"]
)
async def test_an_answer_is_refused_while_the_terminal_is_on_the_text_row(
    claude: Claude, shown: str
) -> None:
    tool_use_id = await claude.raise_card()
    claude.shown = shown

    with pytest.raises(HTTPException) as refused:
        await claude.answer(STAY, tool_use_id)

    assert refused.value.status_code == 400
    assert refused.value.detail == (
        'the terminal is on "Type something else"; '
        "choose another row there, or cancel the question"
    )
    assert isinstance(refused.value, RefusalError)
    assert refused.value.code == "request-in-terminal"
    claude.tmux.send_input.assert_not_called()
    await claude.poll()
    assert claude.open == [tool_use_id]
    # Off the row again, the same card takes the answer.
    claude.shown, claude.after_key = POPUP, RUNNING
    await claude.answer(SWITCH, tool_use_id)
    claude.tmux.send_input.assert_awaited_once_with("%0", "1", submit=False)


async def test_cancel_works_from_the_text_row(claude: Claude) -> None:
    tool_use_id = await claude.raise_card()
    claude.shown, claude.after_key = TYPED_ROW, IDLE

    await claude.runtime.cancel_question("s1", tool_use_id)

    claude.tmux.send_bytes.assert_awaited_once_with("%0", b"\x1b")
    assert claude.open == []
    assert claude.session.status is SessionStatus.IDLE


@pytest.mark.parametrize("cancels", [False, True], ids=["answer", "cancel"])
async def test_an_interrupt_during_a_reply_sends_no_key_of_it(
    claude: Claude, cancels: bool
) -> None:
    tool_use_id = await claude.raise_card()
    interrupted = False

    async def capture(*_: Any) -> str:
        nonlocal interrupted
        shown = claude.shown
        if not interrupted:
            interrupted = True
            claude.after_key = IDLE
            await claude.runtime.interrupt("s1")
        return shown

    claude.tmux.capture_snapshot.side_effect = capture

    with pytest.raises(HTTPException) as refused:
        if cancels:
            await claude.runtime.cancel_question("s1", tool_use_id)
        else:
            await claude.answer(SWITCH, tool_use_id)

    assert refused.value.status_code == 400
    claude.tmux.send_input.assert_not_called()
    # The interrupt's own Esc alone.
    claude.tmux.send_bytes.assert_awaited_once_with("%0", b"\x1b")
    # What the runtime's flusher does once the reply is over.
    await claude.runtime.questions.reconcile("s1")
    assert claude.open == []
    assert claude.notes == [
        "Sent interrupt",
        "Question closed: the agent is no longer waiting for an answer",
    ]


async def test_cancel_presses_escape_and_ends_the_turn(claude: Claude) -> None:
    tool_use_id = await claude.raise_card(PAUSED)
    claude.after_key = IDLE

    await claude.runtime.cancel_question("s1", tool_use_id)

    claude.tmux.send_bytes.assert_awaited_once_with("%0", b"\x1b")
    assert claude.open == []
    assert claude.session.status is SessionStatus.IDLE


async def test_an_answer_in_the_terminal_that_goes_on_closes_the_card(
    claude: Claude,
) -> None:
    await claude.raise_card()

    await claude.poll(RUNNING)

    assert claude.open == []
    assert claude.session.status is SessionStatus.RUNNING


async def test_an_answer_in_the_terminal_that_stops_goes_idle(
    claude: Claude,
) -> None:
    await claude.raise_card()

    await claude.poll(RETURNED, times=4)

    assert claude.open == []
    assert claude.session.status is SessionStatus.IDLE
    assert claude.notes[-1].endswith(f":\n{PROMPT}")


@pytest.mark.parametrize(
    "asked",
    ["fallback_approval.txt", "plan_approval_2_1_345.txt"],
    ids=["approval", "plan"],
)
async def test_an_approval_in_place_of_the_dialog_closes_the_card(
    claude: Claude, asked: str
) -> None:
    await claude.raise_card()

    await claude.poll(screen(asked), times=5)

    assert claude.open == []
    assert claude.notes == ["Question closed: answered in the terminal"]
    [request] = [
        event
        for event in claude.runtime.storage.list_events("s1")
        if event.kind is EventKind.APPROVAL_REQUEST
    ]
    assert claude.session.status is SessionStatus.WAITING_INPUT


async def test_a_tailer_started_late_reads_the_turns_messages(
    claude: Claude, tmp_path: Path
) -> None:
    source, transcript = session_tree(tmp_path)
    append(transcript, typed("a", PROMPT))
    claude.tailer = claude.new_tailer(start_at_end=True)
    claude.tailer._source = source
    await claude.tailer._drain()

    await claude.poll(POPUP)

    [card] = claude.cards
    assert card.metadata[model_dialog.MODEL_DIALOG_KEY]["prompts"] == [["a", PROMPT]]


OVERLAY = screen("model_selector_2_1_345.txt")


@pytest.fixture
async def overlaid(claude: Claude) -> Claude:
    """A dialog answered in the terminal, with an overlay left up until its card
    closed."""
    await claude.raise_card()
    await claude.poll(OVERLAY, times=31)
    assert claude.open == []
    assert claude.session.status is SessionStatus.WAITING_INPUT
    return claude


async def assert_watch_over(claude: Claude) -> None:
    """A later idle composer leaves the session as it is."""
    await claude.runtime.update_session_fields("s1", status=SessionStatus.RUNNING)
    await claude.poll(IDLE, times=4)

    assert claude.session.status is SessionStatus.RUNNING


async def test_a_stopped_turn_is_settled_once_the_overlay_closes(
    overlaid: Claude,
) -> None:
    await overlaid.poll(RETURNED, times=4)

    assert overlaid.session.status is SessionStatus.IDLE
    assert overlaid.notes[-1].endswith(f":\n{PROMPT}")
    assert model_dialog.RETURNED_INPUT_KEY in overlaid.session.transport_state
    assert overlaid.notes.count("Question closed: answered in the terminal") == 1
    await assert_watch_over(overlaid)


async def test_a_turn_that_went_on_is_running_once_the_overlay_closes(
    overlaid: Claude,
) -> None:
    await overlaid.poll(RUNNING)

    assert overlaid.session.status is SessionStatus.RUNNING
    assert model_dialog.RETURNED_INPUT_KEY not in overlaid.session.transport_state
    await assert_watch_over(overlaid)


async def test_a_send_after_the_overlay_removes_the_returned_message(
    overlaid: Claude,
) -> None:
    pane = Pane(PROMPT)
    overlaid.runtime.tmux = pane.tmux

    await overlaid.runtime.transport_for(overlaid.session).send_input(
        overlaid.session, "next message"
    )

    assert pane.submitted == ["next message"]


async def test_a_new_tailer_adopts_the_card_without_a_second_one(
    claude: Claude,
) -> None:
    tool_use_id = await claude.raise_card()
    claude.tailer = claude.new_tailer()
    liveness = claude.runtime.questions.liveness

    assert liveness(claude.session, [tool_use_id])[tool_use_id] == "unavailable"
    await claude.poll(times=4)

    assert liveness(claude.session, [tool_use_id])[tool_use_id] == "actionable"
    assert claude.open == [tool_use_id]
    assert len(claude.cards) == 1


async def test_a_new_tailer_closes_the_card_of_a_dialog_that_has_gone(
    claude: Claude,
) -> None:
    await claude.raise_card()
    claude.tailer = claude.new_tailer()

    await claude.poll(IDLE, times=4)

    assert claude.open == []
    assert claude.session.status is SessionStatus.IDLE


async def test_an_agents_question_in_a_flagged_turn_is_dismissed_as_ever(
    claude: Claude,
) -> None:
    await claude.poll(QUESTION)

    assert claude.cards == []
    claude.tmux.send_bytes.assert_awaited_once_with("%0", b"\x1b")


def typed(record_id: str, text: str, source: str = "typed") -> dict[str, Any]:
    return prompt(
        text,
        uuid=record_id,
        timestamp="2026-07-29T12:00:00.000Z",
        origin={"kind": "human"},
        promptSource=source,
    )


@pytest.mark.parametrize(
    "records, kept, returned",
    [
        # A stopped turn records no end, so the next message replaces the kept ones.
        ([typed("a", "an abandoned message"), typed("b", PROMPT)], ["b"], PROMPT),
        (
            [typed("a", "please"), typed("b", "FLAGME now", "queued")],
            ["a", "b"],
            "please\nFLAGME now",
        ),
    ],
    ids=["after-a-stopped-turn", "queued"],
)
async def test_the_tailer_gives_the_watcher_the_turns_messages(
    claude: Claude, records: list[dict[str, Any]], kept: list[str], returned: str
) -> None:
    await claude.read(*records)
    await claude.poll(POPUP)
    [card] = claude.cards
    claude.after_key = RETURNED

    await claude.answer(STAY, card.metadata["tool_use_id"])

    assert [i for i, _ in card.metadata[model_dialog.MODEL_DIALOG_KEY]["prompts"]] == (
        kept
    )
    assert claude.runtime.questions.take_handed_back("s1") == returned


async def test_a_command_the_cli_runs_leaves_the_turns_messages(claude: Claude) -> None:
    context = {
        "type": "system",
        "subtype": "local_command",
        "uuid": "c",
        "timestamp": "2026-07-29T12:00:01.000Z",
        "content": "<command-name>/context</command-name>\n"
        "<command-message>context</command-message>\n<command-args></command-args>",
    }
    await claude.read(typed("a", PROMPT), context)
    await claude.poll(POPUP)
    [card] = claude.cards
    claude.after_key = RETURNED

    await claude.answer(STAY, card.metadata["tool_use_id"])

    assert claude.runtime.questions.take_handed_back("s1") == PROMPT


@pytest.mark.parametrize("queued", [False, True], ids=["sent", "queued"])
async def test_a_message_with_an_image_is_one_of_the_turns_messages(
    claude: Claude, queued: bool
) -> None:
    # A pasted image makes the record a list of blocks, the chip in its text.
    blocks: list[dict[str, Any]] = [
        {"type": "text", "text": "[Image #1] please FLAGME now"},
        {"type": "image", "source": {}},
    ]
    record = typed("b", "")
    record["message"]["content"] = blocks
    if queued:
        record = {
            "type": "attachment",
            "uuid": "b",
            "timestamp": record["timestamp"],
            "attachment": {
                "type": "queued_command",
                "prompt": blocks,
                "origin": {"kind": "human"},
            },
        }
    await claude.read(typed("a", "an abandoned message"), record)
    await claude.poll(POPUP)
    [card] = claude.cards

    prompts = card.metadata[model_dialog.MODEL_DIALOG_KEY]["prompts"]
    assert prompts[-1] == ["b", "[Image #1] please FLAGME now"]
    assert len(prompts) == (2 if queued else 1)


async def test_a_returned_image_message_says_to_attach_it_again(
    claude: Claude,
) -> None:
    text = "[Image #1] please FLAGME now"
    assert PROMPT in RETURNED
    claude.tailer.dialogs.models.note_prompt("p1", text, queued=False)
    await claude.poll(POPUP)
    [tool_use_id] = claude.open
    # Claude numbers the chip anew as it puts the message back.
    claude.after_key = RETURNED.replace(PROMPT, "[Image #2] please FLAGME now")

    await claude.answer(STAY, tool_use_id)

    assert claude.notes[-1].endswith(f"(attach its image again to resend it):\n{text}")


async def test_a_turn_end_leaves_a_waiting_dialog_waiting(claude: Claude) -> None:
    await claude.raise_card()

    await claude.runtime.update_session_fields("s1", status=SessionStatus.IDLE)

    assert claude.session.status is SessionStatus.WAITING_INPUT
    assert not claude.session.awaiting_answer


async def test_a_dialog_still_drawn_after_its_answer_raises_no_second_card(
    claude: Claude,
) -> None:
    tool_use_id = await claude.raise_card()

    await claude.answer(SWITCH, tool_use_id)
    await claude.poll(times=3)

    assert len(claude.cards) == 1


async def test_a_send_settles_a_turn_the_terminal_stopped(claude: Claude) -> None:
    await claude.raise_card()
    pane = Pane(PROMPT)
    claude.runtime.tmux = pane.tmux

    await claude.runtime.transport_for(claude.session).send_input(
        claude.session, "next message"
    )

    assert claude.open == []
    assert pane.deletions
    assert pane.submitted == ["next message"]


async def test_a_copy_of_the_card_is_not_adopted(claude: Claude) -> None:
    tool_use_id = await claude.raise_card()
    fork = claude.session.model_copy(update={"id": "s2"})
    claude.runtime.storage.create_session(fork)
    claude.runtime.storage.clone_events("s1", "s2")
    models = model_dialog.ModelDialogWatcher("s2", claude.runtime)

    await models.poll(pane_dialog.PaneScreen.OTHER, IDLE)

    assert models.liveness(tool_use_id) is QuestionLiveness.CLOSED


async def test_a_dialog_taller_than_the_pane_is_read_and_answered_from_scrollback(
    claude: Claude,
) -> None:
    short, deep = (
        screen("session_paused_short.txt"),
        screen("session_paused_short_deep.txt"),
    )
    assert pane_dialog.classify(short) is pane_dialog.PaneScreen.OTHER
    claude.tmux.capture_snapshot.side_effect = lambda pane, start_line=None: (
        deep if start_line else short
    )

    await claude.poll()
    [tool_use_id] = claude.open
    await claude.answer("Switch to Opus 5", tool_use_id)

    claude.tmux.send_input.assert_awaited_once_with("%0", "1", submit=False)


async def test_an_interrupt_before_the_redraw_raises_no_second_card(
    claude: Claude,
) -> None:
    await claude.raise_card()

    await claude.runtime.interrupt("s1")
    await claude.poll()

    assert claude.open == []
    assert len(claude.cards) == 1


async def test_an_interrupt_with_no_dialog_notes_only_itself(claude: Claude) -> None:
    await claude.poll(RUNNING)
    claude.after_key = IDLE

    await claude.runtime.interrupt("s1")

    assert claude.notes == ["Sent interrupt"]


async def test_an_interrupt_closes_the_card(claude: Claude) -> None:
    await claude.raise_card()
    claude.after_key = IDLE

    await claude.runtime.interrupt("s1")

    assert claude.open == []
