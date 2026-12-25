"""Pending AskUserQuestion tracking: snapshots, reconciliation, cancellation,
and the per-request operation guard.

Durable events are the source of truth (see :mod:`waypoint.questions`). This
module derives the session's open-question snapshot from them, asks the plugin
which questions are live, records a closure for those the provider has ended,
and pushes ``pending_questions`` envelopes when the snapshot changes.
"""

import asyncio
import logging
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, status

from waypoint.backends.base import QuestionLifecycle
from waypoint.questions import (
    ASK_QUESTION_ANSWER,
    ASK_QUESTION_CANCELLED,
    ASK_QUESTION_CLOSED,
    ASK_USER_QUESTION_TOOL,
    QUESTION_PARKS_TURN_KEY,
    QUESTION_RESOLUTION_NOTE_KINDS,
    QuestionCloseReason,
    QuestionDecline,
    QuestionLiveness,
)
from waypoint.schemas import (
    EventKind,
    EventRecord,
    PendingQuestion,
    PendingQuestionAvailability,
    PendingQuestionsSnapshot,
    SessionEnvelope,
    SessionRecord,
    SessionStatus,
)

if TYPE_CHECKING:
    from waypoint.runtime import SessionRuntime

log = logging.getLogger("waypoint.pending_questions")

_Signature = tuple[tuple[str, str], ...]

_AVAILABILITY: dict[QuestionLiveness, PendingQuestionAvailability] = {
    QuestionLiveness.ACTIONABLE: "actionable",
    QuestionLiveness.STARTING: "starting",
    QuestionLiveness.UNAVAILABLE: "unavailable",
}


