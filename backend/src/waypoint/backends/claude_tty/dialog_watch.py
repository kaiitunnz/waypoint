"""The dialogs on a Claude TUI pane: raising their asks and checking that a reply
still answers them.

The TUI has no approval channel, so a permission or plan dialog is read off the
pane. The pane only shows it: the call it asks about is looked up in the
requests Claude's permission hook filed and in the transcripts (``hook_calls``,
``pending_calls``) and named when ``call_match`` is certain of it. Such an ask
has ``call_verified`` true and the call's full input; any other carries the
pane's reading.

A request is taken as answered, so that its call is not named again, only on
evidence that it was: a reply's key, another dialog, or an empty composer. A
composer holding typed text has a request waiting above it, and a screen that
can't be read may be a dialog too narrow to read.
"""

import asyncio
import logging
import posixpath
import time
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, NamedTuple

from waypoint.backends.approvals import open_approval_requests
from waypoint.backends.claude_code.edit_preview import EDIT_TOOLS, edit_preview
from waypoint.backends.claude_code.normalize import call_summary, format_approval_text
from waypoint.backends.claude_tty import pane_dialog
from waypoint.backends.claude_tty.approval_hook import HOOK_STATE_KEY
from waypoint.backends.claude_tty.byte_source import Absent, TranscriptTreeReader
from waypoint.backends.claude_tty.call_match import (
    NEW_FILE_HEADINGS,
    calls_shown,
    match_call,
    match_exit_plan_call,
    match_plan_call,
)
from waypoint.backends.claude_tty.hook_calls import CombinedCalls, HookCalls
from waypoint.backends.claude_tty.model_dialog import ModelDialogWatcher
from waypoint.backends.claude_tty.pane_polls import (
    CLEARED_POLLS,
    DEEP_CAPTURE_LINE,
    LOST_REPLY_POLLS,
    STABLE_TICKS,
    Debounce,
)
from waypoint.backends.claude_tty.pending_calls import (
    CallSource,
    PendingCall,
    TranscriptCalls,
)
from waypoint.backends.diff_preview import DEFAULT_MAX_FILE_BYTES
from waypoint.backends.events import (
    INTERACTION_METADATA_KEY,
    InteractionChoice,
    InteractionEnvelope,
    InteractionKind,
    set_summary,
)
from waypoint.backends.tmux.adapter import TmuxError
from waypoint.schemas import EventKind, SessionRecord, SessionStatus

if TYPE_CHECKING:
    from waypoint.backends.claude_tty.plugin import ClaudeTtyPlugin
    from waypoint.runtime import SessionRuntime

log = logging.getLogger("waypoint.backends.claude_tty")

# Polls an unverified card is matched again for a late-written call.
_REMATCH_POLLS = 5
# Polls between checks that a verified card's call is still pending.
_RESOLVED_CHECK_POLLS = 5
# Polls a replied-to dialog is given to redraw.
_REDRAW_POLLS = 2
# The most of a plan file read; a longer plan counts as unreadable.
_PLAN_LIMIT = 1024 * 1024
# How a card about an edit says its file changed after the diff was made.
_FILE_CHANGED_NOTE = "Reply not sent: the file has changed since this diff was made"
_ARROW_DOWN = b"\x1b[B"
_ARROW_UP = b"\x1b[A"
# Polls an unchanged trust prompt waits before re-sending a dropped arrow burst.
_TRUST_ARROW_RETRY_POLLS = 5
# Popups cancelled with one Escape after the debounce. The message is fixed —
# never interpolate pane contents, which can hold personal environment data.
_ESC_DISMISS_LOG: dict[pane_dialog.PaneScreen, str] = {
    pane_dialog.PaneScreen.QUESTION: "dismissing AskUserQuestion popup to surface it",
    pane_dialog.PaneScreen.AUTO_MODE_TEACHING: (
        "dismissing Claude auto-mode teaching popup"
    ),
}
_DIALOG_CLOSED_NOTE = "Approval dialog closed in the terminal"
# The dialog is still up, and what its card said about it has changed.
_UPDATED_NOTE = "Approval request updated"
_EXPIRED_NOTE = "Pending approval expired"
STALE_REPLY_NOTE = "Reply not sent: the terminal no longer shows this request"
# The terminal may still show it: what it asks about could not be checked.
UNCONFIRMED_REPLY_NOTE = "Reply not sent: this request couldn't be confirmed"


class _DiffBasis(NamedTuple):
    """The file a card's diff was made from."""

    # Its whole path on the session's host.
    path: str
    # A digest of its bytes then; None when it wasn't there.
    digest: str | None


