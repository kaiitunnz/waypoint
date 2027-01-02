"""Held delivery for agent sends (messages and shell commands), scheduled firings,
and board/inbox wakes.

Each held message records what releases it: the human (Focus, or a send that
was not submitted), the session's open dialog clearing, the session going idle
(wakes, and scheduled sends refused for another send's text), or its restore
ending (sends). Focus pauses every automatic release, and text a send left in
the session's input pauses them until it is gone. A scheduler hold pauses every
automatic release in every session, and queues each wake."""

import asyncio
import logging
import uuid
from collections import defaultdict
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, status

from waypoint.asyncio_tasks import cancel_and_wait
from waypoint.refusals import RefusalError
from waypoint.schemas import (
    HeldMessageOrigin,
    HeldMessageRecord,
    HeldReason,
    PeerInputRequest,
    PeerOutcome,
    PeerReceipt,
    PeerSend,
    PeerSender,
    SessionEnvelope,
    SessionInputRequest,
    SessionRecord,
    SessionStatus,
    ShellInputRequest,
)
from waypoint.transports import (
    InputBlockedError,
    InputNotSubmittedError,
    InputOccupiedError,
    Leftover,
)

if TYPE_CHECKING:
    from waypoint.runtime import SessionRuntime

log = logging.getLogger("waypoint.held")

# A pane-only block ends without a status edge, so delivery re-checks on this
# cadence.
DEFER_RETRY_SECONDS = 3.0
_ENDED = frozenset({SessionStatus.EXITED, SessionStatus.ERROR})
_UNDELIVERABLE = _ENDED | {SessionStatus.STARTING}


class UnsentMessageKeptError(InputNotSubmittedError):
    """A scheduled message or wake was not submitted and is now held as unsent."""

    def __init__(self, cause: str, leftover: Leftover) -> None:
        super().__init__(
            f"{cause}; this message is kept in the queue as not sent", leftover
        )


