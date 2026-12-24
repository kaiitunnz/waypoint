"""Claude's safeguard dialogs as questions.

The dialog is read off the pane and raised as an ``AskUserQuestion`` card. The
card is answerable while the pane still shows that dialog, and it is the durable
record of what waits there, so a new tailer adopts it. An answer that stops the
turn leaves the message in Claude's input box, which this settles.
"""

import logging
import uuid
from typing import TYPE_CHECKING, Any, NamedTuple

from fastapi import HTTPException, status

from waypoint.backends.claude_tty import pane_dialog
from waypoint.backends.events import (
    INTERACTION_METADATA_KEY,
    InteractionChoice,
    InteractionEnvelope,
    mark_important,
)
from waypoint.backends.pane_text import compact_as_typed, strip_whitespace
from waypoint.questions import ASK_USER_QUESTION_TOOL, QUESTION_PARKS_TURN_KEY
from waypoint.schemas import EventKind, EventRecord, SessionStatus

if TYPE_CHECKING:
    from waypoint.runtime import SessionRuntime

log = logging.getLogger("waypoint.backends.claude_tty")

# What every dialog card's request id starts with, so liveness needs no lookup.
MODEL_DIALOG_ID_PREFIX = "claude-dialog-"
# The card's metadata naming the dialog it was raised for.
MODEL_DIALOG_KEY = "claude_dialog"
# The ``transport_state`` entry holding the fingerprint of the text Claude
# returned to its input box, which the next send removes.
RETURNED_INPUT_KEY = "returned_input"

# Scrollback read when a dialog's title is above the screen.
DEEP_CAPTURE_LINE = -2000
_METHOD = "pane.model_dialog"
# Consecutive identical captures before a card is raised.
_STABLE_TICKS = 2
# Polls without the dialog before its card closes, and with an idle composer
# before the turn counts as stopped.
_CLEARED_POLLS = 2
# Polls after which a dialog still drawn after its answer is raised again.
_LOST_REPLY_POLLS = 5
# The most polls spent waiting to see whether a turn stopped or went on.
_STOP_WATCH_POLLS = 30
_ANSWERED_IN_TERMINAL = "Question closed: answered in the terminal"
# The most messages of one turn that are kept.
_TURN_PROMPTS = 8


class TurnPrompt(NamedTuple):
    """A message of the running turn."""

    # Its transcript record's id.
    record_id: str
    # The message as typed.
    text: str


def is_model_dialog(event: EventRecord) -> bool:
    return MODEL_DIALOG_KEY in event.metadata


def dialog_identity(dialog: pane_dialog.ModelDialog, prompt_id: str | None) -> str:
    """Which dialog this is: what it asks, and the message it was raised over."""
    return f"{dialog.identity}:{prompt_id or ''}"


def _open_cards(runtime: "SessionRuntime", session_id: str) -> list[EventRecord]:
    return [
        event
        for event in runtime.storage.open_question_events(session_id)
        if is_model_dialog(event)
    ]


async def close_cards(runtime: "SessionRuntime", session_id: str, note: str) -> None:
    for event in _open_cards(runtime, session_id):
        await runtime.questions.close(
            session_id, str(event.metadata["tool_use_id"]), note
        )


def chosen_option(
    event: EventRecord, answer: str, answers: list[dict[str, Any]] | None
) -> int:
    """The number of the option an answer picks. Clients send the label alone
    in ``answers`` or ``answer``, or as ``"<question>"="<label>"``; anything else
    is refused, as Claude takes no free text here."""
    question = event.metadata["payload"]["input"]["questions"][0]
    picks = [answer.strip()]
    if answers:
        if any(entry.get("notes") for entry in answers):
            picks = []
        else:
            picks = [str(entry.get("answer") or "").strip() for entry in answers]
    if len(picks) == 1:
        for number, option in enumerate(question["options"], start=1):
            label = option["label"]
            if picks[0] == label or picks[0] == f'"{question["question"]}"="{label}"':
                return number
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="answer this question with one of its options",
    )


def returned_input(
    composer: pane_dialog.ComposerInput, prompts: list[str]
) -> str | None:
    """The text Claude put back in its input box, given the messages of the turn
    it stopped. None unless the box holds just those, so that what a person typed
    there is never taken for it."""
    if not (prompts and composer.holds_input) or composer.shell:
        return None
    visible = strip_whitespace("".join(composer.rows))
    # A message with a queued one after it comes back as both.
    for start in range(len(prompts)):
        text = "\n".join(prompts[start:])
        if compact_as_typed(text) == visible:
            return text
    if composer.overflows or any(map(pane_dialog.holds_chip, composer.rows)):
        return "\n".join(prompts)
    return None


