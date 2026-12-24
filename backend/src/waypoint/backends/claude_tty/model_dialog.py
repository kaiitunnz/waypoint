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
from waypoint.backends.claude_tty.pane_polls import (
    CLEARED_POLLS,
    LOST_REPLY_POLLS,
    Debounce,
)
from waypoint.backends.events import (
    INTERACTION_METADATA_KEY,
    InteractionEnvelope,
    mark_important,
)
from waypoint.backends.pane_text import compact_as_typed, strip_whitespace
from waypoint.questions import (
    ASK_USER_QUESTION_TOOL,
    QUESTION_PARKS_TURN_KEY,
    QuestionLiveness,
)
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

_METHOD = "pane.model_dialog"
# The polls showing no composer after which a card closes before its turn is seen
# to stop or go on.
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
    there is never taken for it. A box that overflows or draws a chip cannot be
    compared in full and is taken to hold them all."""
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
        # The dialog the captures are settling on.
        self._debounce = Debounce()
        # The dialog just replied to, until the pane redraws.
        self._replied: str | None = None
        # Polls that have still drawn it since.
        self._replied_polls = 0
        # Polls since the dialog left the pane with its card still open.
        self._gone_polls = 0
        # The polls among those that showed an idle composer.
        self._idle_polls = 0
        # Whether a card closed with its turn still unseen, behind an overlay.
        self._unsettled = False
        # The note of a dismissal that may have left a card open.
        self._dismissed: str | None = None
        # The turn's messages, newest last.
        self._prompts: list[TurnPrompt] = []

    # ── what the tailer reads ──

    def note_prompt(self, record_id: str, text: str, *, queued: bool) -> None:
        """Keep a message of the running turn. One that was not queued behind
        another starts a turn: a stopped turn records no end of its own."""
        if not queued:
            self._prompts.clear()
            self._unsettled = False
        self._prompts.append(TurnPrompt(record_id, text))
        del self._prompts[:-_TURN_PROMPTS]

    def note_turn_end(self) -> None:
        self._prompts.clear()
        self._unsettled = False

    # ── what others ask ──

    def liveness(self, tool_use_id: str) -> QuestionLiveness:
        """Whether this card's dialog is the one being tracked."""
        if self._held == tool_use_id:
            return QuestionLiveness.ACTIONABLE
        # Until the pane has been read, the card may yet be adopted.
        if not self._looked:
            return QuestionLiveness.UNAVAILABLE
        return QuestionLiveness.CLOSED

    def dialog_for(
        self, snapshot: str, card: EventRecord
    ) -> pane_dialog.ModelDialog | None:
        """The dialog the pane shows, if ``card`` was raised for it."""
        dialog = pane_dialog.parse_model_dialog(snapshot)
        identity = card.metadata[MODEL_DIALOG_KEY]["identity"]
        if dialog is None or self._identity_of(dialog) != identity:
            return None
        return dialog

    def mark_replied(self, card: EventRecord) -> None:
        """Note that the card's dialog was sent a key."""
        self._await_redraw(card.metadata[MODEL_DIALOG_KEY]["identity"])

    def dismiss(self, note: str) -> None:
        """Note that the pane's dialog is being cleared away, its card closing
        with ``note``: a poll before the redraw raises no other, and a later one
        closes a card that a reply in flight kept open."""
        self._await_redraw(self._debounce.identity)
        self._dismissed = note

    async def close(self, note: str) -> None:
        await close_cards(self._runtime, self._session_id, note)
        self._release()

    def _await_redraw(self, identity: str | None) -> None:
        self._replied, self._replied_polls = identity, 0
        self._release()

    def _release(self) -> None:
        self._held = None
        self._gone_polls = self._idle_polls = 0

    def _identity_of(self, dialog: pane_dialog.ModelDialog) -> str:
        """Which dialog this is: what it asks, and the message it was raised
        over."""
        newest = self._prompts[-1].record_id if self._prompts else ""
        return f"{dialog.identity}:{newest}"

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
        self._debounce.reset()
        if self._dismissed is not None:
            await close_cards(self._runtime, self._session_id, self._dismissed)
            if not _open_cards(self._runtime, self._session_id):
                self._dismissed = None
        if self._held is not None or self._unsettled:
            await self._on_gone(screen, snapshot)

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
            if self._replied_polls < LOST_REPLY_POLLS:
                return
            self._replied = None
        if not self._debounce.is_stable(identity):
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
        options = [option.model_dump(exclude_none=True) for option in dialog.options]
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
            choices=list(dialog.options),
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
        self._unsettled = False
        self._dismissed = None
        log.info("safeguard dialog shown", extra={"session_id": self._session_id})
        await self._runtime._emit_adapter_event(
            self._session_id,
            EventKind.TOOL_CALL,
            f"{ASK_USER_QUESTION_TOOL}\n{dialog.title}",
            metadata,
            SessionStatus.WAITING_INPUT,
        )

    async def _on_gone(self, screen: pane_dialog.PaneScreen, snapshot: str) -> None:
        """The dialog left the pane unanswered by Waypoint: the terminal answered
        it, and the turn goes on or has stopped. An overlay such as the
        transcript view hides which, so the pane is watched past the card."""
        if self._held is not None:
            if self._runtime.questions.busy(self._session_id, self._held):
                return
            if self._card(self._held) is None:
                self._held = None
                return
        self._gone_polls += 1
        if self._gone_polls < CLEARED_POLLS:
            return
        if screen in (pane_dialog.PaneScreen.APPROVAL, pane_dialog.PaneScreen.PLAN):
            # The turn went on and asks something else.
            self._unsettled = False
            await self.close(_ANSWERED_IN_TERMINAL)
        elif pane_dialog.shows_running_turn(snapshot):
            self._unsettled = False
            await self.close(_ANSWERED_IN_TERMINAL)
            await self._runtime.update_session_fields(
                self._session_id, status=SessionStatus.RUNNING
            )
        elif pane_dialog.shows_idle_composer(snapshot):
            self._idle_polls += 1
            if self._idle_polls >= CLEARED_POLLS:
                await self.settle_stopped(snapshot, in_terminal=True)
        else:
            self._idle_polls = 0
            if self._held is not None and self._gone_polls >= _STOP_WATCH_POLLS:
                self._unsettled = True
                await self.close(_ANSWERED_IN_TERMINAL)

    async def settle_before_send(self, snapshot: str) -> None:
        """Settle a turn the terminal stopped, for a send that beats the poll."""
        if not pane_dialog.shows_idle_composer(snapshot):
            return
        if self._unsettled or (
            self._held is not None
            and not self._runtime.questions.busy(self._session_id, self._held)
            and self._card(self._held) is not None
        ):
            await self.settle_stopped(snapshot, in_terminal=True, sending=True)

    async def settle_stopped(
        self, snapshot: str, *, in_terminal: bool = False, sending: bool = False
    ) -> str | None:
        """End a turn a dialog answer stopped, given a capture of the idle
        composer: remember the message Claude returned to its input box for the
        next send to remove, note it, and go idle unless a send is what noticed.
        An answer given ``in_terminal`` also closes the card. Returns that
        text."""
        session = self._runtime.storage.get_session(self._session_id)
        if session is None:
            return None
        self._unsettled = False
        composer = pane_dialog.composer_input(snapshot)
        assert composer is not None
        text = returned_input(composer, [prompt.text for prompt in self._prompts])
        self._prompts.clear()
        if text is not None:
            await self._runtime.update_session_fields(
                self._session_id,
                transport_state={
                    **session.transport_state,
                    RETURNED_INPUT_KEY: composer.fingerprint,
                },
            )
        # The fingerprint is stored first: closing the card can release a held
        # message.
        if in_terminal:
            await self.close(_ANSWERED_IN_TERMINAL)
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
