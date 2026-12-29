"""Transcript file tailer for the claude_tty (Emulated) transport.

Polls the session JSONL transcript by byte offset, normalizes each new record
into canonical events, and emits them through the runtime.  Periodically checks
whether the tmux pane is still alive and marks the session EXITED when it dies,
and has its ``DialogWatcher`` read the pane's dialogs.
"""

import asyncio
import json
import logging
import time
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from waypoint.backends.claude_code.adapter import (
    _context_usage_snapshot_from_message,
    claude_token_usage_record,
)
from waypoint.backends.claude_code.model_fallback import (
    model_id_for_label,
    read_model_switch,
    record_model_switch,
    running_model,
)
from waypoint.backends.claude_code.models import (
    ClaudeContextWindowResolver,
    catalogue_model_id,
    claude_context_window_for_model,
    is_claude_plan_switching_model,
    observe_claude_model,
)
from waypoint.backends.claude_code.session_folder import follow_relocation
from waypoint.backends.claude_code.thread_copies import CopyWatch, LiveCopySource
from waypoint.backends.claude_code.turn_boundaries import ExpectedInterrupt
from waypoint.backends.claude_tty import model_picker
from waypoint.backends.claude_tty.auto_switch_back import AutoSwitchBack
from waypoint.backends.claude_tty.byte_source import READ_LIMIT, TailedTranscript
from waypoint.backends.claude_tty.dialog_watch import DialogWatcher, pane_target
from waypoint.backends.claude_tty.normalize import (
    SYNTHETIC_MODEL_ID,
    TranscriptNormalizer,
    is_model_command_record,
    is_model_kept_record,
    picked_model,
    typed_prompt,
)
from waypoint.backends.claude_tty.pending_calls import CallSource
from waypoint.backends.tmux.adapter import TmuxError
from waypoint.backends.transcripts import TranscriptUnavailableError
from waypoint.schemas import EventKind, SessionStatus

if TYPE_CHECKING:
    from waypoint.backends.claude_tty.plugin import ClaudeTtyPlugin
    from waypoint.runtime import SessionRuntime

log = logging.getLogger("waypoint.backends.claude_tty")

_POLL_INTERVAL = 0.5  # seconds between transcript polls
_PANE_CHECK_INTERVAL = 10.0  # seconds between tmux pane liveness checks
_DIALOG_POLL_INTERVAL = 1.0  # seconds between live-pane dialog captures
# Protective cap on the unparsed trailing buffer: a JSONL record that never
# completes past this size is dropped rather than grown without bound.
_MAX_PARTIAL_BYTES = 8 * 1024 * 1024
# How much of an existing transcript a tailer started late reads back, as much as
# one remote read covers. The CLI re-appends ``relocated`` about every 32 KB it
# writes, so the tail holds the latest one.
_EARLIER_TAIL_BYTES = READ_LIMIT
# Seconds between checks of the process registry, each one stat.
_REGISTRY_CHECK_INTERVAL = 2.0
# Seconds before a copy's boundary is asked for again after the host could not be.
_BOUNDARY_RETRY_SECONDS = 5.0


def _relocated_folder(record: dict[str, Any]) -> str | None:
    """The folder Claude says it moved the transcript to. The other records'
    ``cwd`` also follows a shell ``cd``, which moves nothing."""
    folder = record.get("relocatedCwd")
    if record.get("type") != "relocated" or not isinstance(folder, str):
        return None
    return folder or None