class HeldQueue:
    def __init__(self, runtime: "SessionRuntime") -> None:
        self._runtime = runtime
        # Claimed held id -> session id. A cancel before dispatch stops the
        # delivery; one during dispatch is a 409.
        self._in_flight: dict[str, str] = {}
        self._cancelled: set[str] = set()
        self._dispatching: set[str] = set()
        # Serializes the hold-or-deliver decision so held items keep their order.
        self._send_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        # Sessions with automatic items, and their drain bookkeeping.
        self._auto_held: set[str] = set()
        self._draining: set[str] = set()
        self._rerun: set[str] = set()
        self._retries: dict[str, asyncio.TimerHandle] = {}
        # Session id -> when its pane was first seen not taking input in the
        # current wait.
        self._unready_since: dict[str, float] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._stopped = False

    def start(self) -> None:
        self._auto_held = self._runtime.storage.auto_held_session_ids()

    def refuse_ended(self, session: SessionRecord, server_id: str) -> None:
        """Refuse a linked server's message to a session that has ended, where its
        link may not reopen one. A session being restored has not ended."""
        if session.status not in _ENDED or self._runtime.restores.holds_sends(
            session.id
        ):
            return
        link = self._runtime.storage.links.get(server_id)
        if link is None or link.incoming is None or not link.incoming.reopen:
            raise RefusalError(
                status.HTTP_409_CONFLICT,
                "That session has ended, and this link does not let you reopen it",
                "link-session-ended",
            )

    def refuse_unlinked(self, sender: PeerSender) -> None:
        """Refuse a message whose link has ended since the other server sent it."""
        if not self._linked(sender):
            raise RefusalError(
                status.HTTP_409_CONFLICT, "That link has ended", "link-ended"
            )

    def _linked(self, sender: PeerSender) -> bool:
        link = self._runtime.storage.links.get(sender.server_id)
        return link is not None and link.incoming is not None

    async def stop(self) -> None:
        self._stopped = True
        for handle in self._retries.values():
            handle.cancel()
        self._retries.clear()
        await cancel_and_wait(*self._tasks)

    async def deliver(
        self,
        session_id: str,
        request: SessionInputRequest,
        origin: HeldMessageOrigin,
    ) -> SessionRecord | HeldMessageRecord:
        if isinstance(request, PeerInputRequest):
            self.refuse_ended(
                self._runtime.get_session(session_id), request.peer_sender.server_id
            )
        if self._runtime.get_session(session_id).focus:
            return await self._hold(session_id, request, origin, HeldReason.FOCUS)
        wake = origin is HeldMessageOrigin.WAKE
        if self._runtime.restores.holds_sends(session_id):
            # No send lock: a send that reopened the session holds it until the
            # restore ends.
            reason = HeldReason.IDLE if wake else HeldReason.RESTORE
            record = await self._hold(session_id, request, origin, reason)
        else:
            async with self._send_locks[session_id]:
                session = self._runtime.get_session(session_id)
                linked = isinstance(request, PeerInputRequest)
                if isinstance(request, PeerInputRequest):
                    # Again, as the link or the session may have ended while
                    # this one waited its turn.
                    self.refuse_unlinked(request.peer_sender)
                    self.refuse_ended(session, request.peer_sender.server_id)
                if session.focus:
                    return await self._hold(
                        session_id, request, origin, HeldReason.FOCUS
                    )
                if not wake:
                    # An unavailable session queues no send either.
                    self._runtime.availability.require(session)
                queued = self._queued_behind_restore(session, linked)
                occupied = False
                if not queued and await self._deliverable_now(session, wake, linked):
                    started = datetime.now(UTC)
                    try:
                        delivered = await self._runtime.handle_input(
                            session_id, request
                        )
                    except InputBlockedError:
                        pass
                    except InputOccupiedError:
                        if origin is HeldMessageOrigin.AGENT:
                            raise
                        occupied = True
                    except InputNotSubmittedError as exc:
                        if origin is HeldMessageOrigin.AGENT:
                            raise
                        # Only an agent sender keeps its own message.
                        await self._hold(
                            session_id,
                            request,
                            origin,
                            HeldReason.UNSENT,
                            stranded_at=self._stranded_at(
                                session_id, request.text, exc.leftover, started, None
                            ),
                        )
                        raise UnsentMessageKeptError(exc.detail, exc.leftover) from exc
                    else:
                        if wake and self._runtime.storage.delete_held_wake(session_id):
                            await self._publish(session_id)
                        return delivered
                if wake or occupied:
                    reason = HeldReason.IDLE
                else:
                    reason = HeldReason.RESTORE if queued else HeldReason.DIALOG
                record = await self._hold(session_id, request, origin, reason)
                if queued and not wake and session.status is SessionStatus.EXITED:
                    # Under the send lock, so only one send reopens it.
                    try:
                        await self._reopen(session_id)
                    except BaseException:
                        # The caller sends it again, so no copy may stay held.
                        if self._runtime.storage.take_held_message(record.id):
                            self._unpin(record)
                        raise
        self._auto_held.add(session_id)
        self.kick(session_id)
        return record

    def drop_submitted(
        self,
        session_id: str,
        submitted_at: datetime,
        matches: Callable[[str], bool],
    ) -> None:
        """Drop a held message the agent has received, so the queue cannot send it
        again: one whose text a send left in the input, or a held wake."""
        if not self._stopped:
            self._spawn(self._drop_submitted(session_id, submitted_at, matches))

    async def _drop_submitted(
        self,
        session_id: str,
        submitted_at: datetime,
        matches: Callable[[str], bool],
    ) -> None:
        # Under the send lock, so a delivery under way has first held what it did
        # not submit.
        async with self._send_locks[session_id]:
            for record in self._runtime.storage.list_held_messages(session_id):
                since = record.stranded_at
                if record.origin is HeldMessageOrigin.WAKE:
                    since = since or record.created_at
                # A message with attachments reads differently once sent.
                if (
                    since is not None
                    and since <= submitted_at
                    and not record.attachments
                    and matches(_typed(record.text, record.shell))
                ):
                    if self._runtime.storage.take_held_message(record.id):
                        await self._publish(session_id)
                    return

    async def _reopen(self, session_id: str) -> None:
        """Reopen an exited session for a send queued behind what it still holds."""
        try:
            await self._runtime.reattach(session_id)
        except HTTPException as exc:
            # The send stays held for the next reconnect.
            log.warning("could not reopen session %s: %s", session_id, exc.detail)

    def _queued_behind_restore(self, session: SessionRecord, linked: bool) -> bool:
        """Whether a send waits for a restore, or behind sends still held from
        one. Only a linked server's waits behind another of those."""
        return self._runtime.restores.holds_sends(session.id) or (
            self._runtime.storage.has_held_messages(
                session.id, HeldReason.RESTORE, linked=linked
            )
        )

    async def _deliverable_now(
        self, session: SessionRecord, wake: bool, linked: bool
    ) -> bool:
        # Queue behind items waiting on a dialog so delivery keeps its order. A
        # linked server's message may be waiting for its agent instead, so no
        # other send queues behind it: a dialog holds them by itself.
        if self._runtime.storage.has_held_messages(
            session.id, HeldReason.DIALOG, linked=linked
        ):
            return False
        if not wake:
            return True
        # A wake also waits for the input to clear and for a hold to end. The
        # hold is read last: it can land while the probe awaits.
        return (
            self._runtime.wake_eligible(session)
            and not await self._runtime.transport_for(session).holds_unsubmitted_input(
                session
            )
            and not self._runtime.scheduler.is_held()
        )

    async def _hold(
        self,
        session_id: str,
        request: SessionInputRequest,
        origin: HeldMessageOrigin,
        hold_reason: HeldReason,
        stranded_at: datetime | None = None,
    ) -> HeldMessageRecord:
        self._runtime.resolve_attachments(session_id, request.attachments)
        peer = request if isinstance(request, PeerInputRequest) else None
        record = HeldMessageRecord(
            id=uuid.uuid4().hex,
            session_id=session_id,
            origin=origin,
            sender_session_id=request.sender_session_id,
            sender_title=self._title_of(request.sender_session_id),
            peer_sender=peer.peer_sender if peer else None,
            shell=isinstance(request, ShellInputRequest),
            text=request.text,
            submit=request.submit,
            command=request.command,
            items=request.items,
            attachments=list(request.attachments or []),
            created_at=datetime.now(UTC),
            hold_reason=hold_reason,
            stranded_at=stranded_at,
        )
        self._pin(record)
        receipt = None
        if peer is not None:
            # Nothing is awaited from here to the write, so removing the link
            # finds this row or this finds the link gone.
            self.refuse_unlinked(peer.peer_sender)
        if peer is not None and peer.message_id is not None:
            outcome = PeerOutcome(
                send=PeerSend.HELD, held_reason=hold_reason, can_reply=peer.can_reply
            )
            receipt = PeerReceipt(peer.message_id, outcome.model_dump_json())
        if self._runtime.storage.create_held_message(record, receipt):
            await self._publish(session_id)
        else:
            self._unpin(record)
        return record

    async def release(self, held_id: str) -> SessionRecord:
        record = self._runtime.storage.take_held_message(held_id)
        if record is None:
            raise _not_found()
        async with self._send_locks[record.session_id]:
            await self._deliver_claimed(record, released=True)
        return self._runtime.get_session(record.session_id)

    async def release_all(self, session_id: str) -> SessionRecord:
        self._runtime.get_session(session_id)
        async with self._send_locks[session_id]:
            for held in self._runtime.storage.list_held_messages(session_id):
                record = self._runtime.storage.take_held_message(held.id)
                if record is not None:
                    await self._deliver_claimed(record, released=True)
        return self._runtime.get_session(session_id)

    async def cancel(self, held_id: str) -> None:
        if held_id in self._dispatching:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="held message is already being delivered",
            )
        if held_id in self._in_flight:
            self._cancelled.add(held_id)
            return
        record = self._runtime.storage.take_held_message(held_id)
        if record is None:
            raise _not_found()
        self._unpin(record)
        await self._publish(record.session_id)

    async def cancel_all(self, session_id: str) -> None:
        self._runtime.get_session(session_id)
        self._cancelled.update(
            held_id
            for held_id, owner in self._in_flight.items()
            if owner == session_id and held_id not in self._dispatching
        )
        for record in self._runtime.storage.take_held_messages(session_id):
            self._unpin(record)
        await self._publish(session_id)

    def drain(self, session_ids: set[str]) -> None:
        """Deliver automatic items for sessions that reached a new state."""
        for session_id in session_ids & self._auto_held:
            self.kick(session_id)

    def drain_all(self) -> None:
        """Deliver automatic items for every session that has some."""
        self.drain(self._auto_held)

    def kick(self, session_id: str) -> None:
        """Deliver automatic items after something changed for the session."""
        # Each change gives a pane that takes no input its full wait again.
        self._unready_since.pop(session_id, None)
        self._start_drain(session_id)

    def _start_drain(self, session_id: str) -> None:
        if self._stopped:
            return
        if session_id in self._draining:
            self._rerun.add(session_id)
            return
        self._draining.add(session_id)
        self._spawn(self._drain(session_id))

    def _spawn(self, work: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _drain(self, session_id: str) -> None:
        try:
            while True:
                self._rerun.discard(session_id)
                await self._release_auto(session_id)
                if session_id not in self._rerun:
                    return
        except Exception:
            log.exception("held message drain failed", extra={"session": session_id})
        finally:
            self._draining.discard(session_id)

    async def _release_auto(self, session_id: str) -> None:
        session = self._runtime.storage.get_session(session_id)
        if session is None:
            self._auto_held.discard(session_id)
            return
        if (
            session.focus
            or session.status in _UNDELIVERABLE
            or self._runtime.restores.pauses_delivery(session_id)
            or self._runtime.scheduler.is_held()
        ):
            return
        async with self._send_locks[session_id]:
            # A linked server's messages wait for the agent to be there to take
            # them, in order among themselves. What else is held goes past.
            agent_away = False
            for held in self._runtime.storage.list_held_messages(session_id):
                if held.hold_reason.manual or (
                    agent_away and held.peer_sender is not None
                ):
                    continue
                current = self._runtime.storage.get_session(session_id)
                # A restart or close can begin while an earlier item goes out.
                if (
                    current is None
                    or current.focus
                    or self._runtime.restores.pauses_delivery(session_id)
                ):
                    break
                session = current
                if held.hold_reason is not HeldReason.DIALOG and not self._ready_for(
                    held, session
                ):
                    continue
                # Per item: an interface switch can change it between two.
                transport = self._runtime.transport_for(session)
                if transport.has_pending_approval(session):
                    break  # the response or invalidation is the next edge
                if await transport.input_blocked(
                    session
                ) or await transport.holds_unsubmitted_input(session):
                    # Neither clears with a state change, and the wait for the
                    # input box starts once they are gone.
                    self._unready_since.pop(session_id, None)
                    self._retry_later(session_id)
                    break
                if held.peer_sender is None:
                    if not await transport.ready_for_input(session):
                        self._await_input_box(session_id)
                        break
                elif not await transport.input_reaches_agent(session):
                    self._await_input_box(session_id)
                    agent_away = True
                    continue
                self._unready_since.pop(session_id, None)
                # Read again: a hold can land while the transport is probed.
                if self._runtime.scheduler.is_held():
                    break
                record = self._runtime.storage.take_held_message(held.id)
                if record is None:
                    continue
                try:
                    await self._deliver_claimed(record)
                except (InputBlockedError, InputOccupiedError):
                    self._retry_later(session_id)
                    break
                except InputNotSubmittedError as exc:
                    log.warning(
                        "held message %s was not submitted: %s", record.id, exc.detail
                    )
                    # The items behind it wait while its text is in the input.
                    self._retry_later(session_id)
                    break
                except Exception as exc:
                    if (
                        isinstance(exc, RefusalError)
                        and exc.code == "link-session-ended"
                    ):
                        # It ended as it was probed. The message stays held.
                        break
                    log.exception(
                        "held message delivery failed", extra={"held": record.id}
                    )
        if all(
            held.hold_reason.manual
            for held in self._runtime.storage.list_held_messages(session_id)
        ):
            self._auto_held.discard(session_id)

    def _ready_for(self, held: HeldMessageRecord, session: SessionRecord) -> bool:
        """Whether a message waiting on the session's state may go out."""
        if held.hold_reason is HeldReason.RESTORE:
            # A send queued behind a restore follows an interrupted turn, as a
            # fresh send would. A pane, after an interface switch, takes input
            # mid-turn.
            driver = self._runtime.registry.plugin_for(session)
            if (
                session.status is SessionStatus.INTERRUPTED
                or driver.capabilities.has_terminal_pane
            ):
                return True
        return self._runtime.wake_eligible(session)

    def _await_input_box(self, session_id: str) -> None:
        """Check a pane that takes no input again, but only for the restore
        timeout. A message sent into a booting pane is lost, so past that it
        stays held until the session's next state change."""
        now = asyncio.get_running_loop().time()
        since = self._unready_since.setdefault(session_id, now)
        if now - since < self._runtime.settings.session_restore_timeout_seconds:
            self._retry_later(session_id)
        else:
            log.warning("messages held for %s wait for its input box", session_id)

    def _retry_later(self, session_id: str) -> None:
        if self._stopped or session_id in self._retries:
            return

        def fire() -> None:
            self._retries.pop(session_id, None)
            self._start_drain(session_id)

        self._retries[session_id] = asyncio.get_running_loop().call_later(
            DEFER_RETRY_SECONDS, fire
        )

    async def drop_from(self, server_id: str) -> None:
        """Drop every message still held from a linked server."""
        records = self._runtime.storage.take_held_messages_from(server_id)
        for session_id in {record.session_id for record in records}:
            await self._publish(session_id)

    async def _deliver_claimed(
        self, record: HeldMessageRecord, released: bool = False
    ) -> None:
        self._in_flight[record.id] = record.session_id
        request: SessionInputRequest
        if record.shell:
            request = ShellInputRequest(
                text=record.text, sender_session_id=record.sender_session_id
            )
        elif record.peer_sender is not None:
            request = PeerInputRequest(
                text=record.text, peer_sender=record.peer_sender, released=released
            )
        else:
            request = SessionInputRequest(
                text=record.text,
                submit=record.submit,
                command=record.command,
                items=record.items,
                attachments=record.attachments or None,
            )
        try:
            try:
                await self._publish(record.session_id)
                prepared = await self._runtime.prepare_input(record.session_id, request)
            except (Exception, asyncio.CancelledError):
                # Nothing reached the transcript: put it back.
                self._put_back(record)
                raise
            if record.id in self._cancelled or self._dropped_with_link(record):
                self._unpin(record)
                return
            self._dispatching.add(record.id)
            started = datetime.now(UTC)
            try:
                await self._runtime.dispatch_input(prepared)
            except (InputBlockedError, InputOccupiedError):
                # Nothing was typed; keep the item for the next edge.
                self._put_back(record)
                raise
            except Exception as exc:
                if self._runtime.restores.pauses_delivery(record.session_id):
                    # A restart or close took the process, and anything typed
                    # into it, mid-send.
                    self._put_back(record)
                elif isinstance(exc, InputNotSubmittedError):
                    stranded_at = self._stranded_at(
                        record.session_id,
                        _typed(record.text, record.shell),
                        exc.leftover,
                        started,
                        record.stranded_at,
                    )
                    update = {
                        "hold_reason": HeldReason.UNSENT,
                        "stranded_at": stranded_at,
                    }
                    self._put_back(record.model_copy(update=update))
                else:
                    self._unpin(record)
                raise
            self._unpin(record)
        finally:
            self._in_flight.pop(record.id, None)
            self._cancelled.discard(record.id)
            self._dispatching.discard(record.id)
            await self._publish(record.session_id)

    def _stranded_at(
        self,
        session_id: str,
        text: str,
        leftover: Leftover,
        started: datetime,
        previous: datetime | None,
    ) -> datetime | None:
        """``stranded_at`` for a message that a send left unsent."""
        match leftover:
            case Leftover.LEFT:
                return started
            case Leftover.REMOVED:
                return None
            case Leftover.ALREADY_THERE:
                # The copy in the input is this message's, unless another held one
                # accounts for it.
                accounted = any(
                    other.stranded_at is not None
                    and _typed(other.text, other.shell) == text
                    for other in self._runtime.storage.list_held_messages(session_id)
                )
                return previous or (None if accounted else started)
            case Leftover.UNTYPED:
                return previous

    def _put_back(self, record: HeldMessageRecord) -> None:
        """Re-hold a claimed item unless it was cancelled, or its link ended,
        meanwhile."""
        restored = (
            record.id not in self._cancelled
            and not self._dropped_with_link(record)
            and self._runtime.storage.create_held_message(record)
        )
        if not restored:
            self._unpin(record)
        elif not record.hold_reason.manual:
            self._auto_held.add(record.session_id)

    def _dropped_with_link(self, record: HeldMessageRecord) -> bool:
        return record.peer_sender is not None and not self._linked(record.peer_sender)

    def _title_of(self, session_id: str | None) -> str | None:
        sender = self._runtime.storage.get_session(session_id) if session_id else None
        return sender.title if sender else None

    def _pin(self, record: HeldMessageRecord) -> None:
        if record.attachments:
            self._runtime.attachments.mark_held_references(
                record.session_id, record.id, record.attachments
            )

    def _unpin(self, record: HeldMessageRecord) -> None:
        if record.attachments:
            self._runtime.attachments.release_held_references(
                record.session_id, record.id, record.attachments
            )

    def envelope(self, session_id: str) -> SessionEnvelope:
        held = self._runtime.storage.list_held_messages(session_id)
        return SessionEnvelope(
            type="held_messages",
            payload={
                "session_id": session_id,
                "held_messages": [record.model_dump(mode="json") for record in held],
            },
        )

    async def _publish(self, session_id: str) -> None:
        await self._runtime.broadcast.publish(
            self.envelope(session_id), session_id=session_id
        )


def _typed(text: str, shell: bool) -> str:
    """What a held message looks like once typed into a session's input: a
    command is typed behind a ``!``."""
    return f"!{text}" if shell else text


def _not_found() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND, detail="held message not found"
    )