class ModelDialogWatcher:
    """One session's dialog card, driven by the tailer's pane polls."""

    def __init__(self, session_id: str, runtime: "SessionRuntime") -> None:
        self._session_id = session_id
        self._runtime = runtime
        # The card whose dialog is being tracked.
        self._held: str | None = None
        # Whether the pane has been read at all.
        self._looked = False
        # The dialog the last capture showed, and for how many captures running.
        self._stable_identity: str | None = None
        self._stable_count = 0
        # The dialog just replied to, until the pane redraws.
        self._replied: str | None = None
        # Polls that have still drawn it since.
        self._replied_polls = 0
        # Polls since the dialog left the pane with its card still open.
        self._gone_polls = 0
        # The polls among those that showed an idle composer.
        self._idle_polls = 0
        # The turn's messages, newest last.
        self._prompts: list[TurnPrompt] = []

    # ── what the tailer reads ──

    def note_prompt(self, record_id: str, text: str, *, queued: bool) -> None:
        """Keep a message of the running turn. One that was not queued behind
        another starts a turn: a stopped turn records no end of its own."""
        if not queued:
            self._prompts.clear()
        self._prompts.append(TurnPrompt(record_id, text))
        del self._prompts[:-_TURN_PROMPTS]

    def note_turn_end(self) -> None:
        self._prompts.clear()

    # ── what others ask ──

    def holds(self, tool_use_id: str) -> bool | None:
        """Whether this card's dialog is being tracked; None before the pane has
        been read."""
        if self._held == tool_use_id:
            return True
        return False if self._looked else None

    def shows(self, snapshot: str, card: EventRecord) -> bool:
        """Whether the pane shows the dialog ``card`` was raised for."""
        dialog = pane_dialog.parse_model_dialog(snapshot)
        return dialog is not None and (
            self._identity_of(dialog) == card.metadata[MODEL_DIALOG_KEY]["identity"]
        )

    def mark_replied(self, card: EventRecord) -> None:
        """Note that the card's dialog was sent a key."""
        self._replied = card.metadata[MODEL_DIALOG_KEY]["identity"]
        self._replied_polls = 0
        self.release()

    async def close(self, note: str) -> None:
        await close_cards(self._runtime, self._session_id, note)
        self.release()

    def release(self) -> None:
        self._held = None
        self._gone_polls = self._idle_polls = 0

    def _identity_of(self, dialog: pane_dialog.ModelDialog) -> str:
        newest = self._prompts[-1].record_id if self._prompts else None
        return dialog_identity(dialog, newest)

    # ── polling ──

    async def poll(self, screen: pane_dialog.PaneScreen, snapshot: str) -> None:
        if not self._looked:
            self._looked = True
            self._adopt()
        if screen is pane_dialog.PaneScreen.MODEL_DIALOG:
            self._gone_polls = self._idle_polls = 0
            if (dialog := pane_dialog.parse_model_dialog(snapshot)) is not None:
                await self._on_dialog(dialog)
            return
        self._replied = None
        self._stable_identity, self._stable_count = None, 0
        if self._held is not None:
            await self._on_gone(snapshot)

    def _adopt(self) -> None:
        """Track the card an earlier tailer left open. A fork's copy of its
        parent's card is not one: no dialog waits on the fork's pane."""
        if cards := [
            card
            for card in _open_cards(self._runtime, self._session_id)
            if card.metadata[MODEL_DIALOG_KEY]["session_id"] == self._session_id
        ]:
            newest = cards[-1]
            self._held = str(newest.metadata["tool_use_id"])
            if not self._prompts:
                self._prompts = [
                    TurnPrompt(*item)
                    for item in newest.metadata[MODEL_DIALOG_KEY]["prompts"]
                ]
            # Liveness changed without an event.
            self._runtime.questions.mark_dirty(self._session_id)
            self._runtime.asks.mark_dirty(self._session_id)

    def _card(self, tool_use_id: str) -> EventRecord | None:
        return next(
            (
                event
                for event in _open_cards(self._runtime, self._session_id)
                if event.metadata["tool_use_id"] == tool_use_id
            ),
            None,
        )

    async def _on_dialog(self, dialog: pane_dialog.ModelDialog) -> None:
        identity = self._identity_of(dialog)
        if identity == self._replied:
            self._replied_polls += 1
            if self._replied_polls < _LOST_REPLY_POLLS:
                return
            self._replied = None
        if identity != self._stable_identity:
            self._stable_identity, self._stable_count = identity, 0
        self._stable_count += 1
        if self._stable_count < _STABLE_TICKS:
            return
        if self._held is not None:
            card = self._card(self._held)
            if card is None:
                self._held = None
            elif card.metadata[MODEL_DIALOG_KEY]["identity"] == identity:
                await self._hold_status()
                return
        await self.close(_ANSWERED_IN_TERMINAL)
        await self._raise(dialog, identity)

    async def _hold_status(self) -> None:
        session = self._runtime.storage.get_session(self._session_id)
        if session is not None and session.status is not SessionStatus.WAITING_INPUT:
            await self._runtime.update_session_fields(
                self._session_id, status=SessionStatus.WAITING_INPUT
            )

    async def _raise(self, dialog: pane_dialog.ModelDialog, identity: str) -> None:
        tool_use_id = f"{MODEL_DIALOG_ID_PREFIX}{uuid.uuid4().hex}"
        options = [
            {"label": option.label}
            | ({"description": option.description} if option.description else {})
            for option in dialog.options
        ]
        question = {
            "question": dialog.text,
            "header": dialog.title,
            "multiSelect": False,
            "optionsOnly": True,
            "options": options,
        }
        interaction = InteractionEnvelope(
            kind="question",
            request_id=tool_use_id,
            title=dialog.title,
            body=dialog.text,
            choices=[
                InteractionChoice(label=o.label, description=o.description)
                for o in dialog.options
            ],
        )
        metadata: dict[str, Any] = {
            "method": _METHOD,
            "item_id": tool_use_id,
            "tool_use_id": tool_use_id,
            "tool_name": ASK_USER_QUESTION_TOOL,
            "payload": {
                "type": "tool_use",
                "id": tool_use_id,
                "name": ASK_USER_QUESTION_TOOL,
                "input": {"questions": [question]},
            },
            INTERACTION_METADATA_KEY: interaction.to_metadata(),
            MODEL_DIALOG_KEY: {
                "identity": identity,
                "session_id": self._session_id,
                "prompts": [list(item) for item in self._prompts],
            },
            QUESTION_PARKS_TURN_KEY: True,
            "status": SessionStatus.WAITING_INPUT,
        }
        # Held first: the card is live from the moment it is stored.
        self._held = tool_use_id
        log.info("safeguard dialog shown", extra={"session_id": self._session_id})
        await self._runtime._emit_adapter_event(
            self._session_id,
            EventKind.TOOL_CALL,
            f"{ASK_USER_QUESTION_TOOL}\n{dialog.title}",
            metadata,
            SessionStatus.WAITING_INPUT,
        )

    async def _on_gone(self, snapshot: str) -> None:
        """The dialog left the pane unanswered by Waypoint: the terminal answered
        it, and the turn goes on or has stopped."""
        assert self._held is not None
        if self._runtime.questions.busy(self._session_id, self._held):
            return
        if self._card(self._held) is None:
            self._held = None
            return
        self._gone_polls += 1
        if self._gone_polls < _CLEARED_POLLS:
            return
        if pane_dialog.shows_running_turn(snapshot):
            await self.close(_ANSWERED_IN_TERMINAL)
            await self._runtime.update_session_fields(
                self._session_id, status=SessionStatus.RUNNING
            )
        elif pane_dialog.shows_idle_composer(snapshot):
            self._idle_polls += 1
            if self._idle_polls >= _CLEARED_POLLS:
                await self.settle_stopped(
                    pane_dialog.composer_input(snapshot),
                    close_note=_ANSWERED_IN_TERMINAL,
                )
        else:
            self._idle_polls = 0
            if self._gone_polls >= _STOP_WATCH_POLLS:
                await self.close(_ANSWERED_IN_TERMINAL)

    async def settle_before_send(self, snapshot: str) -> None:
        """Settle a turn the terminal stopped, for a send that beats the poll."""
        if (
            self._held is not None
            and pane_dialog.shows_idle_composer(snapshot)
            and not self._runtime.questions.busy(self._session_id, self._held)
            and self._card(self._held) is not None
        ):
            await self.settle_stopped(
                pane_dialog.composer_input(snapshot),
                close_note=_ANSWERED_IN_TERMINAL,
                sending=True,
            )

    async def settle_stopped(
        self,
        composer: pane_dialog.ComposerInput | None,
        *,
        close_note: str | None = None,
        sending: bool = False,
    ) -> str | None:
        """End a turn a dialog answer stopped: remember the message Claude
        returned to its input box for the next send to remove, close the card
        with ``close_note``, note the message, and go idle unless a send is what
        noticed. Returns that text."""
        session = self._runtime.storage.get_session(self._session_id)
        if session is None:
            return None
        text = None
        if composer is not None:
            text = returned_input(composer, [prompt.text for prompt in self._prompts])
        # The turn is over, and these were its messages.
        self._prompts.clear()
        if composer is not None and text is not None:
            await self._runtime.update_session_fields(
                self._session_id,
                transport_state={
                    **session.transport_state,
                    RETURNED_INPUT_KEY: composer.fingerprint,
                },
            )
        # The fingerprint is stored first: closing the card can release a held
        # message.
        if close_note is not None:
            await self.close(close_note)
        settled = (
            SessionStatus.IDLE
            if not sending
            and session.status in {SessionStatus.RUNNING, SessionStatus.WAITING_INPUT}
            else None
        )
        if text is None:
            if settled:
                await self._runtime.update_session_fields(
                    self._session_id, status=settled
                )
            return None
        # A chip here stands for an image, which does not come back with the text.
        hint = " (attach its image again to resend it)"
        await self._runtime._record_system_event(
            self._session_id,
            "Claude stopped without answering this message"
            f"{hint if pane_dialog.holds_chip(text) else ''}:\n{text}",
            status=settled,
            metadata=mark_important({}),
        )
        return text