@dataclass
class PendingTtyApproval:
    """The request a reply to the open card answers."""

    tool_name: str
    approve_number: int
    # None sends Esc.
    decline_number: int | None
    # Which request this is: ``call:<id>``, ``pane:<digest>``,
    # ``plan:<path>:<digest>[:<call>]`` or ``plan-exit[:<call>]``.
    signature: str
    # The dialog on screen: a digest of it as drawn, or ``plan:<path>``.
    identity: str
    # Assigned when the card is registered.
    approval_id: str = ""
    # The call the ask names; None when it is a reading of the pane.
    call: PendingCall | None = None
    # The permission dialog the ask was raised for; None for a plan.
    dialog: pane_dialog.ApprovalDialog | None = None
    # An ExitPlanMode "ready to proceed" dialog.
    is_plan: bool = False
    # The permission mode the plan's approve option lands the pane in.
    restore_mode: str | None = None
    # A reply is being delivered, so the pane is about to move.
    replying: bool = False
    # The file an edit's diff was made from; None for a card without one.
    basis: _DiffBasis | None = None
    # What a plan card's text was read from: ``plan:<path>:<digest>`` or
    # ``plan-exit``. Empty for a tool approval.
    plan_signature: str = ""


class _PlanRead(NamedTuple):
    """The plan a dialog names, as read from its file."""

    # The file's whole path; None when it cannot be resolved.
    file: str | None
    # The plan's text; None when the file cannot be read whole.
    content: str | None
    # Names the text a card was raised for, and changes with it.
    signature: str


class _PlanPath(NamedTuple):
    """A plan file path the footer cut short, and the whole path."""

    # The path as the footer drew it.
    drawn: str
    # The path the pending ExitPlanMode call names.
    whole: str


@dataclass
class _Surfaced:
    """The dialog the current card was raised for."""

    pending: PendingTtyApproval
    polls: int = 0
    polls_since_reply: int = 0


def pane_target(session: SessionRecord) -> str:
    state = session.transport_state
    return state.get("tmux_pane") or state.get("tmux_session") or session.id


def _plan_signature(path: str | None, content: str | None) -> str:
    text = pane_dialog.digest(content) if content is not None else "unread"
    return f"plan:{path}:{text}"


def _plan_identity(dialog: pane_dialog.PlanDialog, path: str | None) -> str:
    """The plan dialog that is on screen: ``path`` is the file's, whole where it
    could be resolved, else as drawn."""
    return "plan-exit" if dialog.exit_only else f"plan:{path}"


def _same_request(one: PendingCall, other: PendingCall) -> bool:
    return one.key == other.key or (
        one.tool_use_id is not None and one.tool_use_id == other.tool_use_id
    )


def _is_card_call(current: PendingCall | None, shown: PendingCall | None) -> bool:
    """Whether the call asking now is the one a card showed, or both are none."""
    if current is None or shown is None:
        return current is shown
    return _same_request(current, shown)


def _reply_numbers(dialog: pane_dialog.ApprovalDialog) -> tuple[int, int | None]:
    """The digits approving and declining ``dialog``; without one to decline,
    the reply is Esc."""
    approve = option.number if (option := dialog.approve_option) else 1
    return approve, option.number if (option := dialog.decline_option) else None


def _plan_approve_option(
    session: SessionRecord, dialog: pane_dialog.PlanDialog
) -> tuple[pane_dialog.DialogOption, str] | None:
    """The option approving a plan presses and the mode it lands in, or None for
    a dialog without the manual option.

    Approving restores the pre-plan mode, the way Chat does, as far as the dialog
    can express it: a pre-plan ``auto`` takes the auto option when present.
    Everything else (including ``acceptEdits``/``bypassPermissions``/``dontAsk``,
    which no option maps to, and a launched-in-plan session with no recorded
    prior mode) takes the manual option → ``default``, which never widens
    permissions.
    """
    if (manual := dialog.manual_option) is None:
        return None
    pre_plan = session.transport_state.get("pre_plan_mode")
    if pre_plan == "auto" and dialog.auto_option is not None:
        return dialog.auto_option, "auto"
    return manual, "default"


def _pane_reading(dialog: pane_dialog.ApprovalDialog) -> tuple[str, dict[str, Any]]:
    """Tool name and input as the dialog reads, for an ask that names no call."""
    tool_name = dialog.tool_name or "Unknown"
    target = dialog.target or ""
    match tool_name:
        case "Bash":
            reading: dict[str, Any] = {"command": target}
            if dialog.heading == pane_dialog.UNSANDBOXED_BASH_HEADING:
                reading["dangerouslyDisableSandbox"] = True
            return tool_name, reading
        case "Write" | "Edit" | "MultiEdit":
            return tool_name, {"file_path": target}
        case _:
            return tool_name, {"description": target}


def _text_of(dialog: pane_dialog.ApprovalDialog) -> tuple[str | None, str | None, str]:
    """What a dialog asks, however its lines wrap."""
    lines = [*dialog.described_header, *(dialog.body or [])]
    words = "".join("".join(pane_dialog.unboxed(line).split()) for line in lines)
    return dialog.heading, dialog.agent, words


def _asks_something_else(
    pending: PendingTtyApproval, dialog: pane_dialog.ApprovalDialog
) -> bool:
    """Whether ``dialog`` is not a redraw of what ``pending``'s card asked. One
    that can't be read whole says nothing either way."""
    if not dialog.matchable:
        return False
    if pending.call is not None:
        return not calls_shown(dialog, [pending.call])
    return pending.dialog is not None and _text_of(pending.dialog) != _text_of(dialog)


