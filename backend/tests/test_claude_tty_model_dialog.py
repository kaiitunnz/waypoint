"""Claude's safeguard dialogs on a claude_tty session: read by their structure,
raised as a question, and answered by their option key. The screens are captures
of Claude Code 2.1.358."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from claude_tty_transcripts import FIXTURES
from test_claude_tty_send import Pane
from waypoint.backends.claude_tty import model_dialog, pane_dialog
from waypoint.backends.claude_tty import transport as transport_mod
from waypoint.backends.claude_tty.byte_source import LocalTranscriptByteSource
from waypoint.backends.claude_tty.plugin import ClaudeTtyPlugin, _TailerRun
from waypoint.backends.claude_tty.tailer import TranscriptTailer
from waypoint.runtime import SessionRuntime
from waypoint.schemas import (
    EventKind,
    EventRecord,
    PendingQuestionAsk,
    SessionRecord,
    SessionSource,
    SessionStatus,
)
from waypoint.settings import Settings
from waypoint.storage import Storage


def screen(name: str) -> str:
    return (FIXTURES / name).read_text()


POPUP = screen("model_switch_popup.txt")
PAUSED = screen("session_paused_ansi.txt")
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
    "name, kind, labels",
    [
        (name, pane_dialog.ModelDialogKind.SWITCH, [SWITCH, STAY])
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
            pane_dialog.ModelDialogKind.PAUSED,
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
    name: str, kind: pane_dialog.ModelDialogKind, labels: list[str]
) -> None:
    assert pane_dialog.classify(screen(name)) is pane_dialog.PaneScreen.MODEL_DIALOG
    dialog = pane_dialog.parse_model_dialog(screen(name))

    assert dialog is not None
    assert dialog.kind is kind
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


def test_a_popup_with_its_title_scrolled_off_is_not_a_question() -> None:
    clipped = POPUP[POPUP.index("  ❯ 1. Switch automatically") :]

    assert pane_dialog.classify(clipped) is pane_dialog.PaneScreen.MODEL_DIALOG
    assert pane_dialog.parse_model_dialog(clipped) is None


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
        ("returned_prompt_composer_ansi.txt", [], PROMPT),
        ("fallback_idle_composer_ansi.txt", [PROMPT], None),
    ],
    ids=["one", "latest", "edited", "unknown-turn", "empty"],
)
def test_returned_input_is_the_turns_message(
    name: str, prompts: list[str], returned: str | None
) -> None:
    assert model_dialog.returned_input(composer(name), prompts) == returned


# ── the card ──────────────────────────────────────────────────────────────────


class Claude:
    """A claude_tty session whose pane shows ``shown``."""

    def __init__(self, tmp_path: Path) -> None:
        settings = Settings(data_dir=tmp_path / "data")
        settings.ensure_dirs()
        self.runtime = SessionRuntime(settings, Storage(settings.database_path))
        session_dir = settings.sessions_dir / "s1"
        session_dir.mkdir(parents=True, exist_ok=True)
        now = datetime.now(UTC)
        self.runtime.storage.create_session(
            SessionRecord(
                id="s1",
                backend="claude_code",
                source=SessionSource.MANAGED,
                transport="claude_tty",
                title="tty",
                cwd="/tmp",
                status=SessionStatus.RUNNING,
                created_at=now,
                updated_at=now,
                last_event_at=now,
                model="opus",
                transport_state={"tmux_pane": "%0", "thread_id": "thread-1"},
                raw_log_path=str(session_dir / "raw.log"),
                structured_log_path=str(session_dir / "events.jsonl"),
            )
        )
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
        self.plugin = plugin
        self.tailer = self.new_tailer()

    def _key(self, *_: Any, **__: Any) -> None:
        if self.after_key is not None:
            self.shown = self.after_key

    def new_tailer(self) -> TranscriptTailer:
        """What a backend restart leaves: a tailer that remembers nothing."""
        tailer = TranscriptTailer(
            session_id="s1",
            source=LocalTranscriptByteSource("/nonexistent", "thread-1", None),
            runtime=self.runtime,
            plugin=self.plugin,
        )
        self.plugin._tailers["s1"] = _TailerRun(tailer, MagicMock())
        return tailer

    async def poll(self, shown: str | None = None, times: int = 2) -> None:
        if shown is not None:
            self.shown = shown
        for _ in range(times):
            await self.tailer.dialogs.poll()

    async def raise_card(self, shown: str = POPUP) -> str:
        self.tailer.dialogs.models.note_prompt("p1", PROMPT)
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


async def test_an_interrupt_closes_the_card(claude: Claude) -> None:
    await claude.raise_card()
    claude.after_key = IDLE

    await claude.runtime.interrupt("s1")

    assert claude.open == []