class PendingQuestionTracker:
    def __init__(self, runtime: "SessionRuntime") -> None:
        self._runtime = runtime
        # (session_id, tool_use_id) pairs with an answer or cancel in flight.
        self._operations: set[tuple[str, str]] = set()
        self._reconcile_locks: defaultdict[str, asyncio.Lock] = defaultdict(
            asyncio.Lock
        )
        # Sessions whose question state may have changed since the last flush.
        self._dirty: set[str] = set()
        # Last computed open ids, signature, and revision per session.
        self._open_ids: dict[str, frozenset[str]] = {}
        self._signatures: dict[str, tuple[_Signature, int]] = {}
        self._published: dict[str, _Signature] = {}
        self._revision = 0
        # Text an answer made the agent hand back, held until the reply takes it.
        self._handed_back: dict[str, str] = {}

    # ── Handed-back text ─────────────────────────────────────────────────

    def hand_back(self, session_id: str, text: str) -> None:
        """Note text the agent returned unsent in answering a question, for the
        answering client's message box."""
        self._handed_back[session_id] = text

    def take_handed_back(self, session_id: str) -> str | None:
        return self._handed_back.pop(session_id, None)

    # ── Operation guard ──────────────────────────────────────────────────

    @contextmanager
    def operation(self, session_id: str, tool_use_id: str) -> Iterator[None]:
        """Serialize answer/cancel for one request.

        Hold it from provider delivery until the durable answer or cancel event
        is persisted, so a concurrent operation gets a 409 instead of a second
        provider response and reconciliation never closes the request mid-way.
        """
        key = (session_id, tool_use_id)
        if key in self._operations:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="question operation already in progress",
            )
        self._operations.add(key)
        try:
            yield
        finally:
            self._operations.discard(key)
            self.mark_dirty(session_id)

    def busy(self, session_id: str, tool_use_id: str) -> bool:
        """Whether an answer or cancel for the request is in flight."""
        return (session_id, tool_use_id) in self._operations

    def resolve_open(self, session_id: str, tool_use_id: str | None) -> EventRecord:
        """The open question ``tool_use_id`` names, or the newest when it is
        ``None``."""
        events = self._runtime.storage.open_question_events(session_id)
        if tool_use_id is None:
            if not events:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="no pending question for this session",
                )
            return events[-1]
        for event in events:
            if event.metadata.get("tool_use_id") == tool_use_id:
                return event
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="question is no longer open",
        )

    def settle_idle(
        self, session_id: str, status: SessionStatus | None, resolving_id: Any
    ) -> tuple[SessionStatus | None, bool]:
        """The status to store, and whether the session is ``awaiting_answer``.

        An ``IDLE`` stays ``WAITING_INPUT`` while an actionable question other
        than ``resolving_id`` is open. It is ``awaiting_answer`` unless a request
        parks the turn: an agent whose questions block it, a question marked as
        parking it, or a pending approval.
        """
        if status != SessionStatus.IDLE:
            return status, False
        session = self._runtime.storage.get_session(session_id)
        if session is None:
            return status, False
        events = {
            str(event.metadata["tool_use_id"]): event
            for event in self._runtime.storage.open_question_events(session_id)
            if event.metadata["tool_use_id"] != resolving_id
        }
        actionable = [
            events[tool_use_id]
            for tool_use_id, state in self.liveness(session, list(events)).items()
            if state is QuestionLiveness.ACTIONABLE
        ]
        if not actionable:
            return status, False
        plugin = self._runtime.registry.plugin_for(session)
        at_rest = (
            isinstance(plugin, QuestionLifecycle)
            and not plugin.question_parks_turn
            and not any(
                event.metadata.get(QUESTION_PARKS_TURN_KEY) for event in actionable
            )
            and not self._runtime.transport_for(session).has_pending_approval(session)
        )
        return SessionStatus.WAITING_INPUT, at_rest

    # ── Answers ─────────────────────────────────────────────────────────

    async def record_answer(
        self,
        session_id: str,
        tool_use_id: str,
        answer: str,
        answers: list[dict[str, Any]] | None,
    ) -> SessionRecord:
        """Record an answer the plugin delivered as an ordinary message: the
        durable answer event, then a synthetic tool_result that closes the
        stand-in card. Call inside :meth:`operation`."""
        extra: dict[str, Any] = {
            "kind": ASK_QUESTION_ANSWER,
            "tool_use_id": tool_use_id,
        }
        if answers:
            extra["answers"] = answers
        # Flip status to RUNNING before recording the answer so the broadcast
        # snapshot shows the spinner immediately, matching handle_input.
        updated = self._runtime.storage.update_session(
            session_id, status=SessionStatus.RUNNING
        )
        # Persist the durable answer event before the synthetic tool_result:
        # the transcript derives "answered" from this user event, so a live
        # client that saw the result first would briefly render the card as
        # closed-unanswered.
        await self._runtime._record_user_event(
            session_id, answer, submit=True, extra_metadata=extra
        )
        await self._runtime._emit_adapter_event(
            session_id,
            EventKind.TOOL_RESULT,
            "User answered the question.",
            {
                "method": "user.tool_result",
                "item_id": tool_use_id,
                "tool_use_id": tool_use_id,
                "is_error": False,
            },
            SessionStatus.RUNNING,
        )
        return updated

    # ── Cancellation ────────────────────────────────────────────────────

    async def cancel(
        self, session: SessionRecord, tool_use_id: str | None
    ) -> SessionRecord:
        """Decline ``tool_use_id`` (the newest open question when ``None``) with
        the provider and record the cancellation.

        Records nothing when the provider decline fails.
        """
        plugin = self._runtime.registry.plugin_for(session)
        if not isinstance(plugin, QuestionLifecycle):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"cancelling questions is not supported for {session.backend}",
            )
        tool_use_id = self.resolve_open(session.id, tool_use_id).metadata["tool_use_id"]
        with self.operation(session.id, tool_use_id):
            self._require_actionable(session, tool_use_id)
            outcome = await plugin.decline_question(self._runtime, session, tool_use_id)
            if outcome is QuestionDecline.MISSING:
                await self._record_closed(
                    session.id,
                    tool_use_id,
                    QuestionCloseReason.PROVIDER_CLOSED,
                    "Question closed: the agent no longer has this request",
                )
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="question is no longer open",
                )
            if outcome is QuestionDecline.FAILED:
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail="the agent did not accept the cancellation; the question is still open",
                )
            # A turn that ends sets the status through its own events.
            settled = {
                QuestionDecline.TURN_RESUMES: SessionStatus.RUNNING,
                QuestionDecline.AGENT_IDLE: SessionStatus.IDLE,
            }.get(outcome)
            current = self._runtime.get_session(session.id)
            await self._record_cancelled(
                session.id,
                tool_use_id,
                settled if self._settles(current, tool_use_id) else None,
            )
        return self._runtime.get_session(session.id)

    def _settles(self, session: SessionRecord, tool_use_id: str) -> bool:
        """Whether the session stops waiting on the human once ``tool_use_id``
        is cancelled."""
        if session.status is not SessionStatus.WAITING_INPUT:
            return False
        if self._runtime.transport_for(session).has_pending_approval(session):
            return False
        others = [
            other
            for other in self._runtime.storage.open_question_tool_use_ids(session.id)
            if other != tool_use_id
        ]
        return all(
            state is QuestionLiveness.CLOSED
            for state in self.liveness(session, others).values()
        )

    # ── Durable resolution notes ─────────────────────────────────────────

    async def _record_cancelled(
        self,
        session_id: str,
        tool_use_id: str,
        status: SessionStatus | None = None,
    ) -> None:
        await self._runtime._record_system_event(
            session_id,
            "Question cancelled by user",
            status=status,
            metadata={"kind": ASK_QUESTION_CANCELLED, "tool_use_id": tool_use_id},
        )

    async def _record_closed(
        self,
        session_id: str,
        tool_use_id: str,
        reason: QuestionCloseReason,
        text: str,
        status: SessionStatus | None = None,
    ) -> None:
        await self._runtime._record_system_event(
            session_id,
            text,
            status=status,
            metadata={
                "kind": ASK_QUESTION_CLOSED,
                "tool_use_id": tool_use_id,
                "reason": reason.value,
            },
        )

    async def close(self, session_id: str, tool_use_id: str, text: str) -> None:
        """Record a closure for one open question, unless it is in flight."""
        if self.busy(session_id, tool_use_id):
            return
        if tool_use_id not in self._runtime.storage.open_question_tool_use_ids(
            session_id
        ):
            return
        await self._record_closed(
            session_id, tool_use_id, QuestionCloseReason.PROVIDER_CLOSED, text
        )

    async def close_open(self, session_id: str, text: str) -> None:
        """Record a closure for every open question not in flight; a session
        awaiting their answer goes idle."""
        session = self._runtime.storage.get_session(session_id)
        settled = (
            SessionStatus.IDLE
            if session is not None and session.awaiting_answer
            else None
        )
        for tool_use_id in self._runtime.storage.open_question_tool_use_ids(session_id):
            if (session_id, tool_use_id) in self._operations:
                continue
            await self._record_closed(
                session_id,
                tool_use_id,
                QuestionCloseReason.PROVIDER_CLOSED,
                text,
                settled,
            )

    # ── Liveness, snapshot, reconciliation ──────────────────────────────

    def liveness(
        self, session: SessionRecord, tool_use_ids: list[str]
    ) -> dict[str, QuestionLiveness]:
        if not tool_use_ids:
            return {}
        if self._runtime.availability.reason(session):
            return dict.fromkeys(tool_use_ids, QuestionLiveness.UNAVAILABLE)
        plugin = self._runtime.registry.plugin_for(session)
        if not isinstance(plugin, QuestionLifecycle):
            # A driver without the protocol can never answer (e.g. a
            # claude_tty session switched to the generic tmux interface).
            return dict.fromkeys(tool_use_ids, QuestionLiveness.CLOSED)
        result = plugin.question_liveness(self._runtime, session, tool_use_ids)
        return {
            tid: result.get(tid, QuestionLiveness.UNAVAILABLE) for tid in tool_use_ids
        }

    def _require_actionable(self, session: SessionRecord, tool_use_id: str) -> None:
        state = self.liveness(session, [tool_use_id])[tool_use_id]
        if state is QuestionLiveness.ACTIONABLE:
            return
        if state is QuestionLiveness.STARTING:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="the agent is not ready for a reply to this question yet",
            )
        if state is QuestionLiveness.CLOSED:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="question is no longer open",
            )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="session is not running; resume it to act on this question",
        )

    def open_questions(
        self, session: SessionRecord
    ) -> tuple[list[str], list[PendingQuestion]]:
        """The session's open question ids, and those of them the provider has
        not ended. Reads state only."""
        events = self._runtime.storage.open_question_events(session.id)
        ids = [str(event.metadata["tool_use_id"]) for event in events]
        liveness = self.liveness(session, ids)
        questions = [
            PendingQuestion(
                tool_use_id=tid,
                event=event,
                availability=_AVAILABILITY[liveness[tid]],
            )
            for tid, event in zip(ids, events, strict=True)
            if liveness[tid] is not QuestionLiveness.CLOSED
        ]
        return ids, questions

    def compute(self, session_id: str) -> PendingQuestionsSnapshot:
        """Snapshot of the session's open questions, omitting those the
        provider has ended."""
        session = self._runtime.get_session(session_id)
        ids, questions = self.open_questions(session)
        self._open_ids[session_id] = frozenset(ids)
        signature: _Signature = tuple(
            (question.tool_use_id, question.availability) for question in questions
        )
        cached = self._signatures.get(session_id)
        if cached is None or cached[0] != signature:
            self._revision += 1
            cached = (signature, self._revision)
            self._signatures[session_id] = cached
        return PendingQuestionsSnapshot(
            questions=questions,
            as_of_sequence=self._runtime.storage.max_sequence(session_id),
            revision=cached[1],
        )

    async def reconcile(self, session_id: str) -> None:
        """Record a closure for each open question the provider has ended."""
        async with self._reconcile_locks[session_id]:
            session = self._runtime.storage.get_session(session_id)
            if session is None:
                return
            ids = self._runtime.storage.open_question_tool_use_ids(session_id)
            liveness = self.liveness(session, ids)
            for tool_use_id in ids:
                if liveness.get(tool_use_id) is not QuestionLiveness.CLOSED:
                    continue
                # Re-check per id: an answer or cancel may have resolved it, or
                # be resolving it, since the snapshot above.
                if (session_id, tool_use_id) in self._operations:
                    continue
                if tool_use_id not in self._runtime.storage.open_question_tool_use_ids(
                    session_id
                ):
                    continue
                await self._record_closed(
                    session_id,
                    tool_use_id,
                    QuestionCloseReason.PROVIDER_CLOSED,
                    "Question closed: the agent is no longer waiting for an answer",
                )

    # ── Live publication ────────────────────────────────────────────────

    def mark_dirty(self, session_id: str) -> None:
        self._dirty.add(session_id)
        self._runtime.wake_session_flusher()

    def note_event(self, event: EventRecord) -> None:
        """Flag the session when ``event`` can change its open questions."""
        if is_question_lifecycle_event(event, self._open_ids.get(event.session_id)):
            self._dirty.add(event.session_id)

    async def flush(self, changed_session_ids: set[str]) -> None:
        """Reconcile and publish each changed snapshot. Sessions with open
        questions re-check whenever their state changes, since liveness can
        change without a question event."""
        for session_id in changed_session_ids | self._dirty:
            try:
                await self._flush_session(session_id)
            except Exception:
                log.exception(
                    "pending-question flush failed", extra={"session_id": session_id}
                )

    async def _flush_session(self, session_id: str) -> None:
        if session_id not in self._dirty and not self._open_ids.get(session_id):
            return
        self._dirty.discard(session_id)
        try:
            await self.reconcile(session_id)
            snapshot = self.compute(session_id)
        except HTTPException:
            self.forget(session_id)
            return
        signature = self._signatures[session_id][0]
        if self._published.get(session_id) == signature:
            return
        self._published[session_id] = signature
        await self._runtime.broadcast.publish(
            self.envelope(snapshot), session_id=session_id
        )

    @staticmethod
    def envelope(snapshot: PendingQuestionsSnapshot) -> SessionEnvelope:
        return SessionEnvelope(
            type="pending_questions", payload=snapshot.model_dump(mode="json")
        )

    def forget(self, session_id: str) -> None:
        self._dirty.discard(session_id)
        self._open_ids.pop(session_id, None)
        self._signatures.pop(session_id, None)
        self._published.pop(session_id, None)
        self._reconcile_locks.pop(session_id, None)


def is_question_lifecycle_event(
    event: EventRecord, open_ids: frozenset[str] | None
) -> bool:
    metadata = event.metadata if isinstance(event.metadata, dict) else {}
    if event.kind is EventKind.TOOL_CALL:
        return metadata.get("tool_name") == ASK_USER_QUESTION_TOOL
    if event.kind is EventKind.USER_INPUT:
        return metadata.get("kind") == ASK_QUESTION_ANSWER
    if event.kind is EventKind.SYSTEM_NOTE:
        return metadata.get("kind") in QUESTION_RESOLUTION_NOTE_KINDS
    if event.kind is EventKind.TOOL_RESULT and open_ids:
        return metadata.get("tool_use_id") in open_ids
    return False
