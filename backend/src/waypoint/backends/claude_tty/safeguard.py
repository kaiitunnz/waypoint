"""Claude's safeguards fallback: keep the chosen model and switch back to it."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from waypoint.backends.claude_code.models import catalogue_model_id
from waypoint.backends.claude_tty import pane_dialog
from waypoint.backends.claude_tty.dialog_watch import pane_target
from waypoint.backends.tmux.adapter import TmuxError
from waypoint.schemas import SessionRecord, SessionStatus

STATE_KEY = "safeguard_fallback"
BACKOFF = (timedelta(minutes=30), timedelta(hours=1), timedelta(hours=2))
MAX_ATTEMPTS = 3
_UP, _DOWN, _ESC = b"\x1b[A", b"\x1b[B", b"\x1b"


def base_model(model: str | None) -> str | None:
    """The model id without context suffix or provider decoration, or None."""
    return (
        catalogue_model_id(model) if isinstance(model, str) and model.strip() else None
    )


def is_fallback_record(record: dict[str, Any]) -> bool:
    return (
        record.get("type") == "system"
        and record.get("subtype") == "model_refusal_fallback"
    )


@dataclass
class FallbackState:
    original: str
    fallback: str
    attempts: int = 0
    next_try_at: str | None = None
    on_fallback: bool = True

    @classmethod
    def from_session(cls, session: SessionRecord) -> FallbackState | None:
        raw = session.transport_state.get(STATE_KEY)
        if not isinstance(raw, dict):
            return None
        original, fallback = raw.get("original"), raw.get("fallback")
        if not (isinstance(original, str) and isinstance(fallback, str)):
            return None
        attempts, next_try_at = raw.get("attempts"), raw.get("next_try_at")
        return cls(
            original=original,
            fallback=fallback,
            attempts=attempts if isinstance(attempts, int) else 0,
            next_try_at=next_try_at if isinstance(next_try_at, str) else None,
            on_fallback=bool(raw.get("on_fallback", True)),
        )

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)

    def due(self, now: datetime) -> bool:
        if self.next_try_at is None:
            return True
        try:
            return now >= datetime.fromisoformat(self.next_try_at)
        except ValueError:
            return True


def on_fallback_record(
    previous: FallbackState | None,
    record: dict[str, Any],
    chosen: str | None,
    *,
    now: datetime,
) -> tuple[FallbackState, str]:
    """The state and note for one fallback record; ``chosen`` is the selection
    that stood before any reply adopted the fallback model."""
    original_raw = record.get("original_model", record.get("originalModel"))
    fallback_raw = record.get("fallback_model", record.get("fallbackModel"))
    original = base_model(original_raw if isinstance(original_raw, str) else None)
    fallback = base_model(fallback_raw if isinstance(fallback_raw, str) else None)
    # Flagged again while on the fallback: the chosen model is still the first one.
    if (
        previous is not None
        and previous.on_fallback
        and original == base_model(previous.fallback)
    ):
        original = None
    if original is None:
        original = base_model(previous.original if previous else chosen) or chosen or ""
    if fallback is None:
        fallback = (
            base_model(previous.fallback if previous else None)
            or base_model(chosen)
            or chosen
            or original
        )
    attempts = 1
    if previous is not None and base_model(previous.fallback) == fallback:
        attempts = previous.attempts + 1
    if attempts <= MAX_ATTEMPTS:
        next_try_at: str | None = (now + BACKOFF[attempts - 1]).isoformat()
        note = (
            f"Claude's safeguards switched this session from {original} to "
            f"{fallback}; it will be switched back when idle."
        )
    else:
        next_try_at = None
        note = (
            f"Claude's safeguards switched this session from {original} to "
            f"{fallback} {attempts} times; not switching back. Use /model in the "
            "Terminal view to pick a model."
        )
    return FallbackState(original, fallback, attempts, next_try_at), note


def picker_position(options: list[pane_dialog.DialogOption], label: str) -> int | None:
    # A row shows its name column, then a description starting with the
    # catalogue label (``Fable  Fable 5.2 · …``) or the label itself when the
    # picker has no name column. The name column wins; any later segment is a
    # fallback.
    folded = label.strip().casefold()

    def columns(option: pane_dialog.DialogOption) -> list[str]:
        return [
            segment.rstrip("✔").strip().casefold()
            for segment in re.split(r"\s{2,}|·", option.label)
        ]

    for position, option in enumerate(options):
        if columns(option)[0] == folded:
            return position
    for position, option in enumerate(options):
        if folded in columns(option):
            return position
    return None


class SafeguardSwitch:
    """Switches an idle session on a fallback model back to its chosen one."""

    def __init__(
        self,
        session_id: str,
        runtime: Any,
        plugin: Any,
        *,
        poll_seconds: float = 0.25,
        passes: int = 24,
    ) -> None:
        self._session_id = session_id
        self._runtime = runtime
        self._plugin = plugin
        self._poll_seconds = poll_seconds
        self._passes = passes

    def _label(self, model: str, session: SessionRecord) -> str | None:
        config = self._plugin._config(self._runtime)
        agent = self._runtime.registry.plugin_for(session)
        agent_config = self._runtime.settings.plugin_config(agent.id)
        options: list[Any] = [*config.models, *config.extra_models]
        for extra in (
            getattr(agent_config, "models", None),
            getattr(agent_config, "extra_models", None),
        ):
            if isinstance(extra, list):
                options.extend(extra)
        wanted = base_model(model) or model
        for option in options:
            if option.id == model or base_model(option.id) == wanted:
                return option.label
        return None

    async def _save(self, state: FallbackState) -> None:
        session = self._runtime.storage.get_session(self._session_id)
        if session is None:
            return
        await self._runtime.update_session_fields(
            self._session_id,
            transport_state={**session.transport_state, STATE_KEY: state.to_dict()},
        )

    async def _clear(self) -> None:
        session = self._runtime.storage.get_session(self._session_id)
        if session is None:
            return
        await self._runtime.update_session_fields(
            self._session_id,
            transport_state={
                k: v for k, v in session.transport_state.items() if k != STATE_KEY
            },
        )

    async def tick(self) -> None:
        """Switch back when the session is idle, clear, and the delay has passed."""
        if not self._plugin._config(self._runtime).safeguard_fallback:
            return
        session = self._runtime.storage.get_session(self._session_id)
        if session is None:
            return
        state = FallbackState.from_session(session)
        if state is None or not state.on_fallback or state.attempts > MAX_ATTEMPTS:
            return
        if session.model and base_model(session.model) != base_model(state.original):
            await self._clear()  # someone picked another model since
            return
        if session.status is not SessionStatus.IDLE:
            return
        if self._plugin._pending_approvals.get(self._session_id) is not None:
            return
        if self._plugin.unsubmitted.get(self._session_id):
            return
        if not state.due(datetime.now(UTC)):
            return
        label = self._label(state.original, session)
        if label is None:
            return
        target = pane_target(session)
        try:
            snapshot = await self._runtime.tmux.capture_snapshot(target)
        except TmuxError:
            return
        if not _idle_and_clear(snapshot):
            return
        # Share the send lock so a user message cannot interleave with our keys.
        async with self._runtime.transport_for(session)._input_lock(session):
            try:
                snapshot = await self._runtime.tmux.capture_snapshot(target)
            except TmuxError:
                return
            fresh = self._runtime.storage.get_session(self._session_id)
            if (
                fresh is None
                or fresh.status is not SessionStatus.IDLE
                or self._plugin._pending_approvals.get(self._session_id) is not None
                or self._plugin.unsubmitted.get(self._session_id)
                or not _idle_and_clear(snapshot)
            ):
                return
            try:
                ok = await self._drive(target, label)
                if not ok:
                    await self._recover(target)
            except TmuxError:
                ok = False
        if ok:
            await self._save(replace(state, next_try_at=None, on_fallback=False))
            return
        await self._failed(state)

    async def _failed(self, state: FallbackState) -> None:
        attempts = state.attempts + 1
        if attempts > MAX_ATTEMPTS:
            await self._save(replace(state, attempts=attempts, next_try_at=None))
            await self._runtime._record_system_event(
                self._session_id,
                f"Could not switch this session back to {state.original}; not "
                "trying again. Use /model in the Terminal view to pick a model.",
            )
            return
        await self._save(
            replace(
                state,
                attempts=attempts,
                next_try_at=(datetime.now(UTC) + BACKOFF[attempts - 1]).isoformat(),
            )
        )
        await self._runtime._record_system_event(
            self._session_id,
            f"Could not switch this session back to {state.original}; "
            "will try again later. Use /model in the Terminal view to switch now.",
        )

    async def _recover(self, target: str) -> None:
        """Close the picker or confirmation this class opened, and nothing else:
        Esc on any other dialog would reject it or interrupt a turn."""
        for _ in range(4):
            snapshot = await self._runtime.tmux.capture_snapshot(target)
            if (
                pane_dialog.classify(snapshot)
                is not pane_dialog.PaneScreen.MODEL_SELECTOR
                and pane_dialog.parse_switch_confirm(snapshot) is None
            ):
                return
            await self._runtime.tmux.send_bytes(target, _ESC)
            await asyncio.sleep(self._poll_seconds)

    async def _drive(self, target: str, label: str) -> bool:
        tmux = self._runtime.tmux
        # Literal command and Enter arrive separately: in one burst the Enter can
        # land after the picker opens and accept its highlighted row, saving the
        # user's default model.
        await tmux.send_bytes(target, b"/model")
        await asyncio.sleep(max(self._poll_seconds, 0.4))
        await tmux.send_bytes(target, b"\r")
        picker_seen = chosen = False
        for _ in range(self._passes):
            await asyncio.sleep(self._poll_seconds)
            snapshot = await tmux.capture_snapshot(target)
            screen = pane_dialog.classify(snapshot)
            if screen is pane_dialog.PaneScreen.MODEL_FLAG:
                return False
            if screen is pane_dialog.PaneScreen.MODEL_SELECTOR:
                picker_seen = True
                if chosen:
                    continue
                options = pane_dialog.parse_model_selector(snapshot) or []
                where = picker_position(options, label)
                selected = next(
                    (i for i, option in enumerate(options) if option.selected), None
                )
                if where is None or selected is None:
                    return False
                delta = where - selected
                if delta:
                    await tmux.send_bytes(
                        target, _DOWN * delta if delta > 0 else _UP * -delta
                    )
                else:
                    await tmux.send_bytes(target, b"s")
                    chosen = True
                continue
            if pane_dialog.parse_switch_confirm(snapshot) is not None:
                await tmux.send_bytes(target, b"\r")
                chosen = True
                continue
            if (
                pane_dialog.composer_drawn(snapshot)
                and screen is pane_dialog.PaneScreen.OTHER
            ):
                if chosen:
                    return True
                if picker_seen:
                    return False  # closed without choosing
                # Otherwise the picker has not drawn yet.
        return False


def _idle_and_clear(snapshot: str) -> bool:
    typed = pane_dialog.composer_input(snapshot)
    return (
        typed is not None
        and typed.clear
        and not pane_dialog.shows_blocking_dialog(snapshot)
    )
