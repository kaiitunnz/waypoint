"""A linked server's message, from its arrival to the session's input: taken in
once, within the link's limits, under a header this server writes."""

import asyncio
import hashlib
import json
import logging
import unicodedata
from datetime import UTC, datetime, timedelta
from itertools import islice
from typing import Literal, NamedTuple

from fastapi import HTTPException, status

from waypoint.backends.pane_text import as_typed
from waypoint.links.limits import (
    CHAIN_QUIET,
    MAX_CHAIN,
    MAX_MESSAGE_CHARS,
    MAX_MESSAGES_PER_HOUR,
    MAX_TITLE_CHARS,
    MESSAGE_MEMORY,
)
from waypoint.links.records import Link
from waypoint.links.visibility import linked_session
from waypoint.links.wire import PeerMessageRequest
from waypoint.refusals import RefusalCode, RefusalError
from waypoint.runtime import SessionRuntime
from waypoint.schemas import (
    HeldMessageOrigin,
    HeldMessageRecord,
    PeerInputRequest,
    PeerOutcome,
    PeerSend,
    PeerSender,
)
from waypoint.transports import InputNotSubmittedError, Leftover

log = logging.getLogger("waypoint.links")

# How a header starts, which no line of a message may.
_HEADER_START = "[wp-msg"
# Characters Unicode counts as letters or symbols that show as blank.
_BLANKS = frozenset("\u115f\u1160\u2800")


class _Chain(NamedTuple):
    direction: Literal["in", "out"]
    length: int
    at: datetime


class Chains:
    """How far two sessions on two servers have answered each other: one message
    each time the direction turns, starting over after a quiet spell or once the
    human writes to the session here."""

    def __init__(self) -> None:
        self._chains: dict[tuple[str, str, str], _Chain] = {}

    def received(
        self, session_id: str, server_id: str, peer_session_id: str, now: datetime
    ) -> tuple[int, bool]:
        """How long the chain would be with a message from there, and whether
        that message answers one sent from here."""
        chain = self._live((session_id, server_id, peer_session_id), now)
        if chain is None:
            return 1, False
        if chain.direction == "out":
            return chain.length + 1, True
        return chain.length, False

    def note(
        self,
        session_id: str,
        server_id: str,
        peer_session_id: str,
        direction: Literal["in", "out"],
        now: datetime,
    ) -> None:
        key = (session_id, server_id, peer_session_id)
        chain = self._live(key, now)
        length = 1 if chain is None else chain.length + (chain.direction != direction)
        self._chains[key] = _Chain(direction, length, now)

    def human_wrote(self, session_id: str) -> None:
        for key in [key for key in self._chains if key[0] == session_id]:
            del self._chains[key]

    def _live(self, key: tuple[str, str, str], now: datetime) -> _Chain | None:
        chain = self._chains.get(key)
        if chain is not None and now - chain.at >= CHAIN_QUIET:
            del self._chains[key]
            return None
        return chain


