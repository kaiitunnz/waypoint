from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum, auto

from fastapi import HTTPException, status

from waypoint.attachments import ResolvedAttachment
from waypoint.refusals import RefusalError
from waypoint.schemas import SessionRecord


class InputBlockedError(RefusalError):
    """The session is waiting on a dialog, so input would land in it."""

    def __init__(self) -> None:
        super().__init__(
            status.HTTP_409_CONFLICT,
            "the session is waiting on a dialog; respond to it first",
            "waiting-on-dialog",
        )


# Detail token of the 409 for a change that was asked not to restart the session
# and needs to; a client asks the human before sending it again.
RESTART_REQUIRED_DETAIL = "restart-required"


class RestartRequiredError(HTTPException):
    """A change that was asked not to restart the session needs to."""

    def __init__(self, *, attempted: bool) -> None:
        super().__init__(
            status_code=status.HTTP_409_CONFLICT, detail=RESTART_REQUIRED_DETAIL
        )
        # Whether an in-place change was tried and failed.
        self.attempted = attempted


class Leftover(Enum):
    """What a send that raised ``InputNotSubmittedError`` left of its message."""

    # It typed the message, which may still be in the input.
    LEFT = auto()
    # It deleted what it typed.
    REMOVED = auto()
    # It typed nothing, as the input already held the message.
    ALREADY_THERE = auto()
    # It typed nothing, as the input held another send's text.
    UNTYPED = auto()


class InputNotSubmittedError(HTTPException):
    """A typed message was not, or may not have been, submitted, or the input
    already held text, so this one was not typed."""

    def __init__(self, detail: str, leftover: Leftover) -> None:
        super().__init__(status_code=status.HTTP_409_CONFLICT, detail=detail)
        self.leftover = leftover


class InputOccupiedError(InputNotSubmittedError):
    """The input holds another send's text, so this one was not typed."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail, Leftover.UNTYPED)


@dataclass(frozen=True, slots=True)
class CompactionTransport:
    """How a transport takes a ``/compact`` for a context watch."""

    # The transport queues ``/compact`` until the running turn ends, so it can
    # be sent at once.
    queues_during_turn: bool = False
    # How long after its last event an idle target must have been quiet before
    # ``/compact``: a transport can read idle for a moment between the steps of a
    # turn.
    quiet_seconds: float = 30.0
    # How long after a compaction ends before the grounding that follows it.
    settle_seconds: float = 5.0


class TransportAdapter(ABC):
    """Routes runtime operations to the underlying session backend.

    Each session transport (codex app-server, claude CLI, tmux) historically
    required its own branch inside ``SessionRuntime``. ``TransportAdapter``
    formalises that interface so the runtime dispatches polymorphically.
    """

    is_structured: bool = False
    supports_resume: bool = False
    # ``None``: no reliable idle status, so a context watch cannot compact it.
    compaction: CompactionTransport | None = CompactionTransport()

    @abstractmethod
    async def send_input(
        self,
        session: SessionRecord,
        text: str,
        attachments: list[ResolvedAttachment] | None = None,
    ) -> None: ...

    @abstractmethod
    async def interrupt(self, session: SessionRecord) -> None: ...

    @abstractmethod
    async def terminate(self, session: SessionRecord) -> None: ...

    @abstractmethod
    async def respond_to_approval(
        self,
        session: SessionRecord,
        decision: str,
        text: str | None,
        approval_id: str | None = None,
    ) -> bool: ...

    @abstractmethod
    def has_pending_approval(self, session: SessionRecord) -> bool: ...

    def pending_approval_ids(self, session: SessionRecord) -> tuple[str, ...]:
        """Ids of the tool approvals the provider is waiting on. A structured
        transport overrides this; the pending-asks feed lists only these."""
        return ()

    async def settle_transcript(self, session: SessionRecord) -> None:
        """Store what the agent has recorded so far, ahead of an event Waypoint
        adds itself. A transport that tails a transcript overrides this. The
        caller cancels it if it takes too long."""
        return None

    async def input_blocked(self, session: SessionRecord) -> bool:
        """Whether a dialog on the session would capture sent input."""
        return False

    async def holds_unsubmitted_input(self, session: SessionRecord) -> bool:
        """Whether an earlier send's text is still in the session's input, where
        a send would be refused."""
        return False

    async def ready_for_input(self, session: SessionRecord) -> bool:
        """Whether a held message can go out now. A transport that can tell its
        pane is still booting reports False."""
        return True

    async def input_reaches_agent(self, session: SessionRecord) -> bool:
        """Whether text sent now would reach the agent. A linked server's message
        is sent only then: a pane takes keys for whatever is in front, which may
        be a shell once the agent has gone."""
        return True

    async def resume(self, session: SessionRecord) -> bool:
        """Press Enter in the session's pane. Return whether it submitted
        input, which starts a turn; False when that can't be told."""
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"resume is not supported for {session.transport} sessions",
        )

    async def flush_before_restart(self, session: SessionRecord) -> None:
        """Wait for an in-flight turn to settle before the caller terminates
        this session for a restart-applied launch-settings edit.

        Called right after ``interrupt()`` in the account-profile switch
        path. Structured transports already confirm the interrupted turn via
        a structured turn-end event before returning from ``interrupt()``, so
        the default here is a no-op; a transport with no such signal (the
        generic ``tmux`` pane) overrides this to wait on a heuristic proxy
        instead.
        """
        return None
