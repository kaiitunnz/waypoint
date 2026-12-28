"""Switch back by itself after Claude's safeguards switched a session's model,
when ``auto_switch_back`` is on.

It makes the model change Switch back makes, with a restart disallowed, so the
process and its background tasks keep running.
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Self

from fastapi import HTTPException
from pydantic import BaseModel, ValidationError

from waypoint.backends.claude_code.model_fallback import model_label
from waypoint.backends.events import mark_important
from waypoint.schemas import SessionRecord, SessionStatus
from waypoint.transports import RestartRequiredError

if TYPE_CHECKING:
    from waypoint.backends.claude_tty.plugin import ClaudeTtyPlugin
    from waypoint.runtime import SessionRuntime

log = logging.getLogger("waypoint.backends.claude_tty")

_STATE_KEY = "auto_switch_back"
# The wait after each switch since the last compaction; past the last one only a
# compaction, which drops the prompt cache anyway, brings another try.
_BACKOFF = (timedelta(minutes=30), timedelta(hours=1), timedelta(hours=2))


class _State(BaseModel):
    # The chosen model the count is about.
    model: str | None
    # Switches and failed tries since the last compaction.
    attempts: int = 0
    # When the next try is due. None means at once, or, past the last wait, not
    # before a compaction.
    next_try_at: datetime | None = None

    def counted(self, now: datetime) -> Self:
        """One more switch or failed try, with the wait it earns."""
        attempts = self.attempts + 1
        wait = _BACKOFF[attempts - 1] if attempts <= len(_BACKOFF) else None
        return self.model_copy(
            update={
                "attempts": attempts,
                "next_try_at": now + wait if wait else None,
            }
        )

    def due(self, now: datetime) -> bool:
        if self.attempts > len(_BACKOFF):
            return False
        return self.next_try_at is None or now >= self.next_try_at


class AutoSwitchBack:
    """One session's automatic switch back; every call is a no-op unless the
    transport's ``auto_switch_back`` is on."""

    def __init__(
        self, session_id: str, runtime: "SessionRuntime", plugin: "ClaudeTtyPlugin"
    ) -> None:
        self._session_id = session_id
        self._runtime = runtime
        self._plugin = plugin

    def _switched_session(self) -> SessionRecord | None:
        """The session, if the feature is on and Claude runs another model."""
        if not self._plugin.auto_switch_back_enabled(self._runtime):
            return None
        session = self._runtime.storage.get_session(self._session_id)
        if session is None or session.fallback_model is None or session.model is None:
            return None
        return session

    def _state(self, session: SessionRecord) -> _State:
        try:
            state = _State.model_validate(session.transport_state.get(_STATE_KEY))
        except ValidationError:
            return _State(model=session.model)
        return state if state.model == session.model else _State(model=session.model)

    async def _save(self, state: _State) -> None:
        session = self._runtime.storage.get_session(self._session_id)
        if session is None:
            return
        await self._runtime.update_session_fields(
            self._session_id,
            transport_state={
                **session.transport_state,
                _STATE_KEY: state.model_dump(mode="json"),
            },
        )

    async def note_switch(self) -> None:
        """Start the wait after the safeguards switched the model."""
        if (session := self._switched_session()) is not None:
            await self._save(self._state(session).counted(datetime.now(UTC)))

    async def note_compaction(self) -> None:
        """A compaction starts the count again, so a switch back is due at once,
        whether or not the session is switched now."""
        if not self._plugin.auto_switch_back_enabled(self._runtime):
            return
        session = self._runtime.storage.get_session(self._session_id)
        if session is not None and _STATE_KEY in session.transport_state:
            await self._save(_State(model=session.model))

    def _due(self) -> SessionRecord | None:
        """The session to switch back now: switched, not in a turn, its wait
        over."""
        session = self._switched_session()
        if session is None or session.status not in (
            SessionStatus.IDLE,
            SessionStatus.INTERRUPTED,
        ):
            return None
        return session if self._state(session).due(datetime.now(UTC)) else None

    def poll(self) -> None:
        """Start a switch back when one is due. The tailer's loop calls this."""
        if self._due() is not None:
            self._plugin.start_switch_back(self._session_id, self.attempt)

    async def attempt(self) -> None:
        """Switch back if it is still due. Never raises: it runs as a task of its
        own."""
        try:
            await self._try_switch_back()
        except HTTPException as exc:
            # The session cannot take a change now, such as during a restore.
            log.debug("automatic switch back skipped: %s", exc.detail)
        except Exception:
            log.warning(
                "automatic switch back failed",
                extra={"session_id": self._session_id},
                exc_info=True,
            )

    async def _try_switch_back(self) -> None:
        if (session := self._due()) is None or session.model is None:
            return
        try:
            await self._runtime.set_model(
                self._session_id, session.model, allow_restart=False
            )
        except RestartRequiredError as exc:
            if not exc.attempted:
                return
        else:
            return
        # Read again: the attempt took a while.
        if (session := self._switched_session()) is None:
            return
        failed = self._state(session).counted(datetime.now(UTC))
        await self._save(failed)
        label = model_label(self._runtime, session.backend, session.model or "")
        await self._runtime.record_system_event(
            self._session_id,
            f"Could not switch this session back to {label}; "
            + (
                "will try again later."
                if failed.next_try_at
                else "will try again after the next compaction."
            ),
            metadata=mark_important({}),
        )