class PeerDelivery:
    def __init__(self, runtime: SessionRuntime) -> None:
        self._runtime = runtime
        self._store = runtime.storage.links
        self.chains = Chains()
        # Handovers under way, by link and message id, for a repeat to join.
        self._runs: dict[tuple[str, str], asyncio.Task[PeerOutcome]] = {}

    async def receive(
        self, link: Link, session_id: str, request: PeerMessageRequest
    ) -> PeerOutcome:
        """Hand a linked server's message to the session, once for its id: a
        repeat gets the first outcome, or ``unknown`` where there is none."""
        key = (link.server_id, request.message_id)
        fingerprint = _fingerprint(session_id, request)
        if (seen := self._store.message(*key)) is not None:
            stored, outcome = seen
            if stored != fingerprint:
                raise _refuse(
                    "That message id was used for another message", "link-id-reused"
                )
            if outcome is not None:
                return PeerOutcome.model_validate_json(outcome)
            if (run := self._runs.get(key)) is not None:
                return await asyncio.shield(run)
            return PeerOutcome(send=PeerSend.UNKNOWN)
        # Nothing is awaited from the lookup to the reservation, so two arrivals
        # of one message cannot both get past it.
        now = datetime.now(UTC)
        message, is_answer = self._check(link, session_id, request, now)
        self._store.reserve_message(
            *key, fingerprint, now, forget_before=now - MESSAGE_MEMORY
        )
        if request.sender_session_id is not None:
            self.chains.note(
                session_id, link.server_id, request.sender_session_id, "in", now
            )
        run = asyncio.create_task(
            self._hand_over(link, session_id, request, message, is_answer)
        )
        self._runs[key] = run
        run.add_done_callback(lambda _: self._runs.pop(key, None))
        # The sender going away does not take back what it sent.
        return await asyncio.shield(run)

    def _check(
        self,
        link: Link,
        session_id: str,
        request: PeerMessageRequest,
        now: datetime,
    ) -> tuple[str, bool]:
        """Refuse what the link does not take, before anything is reserved. Returns
        the message's text and whether it answers one sent from here."""
        text = _clean(request.text)
        if not text.strip():
            raise _refuse(
                "The message is empty", "link-refused", status.HTTP_400_BAD_REQUEST
            )
        if len(text) > MAX_MESSAGE_CHARS:
            raise _refuse(
                f"A link message holds at most {MAX_MESSAGE_CHARS:,} characters",
                "link-too-long",
            )
        session = linked_session(self._runtime.storage, session_id)
        self._runtime.held.refuse_ended(session, link.server_id)
        self._runtime.availability.require(session)
        hour_ago = now - timedelta(hours=1)
        if (
            len(self._store.messages_since(link.server_id, hour_ago))
            >= MAX_MESSAGES_PER_HOUR
        ):
            raise _refuse(
                f"This link takes {MAX_MESSAGES_PER_HOUR} messages an hour",
                "link-rate-limited",
                status.HTTP_429_TOO_MANY_REQUESTS,
            )
        if request.sender_session_id is None:
            return text, False
        length, is_answer = self.chains.received(
            session_id, link.server_id, request.sender_session_id, now
        )
        if length > MAX_CHAIN:
            quiet = int(CHAIN_QUIET.total_seconds() // 60)
            here = self._runtime.storage.server_identity().name
            raise _refuse(
                f"These two sessions have answered each other {MAX_CHAIN} times. "
                f"It starts over after {quiet} quiet minutes, or once the human "
                f"writes to that session, on {here}",
                "link-chain",
                status.HTTP_429_TOO_MANY_REQUESTS,
            )
        return text, is_answer

    async def _hand_over(
        self,
        link: Link,
        session_id: str,
        request: PeerMessageRequest,
        text: str,
        is_answer: bool,
    ) -> PeerOutcome:
        key = (link.server_id, request.message_id)
        sender = request.sender_session_id
        can_reply = link.outgoing is not None and sender is not None
        reply = request.reply if request.reply is not None else not is_answer
        peer_input = PeerInputRequest(
            text=compose(text, sender, link.name, reply and can_reply),
            peer_sender=PeerSender(
                server_id=link.server_id,
                server_name=link.name,
                session_id=sender,
                session_title=_title(request.sender_title),
            ),
            message_id=request.message_id,
            can_reply=can_reply,
        )
        try:
            result = await self._runtime.held.deliver(
                session_id, peer_input, HeldMessageOrigin.AGENT
            )
        except RefusalError:
            # Nothing reached the agent, so a repeat is looked at afresh.
            self._store.release_message(*key)
            raise
        except InputNotSubmittedError as exc:
            if exc.leftover in (Leftover.REMOVED, Leftover.UNTYPED):
                return self._settle(
                    key,
                    PeerOutcome(
                        send=PeerSend.FAILED,
                        detail=str(exc.detail),
                        can_reply=can_reply,
                    ),
                )
            return PeerOutcome(send=PeerSend.UNKNOWN, can_reply=can_reply)
        except Exception as exc:
            # Its text may be in the exception, so only the kind is logged.
            log.warning(
                "a message from %s may not have arrived: %s",
                link.server_id,
                type(exc).__name__,
            )
            return PeerOutcome(send=PeerSend.UNKNOWN, can_reply=can_reply)
        if isinstance(result, HeldMessageRecord):
            if (seen := self._store.message(*key)) is None or seen[1] is None:
                # The session was deleted as the message was stored.
                self._store.release_message(*key)
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND, detail="session not found"
                )
            return PeerOutcome.model_validate_json(seen[1])
        return self._settle(
            key, PeerOutcome(send=PeerSend.DELIVERED, can_reply=can_reply)
        )

    def _settle(self, key: tuple[str, str], outcome: PeerOutcome) -> PeerOutcome:
        self._store.settle_message(*key, outcome.model_dump_json())
        return outcome


def compose(text: str, sender_id: str | None, server_name: str, reply: bool) -> str:
    """The message as the session gets it: a header that says who sent it, and the
    text with any header of its own quoted. Starting with ``[``, it is never read
    as a command."""
    address = f"{sender_id or ''}@{server_name}"
    header = f"[wp-msg from={address}" + (f" reply-to={address}]" if reply else "]")
    body = "\n".join(
        f"> {line}" if _reads_as_header(line) else line for line in text.splitlines()
    )
    return f"{header}\n{body}"


def _reads_as_header(line: str) -> bool:
    # Compared by what shows: nothing unseen, before it or inside it, hides it.
    shown = (
        char
        for char in unicodedata.normalize("NFKD", line)
        if unicodedata.category(char)[0] not in "CMZ" and char not in _BLANKS
    )
    return "".join(islice(shown, len(_HEADER_START))).casefold() == _HEADER_START


def _clean(text: str) -> str:
    return as_typed(text.replace("\r\n", "\n").replace("\r", "\n"))


def _title(title: str | None) -> str | None:
    if title is None:
        return None
    shown = "".join(c for c in title if c.isprintable())[:MAX_TITLE_CHARS].strip()
    return shown or None


def _fingerprint(session_id: str, request: PeerMessageRequest) -> str:
    sent = [session_id, request.text, request.sender_session_id, request.reply]
    return hashlib.sha256(json.dumps(sent).encode()).hexdigest()


def _refuse(
    detail: str, code: RefusalCode, status_code: int = status.HTTP_409_CONFLICT
) -> RefusalError:
    return RefusalError(status_code, detail, code)