class TranscriptTailer:
    """Background task that tails a Claude TUI transcript and emits events.

    ``start_at_end=True`` skips existing content (used on boot-time restore so
    already-emitted records are not replayed).  The default (``False``) reads
    from byte 0, which is correct for fresh sessions where the transcript file
    will be created on first user input.

    ``copy_boundary`` marks a transcript that is a copy of an earlier thread: it
    says where the copy's own records start, since the copied ones before it are
    already in the session. ``replay_hops`` are the copies it was reached through,
    each with its boundary, whose own records are emitted first.
    ``quiet_history`` sets no session status and no model from the records already
    on disk when it first reads them, for a transcript read before a fresh process
    resumes it.
    """

    def __init__(
        self,
        session_id: str,
        source: TailedTranscript,
        runtime: "SessionRuntime",
        plugin: "ClaudeTtyPlugin",
        *,
        start_at_end: bool = False,
        calls: CallSource | None = None,
        context_window_resolver: ClaudeContextWindowResolver = (
            claude_context_window_for_model
        ),
        copy_boundary: Callable[[], int | None] | None = None,
        replay_hops: Sequence[tuple[TailedTranscript, Callable[[], int | None]]] = (),
        quiet_history: bool = False,
    ) -> None:
        self._session_id = session_id
        self._source = source
        self._runtime = runtime
        self._plugin = plugin
        self._context_window_resolver = context_window_resolver
        self.dialogs = DialogWatcher(session_id, runtime, plugin, source, calls)
        self._switch_back = AutoSwitchBack(session_id, runtime, plugin)
        self._normalizer = TranscriptNormalizer(
            capture_enabled=runtime.settings.task_output_capture_enabled
        )
        self._pane_check_elapsed = 0.0
        self._dialog_check_elapsed = 0.0
        # Cursor state, source-independent. ``start_at_end`` is applied lazily on
        # the first successful observation (see ``_drain``), never here — the
        # constructor runs on the event loop and must not do IO.
        self._start_at_end = start_at_end
        self._primed = False
        self._fetch_offset = 0
        self._partial = b""
        self._identity: tuple[int, int] | None = None
        self._context_usage_signature: (
            tuple[int, int | None, tuple[tuple[str, int], ...]] | None
        ) = None
        # Previous reply's model for this pane, reset per construction so the
        # first reply after a boundary reads as first. Dedup for repeated records
        # of one message.
        self._last_observed_base: str | None = None
        self._model_seen_ids: set[str] = set()
        self._stop_requested = False
        # Callers of ``settle``, released after the loop's next read to the end.
        self._settling: list[asyncio.Future[None]] = []
        self._finished = False
        self._copy_boundary = copy_boundary
        # The file size when the copy's boundary was last looked for and not found.
        self._boundary_missing_at: int | None = None
        # Monotonic time before which the boundary is not asked for again.
        self._boundary_retry_at = 0.0
        self._replay_hops = replay_hops
        self._quiet_history = quiet_history
        # Only a source on the process's host can say where the process has moved.
        self._live = source if isinstance(source, LiveCopySource) else None
        # The file size at the first read: records up to it are history.
        self._history_end = 0
        # The file size at the last observed read.
        self._last_size: int | None = None
        # Seconds since the registry was last checked.
        self._registry_elapsed = 0.0
        # What the registry checks have settled about their candidates.
        self._copy_watch = CopyWatch()

    def stop(self) -> None:
        """Finish after reading what the transcript holds, leaving dialog state for
        the next tailer to adopt."""
        self._stop_requested = True

    async def settle(self) -> None:
        """Wait until the loop has read what the transcript holds now. The loop
        does the reading, so the transcript keeps one reader."""
        if self._finished:
            return
        read = asyncio.get_running_loop().create_future()
        self._settling.append(read)
        await read

    def end_settling(self) -> None:
        """No read follows: whoever waits for one goes ahead."""
        self._finished = True
        self._release_settling(len(self._settling))

    def _release_settling(self, count: int) -> None:
        released, self._settling = self._settling[:count], self._settling[count:]
        for read in released:
            if not read.done():
                read.set_result(None)

    @property
    def catching_up(self) -> bool:
        """Whether a copy's tailer has not yet read what the copy holds."""
        return self._copy_boundary is not None and not (
            self._last_size is not None and self._fetch_offset >= self._last_size
        )

    @property
    def expected_interrupt(self) -> ExpectedInterrupt:
        return self._normalizer.expected_interrupt

    async def _drain(self, *, force: bool = False) -> bool:
        """Read and emit what the transcript gained. True when the read was full,
        so more may wait."""
        # The priming tick fetches size + identity only (no body).
        metadata_only = (
            self._start_at_end or self._copy_boundary is not None
        ) and not self._primed
        read = await asyncio.to_thread(
            self._source.read_from,
            self._fetch_offset,
            metadata_only=metadata_only,
            force=force,
        )
        if not read.observed:
            return False
        self._last_size = read.size

        # First observation: record identity and, for start-at-end, jump to the
        # current end without emitting (records already on disk are in the DB).
        # This is correct regardless of whether the source resolved at
        # construction time, so a transient boot-time miss never replays history.
        if not self._primed:
            if self._copy_boundary is not None:
                # A search that found none reads the copied prefix, so it waits for
                # the file to grow before looking again; one that could not ask the
                # host waits for the clock.
                if (
                    read.size == self._boundary_missing_at
                    or time.monotonic() < self._boundary_retry_at
                ):
                    return False
                try:
                    boundary = await asyncio.to_thread(self._copy_boundary)
                except TranscriptUnavailableError:
                    self._boundary_retry_at = time.monotonic() + _BOUNDARY_RETRY_SECONDS
                    return False
                # One written after the size was read is looked at again.
                if boundary is None or boundary > (read.size or 0):
                    self._boundary_missing_at = read.size
                    return False
                self._fetch_offset = boundary
            self._primed = True
            self._identity = read.identity
            if self._quiet_history:
                self._history_end = read.size or 0
            if self._start_at_end:
                self._fetch_offset = read.size or 0
                self._partial = b""
                await self._read_earlier_tail(self._fetch_offset)
                return False

        # Truncation (size shrank below the cursor) or replacement (file identity
        # changed): the store cannot dedup a replay, so skip the ambiguous bytes,
        # jump to the new end, and record one content-free note. Never re-read.
        identity_changed = (
            self._identity is not None
            and read.identity is not None
            and read.identity != self._identity
        )
        truncated = read.size is not None and read.size < self._fetch_offset
        if identity_changed or truncated:
            self._partial = b""
            self._fetch_offset = read.size or 0
            self._identity = read.identity
            log.warning(
                "transcript discontinuity; skipping to end",
                extra={
                    "session_id": self._session_id,
                    "reason": "identity_changed" if identity_changed else "truncated",
                },
            )
            await self._runtime._record_system_event(
                self._session_id,
                "Transcript was replaced or truncated; resuming from its end.",
            )
            return False

        self._identity = read.identity or self._identity
        if not read.data:
            return False

        buf = self._partial + read.data
        buf_start = self._fetch_offset - len(self._partial)
        self._fetch_offset += len(read.data)
        parts = buf.split(b"\n")
        # A trailing element without a newline is an incomplete record; keep it
        # for the next read. ``split`` always yields a final element (b"" when
        # ``buf`` ends in a newline), so this uniformly handles both cases.
        self._partial = parts[-1]
        lines = parts[:-1]
        if len(self._partial) > _MAX_PARTIAL_BYTES:
            log.warning(
                "transcript partial record exceeded cap; dropping",
                extra={"session_id": self._session_id},
            )
            self._partial = b""

        relocated: str | None = None
        end = buf_start
        for raw_line in lines:
            end += len(raw_line) + 1
            # A record already on disk when this tailer first read the file.
            quiet = self._quiet_history and end <= self._history_end
            line = raw_line.strip()
            if not line:
                continue
            try:
                record: dict[str, Any] = json.loads(line)
            except json.JSONDecodeError:
                log.warning(
                    "transcript JSON decode error",
                    extra={"session_id": self._session_id, "line": raw_line[:200]},
                )
                continue
            if self._copy_boundary is not None and "forkedFrom" in record:
                continue
            relocated = _relocated_folder(record) or relocated
            if record.get("type") == "assistant" and not quiet:
                # Before the normalizer, so the divider precedes the new-model turn.
                await self._maybe_observe_model(record)
            if not quiet:
                await self._maybe_observe_model_choice(record)
                if await self._leaves_out_pick_record(record):
                    continue
            for ev in self._normalizer.process_record(record):
                if ev.kind is EventKind.STATUS_UPDATE and ev.status is not None:
                    if not quiet:
                        await self._runtime.update_session_fields(
                            self._session_id, status=ev.status
                        )
                    continue
                await self._runtime._emit_adapter_event(
                    self._session_id,
                    ev.kind,
                    ev.text,
                    ev.metadata,
                    None if quiet else ev.status,
                )
            if record.get("type") == "assistant":
                await self._maybe_publish_context_usage(record)
            self._note_turn(record)
            if (prompt := typed_prompt(record)) is not None:
                self._runtime.held.drop_submitted(
                    self._session_id, prompt.submitted_at, prompt.matches
                )
        # After the records: the offset is past them, so a restart during the
        # follow would drop any not yet emitted.
        if relocated is not None:
            await follow_relocation(self._runtime, self._session_id, relocated)
        return len(read.data) >= READ_LIMIT

    async def _drain_rest(self) -> None:
        """Read what the transcript holds now, as many reads as that takes. Each is
        forced, since a remote source's poll cadence would skip a tail written in
        the last second."""
        while await self._drain(force=True):
            pass

    async def _catch_up(self) -> None:
        """Read a copy to its end at once, which a remote source's poll cadence
        would spread over many seconds."""
        while self.catching_up:
            before = self._fetch_offset
            await self._drain(force=True)
            if self._fetch_offset == before:
                return

    async def _replay_earlier_hops(self) -> None:
        for source, boundary in self._replay_hops:
            hop = TranscriptTailer(
                self._session_id,
                source,
                self._runtime,
                self._plugin,
                context_window_resolver=self._context_window_resolver,
                copy_boundary=boundary,
                quiet_history=True,
            )
            try:
                await hop._catch_up()
            except Exception:
                log.warning(
                    "replaying an earlier copy failed",
                    extra={"session_id": self._session_id},
                    exc_info=True,
                )
                continue
            if hop.catching_up:
                log.warning(
                    "an earlier copy was not read to its end",
                    extra={"session_id": self._session_id},
                )

    async def _read_earlier_tail(self, end: int) -> None:
        """Take from the transcript's tail what a tailer started late needs, as
        after a restart or reattach: the running turn's messages, which a waiting
        dialog is about, and a move to follow."""
        read = await asyncio.to_thread(
            self._source.read_from, max(0, end - _EARLIER_TAIL_BYTES), force=True
        )
        lines = read.data.split(b"\n")
        for line in lines:
            try:
                self._note_turn(json.loads(line))
            except ValueError:
                continue
        for line in reversed(lines):
            if b'"relocated"' not in line:
                continue
            try:
                record: dict[str, Any] = json.loads(line)
            except ValueError:  # a window cut inside a character or record
                continue
            if folder := _relocated_folder(record):
                await follow_relocation(self._runtime, self._session_id, folder)
                return

    async def _maybe_observe_model(self, record: dict[str, Any]) -> None:
        """Record a real assistant reply's model, adopt it into the selection
        when diverged (no restart), and emit a ``model.change`` note. Synthetic,
        repeated same-id, and plan-switching selections are skipped, and a reply
        from the model Claude switched to by itself leaves the selection.
        """
        message: dict[str, Any] = record.get("message") or {}
        concrete = str(message.get("model") or "")
        if not concrete or concrete == SYNTHETIC_MODEL_ID:
            return
        message_id = str(message.get("id") or record.get("uuid") or "")
        if message_id:
            if message_id in self._model_seen_ids:
                return
            self._model_seen_ids.add(message_id)

        session = self._runtime.storage.get_session(self._session_id)
        if session is None:
            return
        selection = session.model
        if is_claude_plan_switching_model(selection):
            return

        if session.fallback_model is not None:
            if catalogue_model_id(concrete) == session.fallback_model:
                self._last_observed_base = session.fallback_model
                return
            # Claude is back on the chosen model, or the human picked another.
            await self._runtime.update_session_fields(
                self._session_id, fallback_model=None
            )

        previous_base = self._last_observed_base
        observation = observe_claude_model(concrete, selection, previous_base)
        if observation is None:
            return
        self._last_observed_base = observation.resolved_base

        updates: dict[str, Any] = {"resolved_model": observation.resolved_base}
        if observation.adopt_selection is not None:
            updates["model"] = observation.adopt_selection
        if session.resolved_model != observation.resolved_base or "model" in updates:
            await self._runtime.update_session_fields(self._session_id, **updates)

        if observation.reason is None:
            return
        current = observation.resolved_base
        if observation.reason == "initial_mismatch":
            text = f"Running {current} (selected {selection})"
        else:
            text = f"Model changed to {current}"
        await self._runtime._emit_adapter_event(
            self._session_id,
            EventKind.SYSTEM_NOTE,
            text,
            {
                "method": "model.change",
                "reason": observation.reason,
                "previous_model": previous_base,
                "current_model": current,
                "selection": selection,
            },
            None,
        )

    async def _maybe_observe_model_choice(self, record: dict[str, Any]) -> None:
        """Record a model switch Claude made by itself or a model picked in the
        pane, and tell the switch-back timer about a switch or a compaction."""
        if (switch := read_model_switch(record)) is not None:
            await record_model_switch(self._runtime, self._session_id, switch)
            await self._forget_pick()
            await self._switch_back.note_switch()
            # The reply that follows announces nothing more.
            self._last_observed_base = switch.running
            return
        if record.get("subtype") == "compact_boundary":
            await self._switch_back.note_compaction()
            return
        if (label := picked_model(record)) is None:
            return
        session = self._runtime.storage.get_session(self._session_id)
        if session is None:
            return
        # A pick ends the switch, the model Claude switched to included.
        updates: dict[str, Any] = {"fallback_model": None}
        marker = model_picker.read_marker(session.transport_state)
        if session.model is not None and marker is not None and marker.reports(label):
            # Waypoint's own switch back keeps the chosen id, which the name
            # Claude reports does not spell.
            self._last_observed_base = catalogue_model_id(session.model)
            updates["resolved_model"] = self._last_observed_base
        elif model := model_id_for_label(self._runtime, session.backend, label):
            updates["model"] = model
            updates["resolved_model"] = catalogue_model_id(model)
        await self._runtime.update_session_fields(self._session_id, **updates)
        await self._forget_pick()

    async def _leaves_out_pick_record(self, record: dict[str, Any]) -> bool:
        """Handle what Claude records when a pick of Waypoint's ends without one;
        True leaves the record out of the transcript view. The ``/model`` line
        and "Kept model as" come from Waypoint closing its selector; anything
        else, such as a hook's refusal, shows."""
        if record.get("subtype") != "local_command":
            return False
        session = self._runtime.storage.get_session(self._session_id)
        if session is None or model_picker.STATE_KEY not in session.transport_state:
            return False
        if is_model_command_record(record):
            return True
        await self._forget_pick()
        return is_model_kept_record(record)

    async def _forget_pick(self) -> None:
        """Drop the pick marker once the pick is reported or can no longer be."""
        await model_picker.store_marker(self._runtime, self._session_id, None)

    def _note_turn(self, record: dict[str, Any]) -> None:
        """Keep the running turn's messages for a safeguard dialog over it."""
        if (prompt := typed_prompt(record)) is not None:
            if not prompt.local_command:
                self.dialogs.models.note_prompt(
                    str(record.get("uuid") or ""), prompt.text, queued=prompt.queued
                )
        elif record.get("subtype") == "turn_duration":
            self.dialogs.models.note_turn_end()

    async def _maybe_publish_context_usage(self, record: dict[str, Any]) -> None:
        message: dict[str, Any] = record.get("message") or {}
        usage: dict[str, Any] = message.get("usage") or {}
        # Prefer the session's selection for the window: the transcript's resolved
        # id drops the ``[1m]`` that a model such as Sonnet 4.6 needs for 1M. Read
        # it fresh each publish to follow a model change.
        session = self._runtime.storage.get_session(self._session_id)
        model = (
            running_model(session.model, session.fallback_model)
            if session is not None
            else None
        ) or (str(message.get("model") or "") or None)
        snapshot = _context_usage_snapshot_from_message(
            model, usage, self._context_window_resolver
        )
        if snapshot is None:
            return
        # The ledger's model is the concrete resolved id for *this* turn, taken
        # from the transcript message itself (authoritative "actual model at
        # turn time", FR-4) — never the session's mutable latest ``resolved_model``,
        # which would rewrite earlier turns onto the current model when the
        # transcript is replayed from offset 0 after a resume. The session model
        # is only a fallback for a message with no model field.
        record_model = (str(message.get("model") or "") or None) or (
            session.resolved_model if session is not None else None
        )
        effort = session.effort if session is not None else None
        # Key on the breakdown too, so a same-total/different-split turn refreshes.
        sig = (
            snapshot.used_tokens,
            snapshot.context_window_tokens,
            tuple(sorted(snapshot.breakdown.items())),
        )
        context_changed = sig != self._context_usage_signature
        # Key the ledger on the message id (uuid fallback) so offset-zero replay
        # is idempotent; recorded regardless of the snapshot dedup so two turns
        # with identical totals both count. Broadcast it here only when the
        # context publish below won't (a deduped snapshot), so the aggregate
        # increment is never stranded, yet a changed turn still emits one frame.
        record_id = str(message.get("id") or record.get("uuid") or "")
        token_record = claude_token_usage_record(
            record_id, snapshot, model=record_model, effort=effort
        )
        if token_record is not None:
            await self._runtime.publish_token_usage_record(
                self._session_id, token_record, publish=not context_changed
            )
        if not context_changed:
            return
        self._context_usage_signature = sig
        await self._runtime.update_session_fields(
            self._session_id, context_usage=snapshot
        )

    async def _pane_alive(self) -> bool:
        session = self._runtime.storage.get_session(self._session_id)
        if session is None:
            return False
        try:
            info = await self._runtime.tmux.describe_target(pane_target(session))
        except TmuxError:
            return False
        return not info.pane_dead

    async def run(self) -> None:
        try:
            await self._follow()
        finally:
            self.end_settling()

    async def _follow(self) -> None:
        try:
            self.dialogs.adopt_open_cards()
            await self._replay_earlier_hops()
            await self._catch_up()
            await self._loop()
            if self._stop_requested:
                return
        except Exception:
            log.exception(
                "transcript tailer crashed",
                extra={"session_id": self._session_id},
            )
        # Not on cancel: terminate/restart close the card themselves; after a
        # backend shutdown the next tailer adopts it.
        await self.dialogs.close()

    async def _loop(self) -> None:
        while True:
            if self._stop_requested:
                await self._drain_rest()
                return
            session = self._runtime.storage.get_session(self._session_id)
            if session is None:
                return

            # Those who ask during this read wait for the next one.
            settling = len(self._settling)
            if await self._drain(force=settling > 0):
                # A full read: the rest is waiting. The loop is not held between
                # reads, so a large backlog does not starve it.
                await asyncio.sleep(0)
                continue
            self._release_settling(settling)

            if session.status not in (SessionStatus.EXITED, SessionStatus.ERROR):
                self._dialog_check_elapsed += _POLL_INTERVAL
                if self._dialog_check_elapsed >= _DIALOG_POLL_INTERVAL:
                    self._dialog_check_elapsed = 0.0
                    await self.dialogs.poll()
                    self._switch_back.poll()

            if session.status in (SessionStatus.EXITED, SessionStatus.ERROR):
                # One final drain in case records landed between the status
                # check and this point.
                await self._drain_rest()
                return

            if self._live is not None:
                self._registry_elapsed += _POLL_INTERVAL
                if self._registry_elapsed >= _REGISTRY_CHECK_INTERVAL:
                    self._registry_elapsed = 0.0
                    try:
                        moved = await self._plugin.follow_process_thread(
                            self._runtime, session, self._live, self._copy_watch
                        )
                    except Exception:
                        log.warning(
                            "process thread check failed",
                            extra={"session_id": self._session_id},
                            exc_info=True,
                        )
                        moved = False
                    if moved:
                        # This tailer was replaced; it finishes with a last drain.
                        continue

            self._pane_check_elapsed += _POLL_INTERVAL
            if self._pane_check_elapsed >= _PANE_CHECK_INTERVAL:
                self._pane_check_elapsed = 0.0
                if not await self._pane_alive():
                    await self._drain_rest()
                    await self._runtime._record_system_event(
                        self._session_id,
                        "Claude TUI session exited",
                        status=SessionStatus.EXITED,
                    )
                    return

            await asyncio.sleep(_POLL_INTERVAL)