class DialogWatcher:
    """Tracks the dialog on one session's pane; the plugin holds the pending
    request, which outlives a watcher across a relaunch."""

    def __init__(
        self,
        session_id: str,
        runtime: "SessionRuntime",
        plugin: "ClaudeTtyPlugin",
        source: TranscriptTreeReader,
        calls: CallSource | None = None,
    ) -> None:
        self._session_id = session_id
        self._runtime = runtime
        self._plugin = plugin
        self._source = source
        self._calls = calls or CombinedCalls(
            TranscriptCalls(source), HookCalls(source, self._hook_folder)
        )
        # The dialog the captures are settling on.
        self._debounce = Debounce()
        # The snapshot the last trust-prompt arrow burst acted on, and the polls
        # since.
        self._trust_arrowed: tuple[str, int] | None = None
        # Consecutive polls showing the trust option selected.
        self._trust_selected_polls = 0
        # The dialog already raised, held until it leaves the screen so a reply
        # that clears pending before the pane redraws raises no duplicate.
        self._surfaced: _Surfaced | None = None
        # Names of calls that cannot be asking: replied to, or whose dialog was
        # answered in the terminal. A call stays here once added.
        self._answered: set[str] = set()
        # Dialogs answered while no call was named, by identity, and when. The
        # record of the call may be written late.
        self._unnamed: dict[str, tuple[pane_dialog.ApprovalDialog, float]] = {}
        # Requests raised whose dialogs are not yet known to be answered.
        self._asking: list[PendingTtyApproval] = []
        # Polls showing an empty composer since a dialog was last read.
        self._empty_polls = 0
        # The popup kind already sent Esc this appearance, so one popup replacing
        # another still gets its own.
        self._dismissed_screen: pane_dialog.PaneScreen | None = None
        # Claude's safeguard dialogs, raised as questions.
        self.models = ModelDialogWatcher(session_id, runtime)
        # The plan path on screen, once the footer's cut-short one is resolved.
        self._plan_path: _PlanPath | None = None
        # (dialog signature, approval id) of cards an earlier tailer left open:
        # a matching dialog adopts its card; the rest expire on the first decided
        # screen.
        self._adoptable: list[tuple[str | None, str]] = []

    def adopt_open_cards(self) -> None:
        """Take over the approval cards an earlier tailer left open."""
        # A new watcher means a new pane or a restarted backend: any in-memory
        # approval is stale, and its card is judged against the pane.
        self._plugin._pending_approvals.pop(self._session_id, None)
        events = self._runtime.storage.list_approval_events(self._session_id)
        self._adoptable = [
            (
                event.metadata.get("dialog_signature"),
                str(event.metadata.get("approval_id")),
            )
            for event in open_approval_requests(events)
            if event.metadata.get("approval_id")
        ]

    def _hook_folder(self) -> str | None:
        """The folder of the current launch's hook, when it has one."""
        session = self._runtime.storage.get_session(self._session_id)
        folder = session.transport_state.get(HOOK_STATE_KEY) if session else None
        return folder if isinstance(folder, str) else None

    async def poll(self) -> None:
        """Act on whatever dialog the pane shows.

        The pane is trusted over the stored ``permission_mode``, which holds what
        the last launch passed: the TUI can drift from it (shift+tab, "allow all
        this session"), and a prompt missed that way hangs the session.
        """
        session = self._runtime.storage.get_session(self._session_id)
        if session is None:
            return
        entry = self._plugin._pending_approvals.get(self._session_id)
        if entry is not None and entry.replying:
            return  # our own keystroke is moving the pane

        pane = pane_target(session)
        try:
            snapshot = await self._runtime.tmux.capture_snapshot(pane)
        except TmuxError:
            return
        if self._overtaken(entry):
            return

        screen, snapshot = await self._read_screen(pane, snapshot)
        if screen is not pane_dialog.PaneScreen.TRUST:
            self._trust_arrowed = None
            self._trust_selected_polls = 0
        await self.models.poll(screen, snapshot)
        match screen:
            case pane_dialog.PaneScreen.TRUST:
                await self._accept_trust(pane, snapshot)
            case _ if screen in _ESC_DISMISS_LOG:
                await self._dismiss(pane, screen)
            case pane_dialog.PaneScreen.PLAN:
                self._empty_polls = 0
                # The plan dialog comes up only once other requests are answered.
                for request in [r for r in self._asking if not r.is_plan]:
                    self.mark_answered(request)
                await self._poll_plan(session, snapshot, entry)
            case pane_dialog.PaneScreen.APPROVAL:
                self._empty_polls = 0
                await self._poll_approval(pane, snapshot, entry)
            case _:
                await self._on_no_dialog(snapshot)
        await asyncio.to_thread(self._calls.flush)

    async def _read_screen(
        self, pane: str, snapshot: str
    ) -> tuple[pane_dialog.PaneScreen, str]:
        """What the pane shows, and the capture it was read from. A safeguard
        dialog taller than the pane has its title above the screen, where it
        reads as no dialog, or as a question, which would be dismissed."""
        screen = pane_dialog.classify(snapshot)
        clipped = (
            screen is pane_dialog.PaneScreen.QUESTION
            or (
                screen is pane_dialog.PaneScreen.OTHER
                and not pane_dialog.composer_drawn(snapshot)
            )
            or (
                screen is pane_dialog.PaneScreen.MODEL_DIALOG
                and pane_dialog.parse_model_dialog(snapshot) is None
            )
        )
        if clipped:
            try:
                deeper = await self._runtime.tmux.capture_snapshot(
                    pane, DEEP_CAPTURE_LINE
                )
            except TmuxError:
                return screen, snapshot
            if pane_dialog.parse_model_dialog(deeper) is not None:
                return pane_dialog.PaneScreen.MODEL_DIALOG, deeper
        return screen, snapshot

    def forget(self) -> None:
        """Treat whatever dialog is on screen as not yet raised."""
        self._surfaced = None
        self._plan_path = None
        self._debounce.reset()

    def mark_answered(self, pending: PendingTtyApproval) -> None:
        """Note that ``pending``'s request was answered: its call is not named
        again, even for a dialog that reads the same."""
        self._drop_request(pending)
        if pending.call is not None:
            self._answer(pending.call)
        elif pending.dialog is not None:
            answered_at = self._calls.host_now()
            self._unnamed[pending.dialog.identity] = (pending.dialog, answered_at)

    def _answer(self, call: PendingCall) -> None:
        self._answered.add(call.key)
        if call.tool_use_id is not None:
            self._answered.add(call.tool_use_id)
        self._calls.consume(call)

    def _drop_request(self, pending: PendingTtyApproval) -> None:
        self._asking = [r for r in self._asking if r is not pending]

    async def reply_refusal(self, pending: PendingTtyApproval) -> str | None:
        """Why a reply to ``pending`` must not be sent, as the note for its card;
        None when the pane still shows what the ask was raised for, so its keys
        answer that request. Raises ``TmuxError`` when the pane can't be read.

        The pane is looked at last, after the transcript and plan reads, which
        take long enough for it to move on.
        """
        session = self._runtime.storage.get_session(self._session_id)
        if session is None:
            return UNCONFIRMED_REPLY_NOTE
        pane = pane_target(session)
        if pending.is_plan:
            return await self._plan_refusal(session, pane, pending)
        if pending.call is not None:
            dialog = await self._approval_on_screen(pane)
            if dialog is None or dialog.identity != pending.identity:
                return STALE_REPLY_NOTE
            # The same words can come from another call, with the named one over.
            # A transcript that can't be read matches nothing either.
            match = await self._match(dialog)
            if match is None or not _same_request(match, pending.call):
                return UNCONFIRMED_REPLY_NOTE
            match await asyncio.to_thread(self._file_changed, pending):
                case True:
                    return _FILE_CHANGED_NOTE
                case None:
                    return UNCONFIRMED_REPLY_NOTE
        dialog = await self._approval_on_screen(pane)
        if (
            dialog is None
            or dialog.identity != pending.identity
            or _reply_numbers(dialog)
            != (pending.approve_number, pending.decline_number)
        ):
            return STALE_REPLY_NOTE
        return None

    async def close(self) -> None:
        """Close the cards of a tailer that stopped on its own (pane gone,
        session stopped, crash): no dialog it tracked can still be answered."""
        if self._runtime.storage.get_session(self._session_id) is None:
            self._plugin._pending_approvals.pop(self._session_id, None)
            return
        await self.models.close("Question closed: the session stopped")
        await self._expire_adoptable()
        await self._plugin.drop_pending_approval(
            self._runtime, self._session_id, _EXPIRED_NOTE
        )
        await asyncio.to_thread(self._calls.discard_requests)

    # ── screens ──

    async def _accept_trust(self, pane: str, snapshot: str) -> None:
        # A fresh cwd opens at the workspace-trust prompt, which blocks the
        # session until answered. Enter on "No, exit" ends the session, so arrow
        # onto the trust option first. The options wrap, so arrows wait for a
        # redraw (or a dropped-burst timeout) and Enter waits for the selection
        # to hold; a stray Enter after the prompt clears is an empty submit.
        offset = pane_dialog.trust_option_offset(snapshot)
        if offset is None:
            log.warning(
                "workspace-trust prompt has no trust option to select",
                extra={"session_id": self._session_id},
            )
            return
        if offset:
            self._trust_selected_polls = 0
            if self._trust_arrowed is not None:
                acted_on, polls = self._trust_arrowed
                if acted_on == snapshot and polls < _TRUST_ARROW_RETRY_POLLS:
                    self._trust_arrowed = (acted_on, polls + 1)
                    return
            arrow = _ARROW_DOWN if offset > 0 else _ARROW_UP
            await self._runtime.tmux.send_bytes(pane, arrow * abs(offset))
            self._trust_arrowed = (snapshot, 0)
            return
        self._trust_arrowed = None
        self._trust_selected_polls += 1
        if self._trust_selected_polls < STABLE_TICKS:
            return
        log.info(
            "accepting workspace-trust prompt", extra={"session_id": self._session_id}
        )
        await self._runtime.tmux.send_input(pane, "", submit=True)

    async def _dismiss(self, pane: str, screen: pane_dialog.PaneScreen) -> None:
        # For AskUserQuestion the Esc flushes the withheld tool_use, which the
        # normalizer raises as a card; for the auto-mode modal it takes the
        # cancel path. Neither consents to anything.
        if (
            self._debounce.is_stable(screen.value)
            and self._dismissed_screen is not screen
        ):
            log.info(_ESC_DISMISS_LOG[screen], extra={"session_id": self._session_id})
            await self._runtime.tmux.send_bytes(pane, b"\x1b")
            self._dismissed_screen = screen

    async def _on_no_dialog(self, snapshot: str) -> None:
        if pane_dialog.composer_drawn(snapshot) and pane_dialog.composer_is_empty(
            snapshot
        ):
            self._calls.note_clear(time.time())
            self._empty_polls += 1
            if self._empty_polls == CLEARED_POLLS:
                for request in list(self._asking):
                    self.mark_answered(request)
        await self._expire_adoptable()
        await self._plugin.drop_pending_approval(
            self._runtime, self._session_id, _DIALOG_CLOSED_NOTE
        )
        self.forget()
        self._dismissed_screen = None

    def _overtaken(self, entry: PendingTtyApproval | None) -> bool:
        """Whether a reply or an interrupt has acted on the card since a poll
        that started with ``entry`` as the pending request: what the poll saw is
        then out of date."""
        current = self._plugin._pending_approvals.get(self._session_id)
        return current is not entry or (current is not None and current.replying)

    # ── tool approvals ──

    async def _poll_approval(
        self, pane: str, snapshot: str, entry: PendingTtyApproval | None
    ) -> None:
        if (dialog := await self._read_approval(pane, snapshot)) is None:
            self._debounce.reset()
        elif self._debounce.is_stable(dialog.identity):
            await self._surface_approval(dialog, entry)

    async def _read_approval(
        self, pane: str, snapshot: str
    ) -> pane_dialog.ApprovalDialog | None:
        dialog = pane_dialog.parse_approval(snapshot)
        if dialog is None or dialog.heading is not None:
            return dialog
        try:
            deeper = await self._runtime.tmux.capture_snapshot(pane, DEEP_CAPTURE_LINE)
        except TmuxError:
            return dialog
        return pane_dialog.parse_approval(deeper) or dialog

    async def _approval_on_screen(self, pane: str) -> pane_dialog.ApprovalDialog | None:
        snapshot = await self._runtime.tmux.capture_snapshot(pane)
        return await self._read_approval(pane, snapshot)

    async def _candidates(self, agent: str | None) -> list[PendingCall]:
        return await asyncio.to_thread(
            self._calls.candidates, agent, frozenset(self._answered)
        )

    async def _match(self, dialog: pane_dialog.ApprovalDialog) -> PendingCall | None:
        if not dialog.matchable:
            return None
        calls = await self._candidates(dialog.agent)
        self._claim_late_records(dialog.agent, calls)
        return match_call(dialog, calls, self._answered)

    def _claim_late_records(self, agent: str | None, calls: list[PendingCall]) -> None:
        """Mark as answered the calls that read like a request answered unnamed
        and were made before the answer: any of them may be that request's
        record, written late."""
        for identity, (dialog, answered_at) in list(self._unnamed.items()):
            if dialog.agent != agent:
                continue
            late = [
                call
                for call in calls_shown(dialog, calls, self._answered)
                if call.made_at is None or call.made_at <= answered_at
            ]
            if late:
                for call in late:
                    self._answer(call)
                del self._unnamed[identity]

    async def _card_outdated(
        self, dialog: pane_dialog.ApprovalDialog, shown: _Surfaced
    ) -> str | None:
        """Why the open card for the dialog on screen needs raising again, as the
        note closing it; None while it stands."""
        shown.polls += 1
        if (call := shown.pending.call) is None:
            # A record written late can still name an unverified card.
            if shown.polls <= _REMATCH_POLLS and await self._match(dialog):
                return _UPDATED_NOTE
            return None
        if shown.polls % _RESOLVED_CHECK_POLLS:
            return None
        # A resolved call's dialog is gone, so this one asks about another.
        if await asyncio.to_thread(self._calls.is_resolved, call):
            return _DIALOG_CLOSED_NOTE
        # One that can't be read now says nothing of the card either way.
        if await asyncio.to_thread(self._file_changed, shown.pending):
            return _UPDATED_NOTE
        if call.request_file is None:
            return None
        # A request filed since may read the same: the card names its call only
        # while every candidate that fits the dialog is that call.
        match = await self._match(dialog)
        if not self._calls.readable():
            return None
        if match is None or not _same_request(match, call):
            return _UPDATED_NOTE
        return None

    async def _replied_dialog_remains(
        self, dialog: pane_dialog.ApprovalDialog, shown: _Surfaced
    ) -> bool:
        """Whether a dialog drawn like the one just replied to needs a card: it
        may not have redrawn yet, belong to another call that reads the same, or
        have missed the keystroke."""
        shown.polls_since_reply += 1
        if shown.polls_since_reply < _REDRAW_POLLS:
            return False
        if shown.polls_since_reply >= LOST_REPLY_POLLS:
            return True
        return await self._match(dialog) is not None

    async def _surface_approval(
        self, dialog: pane_dialog.ApprovalDialog, entry: PendingTtyApproval | None
    ) -> None:
        # A request this dialog is no redraw of was answered in the terminal.
        for request in list(self._asking):
            if _asks_something_else(request, dialog):
                self.mark_answered(request)
        shown = self._surfaced
        card_open = shown is not None and self._card_open(shown)
        same_dialog = shown is not None and shown.pending.identity == dialog.identity
        closing_note = _DIALOG_CLOSED_NOTE
        if shown is not None and same_dialog:
            if card_open:
                if (note := await self._card_outdated(dialog, shown)) is None:
                    return
                closing_note = note
            elif not await self._replied_dialog_remains(dialog, shown):
                return

        call = await self._match(dialog)
        preview, basis = await asyncio.to_thread(self._diff_of, dialog, call)
        # After the last read: a reply can land while the host is asked.
        if self._overtaken(entry):
            return
        signature = f"call:{call.key}" if call else f"pane:{dialog.identity}"
        if basis is not None:
            signature += f":{basis.digest}"
        approve_number, decline_number = _reply_numbers(dialog)
        if shown is not None and card_open and shown.pending.signature == signature:
            # The same request drawn differently, as after a resize.
            shown.pending.identity = dialog.identity
            shown.pending.dialog = dialog
            shown.pending.approve_number = approve_number
            shown.pending.decline_number = decline_number
            return

        tool_name, tool_input = (
            (call.name, dict(call.input)) if call else _pane_reading(dialog)
        )
        pending = PendingTtyApproval(
            tool_name=tool_name,
            approve_number=approve_number,
            decline_number=decline_number,
            signature=signature,
            identity=dialog.identity,
            call=call,
            dialog=dialog,
            basis=basis,
        )
        if shown is not None and card_open and closing_note == _UPDATED_NOTE:
            self._drop_request(shown.pending)  # the same request, read anew
        if await self._register(pending, closing_note):
            await self._emit_card(
                pending,
                tool_input,
                verified=call is not None,
                subagent=dialog.agent,
                diff_preview=preview,
            )

    # ── plan approvals ──

    async def _poll_plan(
        self,
        session: SessionRecord,
        snapshot: str,
        entry: PendingTtyApproval | None,
    ) -> None:
        """Raise the ExitPlanMode dialog as the approval card Chat shows.

        The card's plan is the text of the file the dialog's footer names, and
        the rest of its input is the call's, which the dialog does not draw: the
        card is verified only with both. Decline sends Esc, which keeps plan
        mode.
        """
        dialog = pane_dialog.parse_plan_dialog(snapshot)
        approval = _plan_approve_option(session, dialog) if dialog else None
        if dialog is None or approval is None:
            self._debounce.reset()
            return
        if not self._debounce.is_stable(_plan_identity(dialog, dialog.plan_path)):
            return

        plan = await self._read_plan_of(dialog)
        identity = _plan_identity(dialog, plan.file or dialog.plan_path)
        shown = self._surfaced
        same_dialog = shown is not None and shown.pending.identity == identity
        card_open = shown is not None and self._card_open(shown)
        if shown is not None and same_dialog:
            if card_open:
                if not await self._plan_card_outdated(dialog, plan, shown):
                    return
            elif not await self._replied_plan_remains(dialog, plan, shown):
                return

        call = await self._plan_call(dialog)
        if self._overtaken(entry):
            return
        tool_input: dict[str, Any] = dict(call.input) if call else {}
        tool_input["plan"] = plan.content or ""
        if call is None and plan.file:
            tool_input["planFilePath"] = plan.file

        option, restore_mode = approval
        pending = PendingTtyApproval(
            tool_name="ExitPlanMode",
            approve_number=option.number,
            decline_number=None,
            signature=f"{plan.signature}:{call.key}" if call else plan.signature,
            identity=identity,
            call=call,
            is_plan=True,
            restore_mode=restore_mode,
            plan_signature=plan.signature,
        )
        if shown is not None and card_open:
            if shown.pending.signature == pending.signature:
                # This look found what the card was raised for, the last did not.
                shown.pending.approve_number = option.number
                shown.pending.restore_mode = restore_mode
                return
            if same_dialog:
                self._drop_request(shown.pending)  # the same request, read anew
        closing_note = _UPDATED_NOTE if same_dialog else _DIALOG_CLOSED_NOTE
        if await self._register(pending, closing_note):
            verified = call is not None and (
                dialog.exit_only or plan.content is not None
            )
            await self._emit_card(pending, tool_input, verified=verified)

    async def _plan_card_outdated(
        self, dialog: pane_dialog.PlanDialog, plan: _PlanRead, shown: _Surfaced
    ) -> bool:
        """Whether the open card of the plan dialog on screen needs raising
        again: the plan's text or the call asking changed."""
        if plan.signature != shown.pending.plan_signature:
            # A failed read is not a changed plan, and a card raised on one would
            # lose the text.
            return plan.content is not None
        shown.polls += 1
        if (call := shown.pending.call) is None:
            # A record written late can still name the call.
            return (
                shown.polls <= _REMATCH_POLLS
                and await self._plan_call(dialog) is not None
            )
        if shown.polls % _RESOLVED_CHECK_POLLS:
            return False
        current = await self._plan_call(dialog)
        return self._calls.readable() and not _is_card_call(current, call)

    async def _replied_plan_remains(
        self, dialog: pane_dialog.PlanDialog, plan: _PlanRead, shown: _Surfaced
    ) -> bool:
        """``_replied_dialog_remains`` for a plan dialog."""
        shown.polls_since_reply += 1
        if shown.polls_since_reply < _REDRAW_POLLS:
            return False
        if (
            shown.polls_since_reply >= LOST_REPLY_POLLS
            or plan.signature != shown.pending.plan_signature
        ):
            return True
        return await self._plan_call(dialog) is not None

    async def _plan_call(self, dialog: pane_dialog.PlanDialog) -> PendingCall | None:
        """The call a plan dialog asks about, when that is certain."""
        if dialog.exit_only:
            calls = await self._candidates(None)
            return match_exit_plan_call(calls, self._answered)
        if dialog.plan_path is None:
            return None
        calls = await self._candidates(None)
        return match_plan_call(calls, dialog.plan_path, self._answered)

    async def _plan_refusal(
        self, session: SessionRecord, pane: str, pending: PendingTtyApproval
    ) -> str | None:
        dialog = await self._plan_on_screen(pane)
        if dialog is None:
            return STALE_REPLY_NOTE
        plan = await self._read_plan_of(dialog)
        if plan.signature != pending.plan_signature:
            # A plan that can't be read may well be unchanged.
            unread = plan.content is None and not dialog.exit_only
            return UNCONFIRMED_REPLY_NOTE if unread else STALE_REPLY_NOTE
        # The card carries the call's input, which the dialog does not draw.
        if not _is_card_call(await self._plan_call(dialog), pending.call):
            return UNCONFIRMED_REPLY_NOTE
        dialog = await self._plan_on_screen(pane)
        if dialog is None or (
            _plan_identity(dialog, await self._plan_file(dialog) or dialog.plan_path)
            != pending.identity
        ):
            return STALE_REPLY_NOTE
        approval = _plan_approve_option(session, dialog)
        if approval is None or (approval[0].number, approval[1]) != (
            pending.approve_number,
            pending.restore_mode,
        ):
            return STALE_REPLY_NOTE
        return None

    async def _read_plan_of(self, dialog: pane_dialog.PlanDialog) -> _PlanRead:
        if dialog.exit_only:
            return _PlanRead(None, None, "plan-exit")
        file = await self._plan_file(dialog)
        content = await asyncio.to_thread(self._read_plan, file)
        return _PlanRead(
            file, content, _plan_signature(file or dialog.plan_path, content)
        )

    async def _plan_file(self, dialog: pane_dialog.PlanDialog) -> str | None:
        """The plan file ``dialog`` names, whole: a footer too long for the pane
        cuts its path short, and the pending ExitPlanMode call names the whole
        one. None when it cannot be resolved."""
        shown = dialog.plan_path
        if shown is None or not dialog.path_elided:
            # Asks an SSH host for its home the first time.
            return await asyncio.to_thread(self._expanded, shown)
        if (known := self._plan_path) is not None and known.drawn == shown:
            return known.whole
        call = await self._plan_call(dialog)
        named = call.input.get("planFilePath") if call else None
        if not isinstance(named, str) or not named:
            return None
        self._plan_path = _PlanPath(shown, named)
        return named

    def _expanded(self, path: str | None) -> str | None:
        """``path`` with ``~`` as the session host's home, so a plan is known by
        one name however its footer draws it."""
        if path is None or not path.startswith("~/"):
            return path
        home = self._source.home_dir()
        return posixpath.join(home, path[2:]) if home else path

    async def _plan_on_screen(self, pane: str) -> pane_dialog.PlanDialog | None:
        snapshot = await self._runtime.tmux.capture_snapshot(pane)
        return pane_dialog.parse_plan_dialog(snapshot)

    def _read_plan(self, path: str | None) -> str | None:
        """The plan file's text as Claude holds it, or None when it can't be
        read whole."""
        if path is None:
            return None
        tail = self._source.read_tail(path, _PLAN_LIMIT)
        if tail is None or tail.truncated:
            return None
        try:
            text = tail.data.decode()
        except UnicodeDecodeError:
            return None
        return text if text.strip() else None

    # ── diffs ──

    def _diff_of(
        self, dialog: pane_dialog.ApprovalDialog, call: PendingCall | None
    ) -> tuple[dict[str, Any] | None, _DiffBasis | None]:
        """The diff a verified edit proposes and the file it was made from. None
        for one whose file can't be read whole, which leaves the card without
        the change. Blocking."""
        if call is None or call.name not in EDIT_TOOLS:
            return None, None
        path = call.input.get("file_path")
        if not isinstance(path, str) or not path:
            return None, None
        target = path if path.startswith(("/", "~")) else None
        if target is None:
            if not call.cwd:
                return None, None
            target = posixpath.join(call.cwd, path)
        data = self._source.read_whole(target, DEFAULT_MAX_FILE_BYTES)
        new_file = dialog.heading in NEW_FILE_HEADINGS
        if data is Absent.ABSENT:
            # Only a new file has no old text; anything else was read wrong.
            if not (call.name == "Write" and new_file):
                return None, None
            return edit_preview(call.name, call.input, path, None), _DiffBasis(
                target, None
            )
        if data is None:
            return None, None
        try:
            text = data.decode()
        except UnicodeDecodeError:
            return None, None
        current = text.replace("\r\n", "\n")
        return (
            edit_preview(call.name, call.input, path, current),
            _DiffBasis(target, pane_dialog.digest(data)),
        )

    def _file_changed(self, pending: PendingTtyApproval) -> bool | None:
        """Whether the file behind the card's diff is no longer as it was; None
        when it can't be read now. Blocking."""
        if (basis := pending.basis) is None:
            return False
        data = self._source.read_whole(basis.path, DEFAULT_MAX_FILE_BYTES)
        if data is None:
            return None
        current = None if data is Absent.ABSENT else pane_dialog.digest(data)
        return current != basis.digest

    # ── cards ──

    def _card_open(self, shown: _Surfaced) -> bool:
        return shown.pending is self._plugin._pending_approvals.get(self._session_id)

    async def _register(self, pending: PendingTtyApproval, closing_note: str) -> bool:
        """Make ``pending`` the request a reply answers, and return whether its
        card has to be raised: not when it adopts one left open.

        A card still open for a different request closes with ``closing_note``.
        """
        current = self._plugin._pending_approvals.get(self._session_id)
        if current is not None and current.signature != pending.signature:
            await self._plugin.drop_pending_approval(
                self._runtime, self._session_id, closing_note
            )
        adopted = next(
            (
                approval_id
                for signature, approval_id in self._adoptable
                if signature == pending.signature
            ),
            None,
        )
        self._adoptable = [item for item in self._adoptable if item[1] != adopted]
        await self._expire_adoptable()
        pending.approval_id = adopted or str(uuid.uuid4())
        self._plugin._pending_approvals[self._session_id] = pending
        self._surfaced = _Surfaced(pending)
        self._asking.append(pending)
        if adopted:
            # No event reports the adoption, but the card is answerable again.
            self._runtime.asks.mark_dirty(self._session_id)
        return adopted is None

    async def _expire_adoptable(self) -> None:
        stale, self._adoptable = self._adoptable, []
        for _, approval_id in stale:
            await self._runtime._record_system_event(
                self._session_id,
                _EXPIRED_NOTE,
                metadata={"method": "approval.invalidated", "approval_id": approval_id},
            )

    async def _emit_card(
        self,
        pending: PendingTtyApproval,
        tool_input: dict[str, Any],
        *,
        verified: bool,
        subagent: str | None = None,
        diff_preview: dict[str, Any] | None = None,
    ) -> None:
        payload = {"tool_name": pending.tool_name, "tool_input": tool_input}
        text = format_approval_text(payload)
        kind: InteractionKind = "plan_approval" if pending.is_plan else "approval"
        interaction = InteractionEnvelope(
            kind=kind,
            request_id=pending.approval_id,
            title="Approve plan" if pending.is_plan else f"Approve {pending.tool_name}",
            body=(tool_input.get("plan") or None) if pending.is_plan else text,
            plan_item_id=pending.approval_id if pending.is_plan else None,
            choices=[
                InteractionChoice(label="approve"),
                InteractionChoice(label="decline"),
            ],
        )
        metadata: dict[str, Any] = {
            **payload,
            "approval_id": pending.approval_id,
            "call_verified": verified,
            "dialog_signature": pending.signature,
            "method": "tty_permission",
            "status": SessionStatus.WAITING_INPUT,
            INTERACTION_METADATA_KEY: interaction.to_metadata(),
        }
        if subagent:
            metadata["subagent"] = subagent
        if diff_preview is not None:
            metadata["diff_preview"] = diff_preview
        if pending.call is not None:
            if pending.call.tool_use_id is not None:
                metadata["tool_use_id"] = pending.call.tool_use_id
            # Only the call's own description: without a call the input is the
            # screen's reading.
            set_summary(metadata, call_summary(pending.call.name, pending.call.input))
        await self._runtime._emit_adapter_event(
            self._session_id,
            EventKind.APPROVAL_REQUEST,
            text,
            metadata,
            SessionStatus.WAITING_INPUT,
        )
