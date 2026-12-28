import asyncio
import logging
import secrets
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, status

from waypoint.asyncio_tasks import cancel_and_wait
from waypoint.backends.registry import get_registry
from waypoint.held import UnsentMessageKeptError
from waypoint.recurrence import (
    MISSED_RUN_GRACE_SECONDS,
    RecurrenceError,
    next_occurrence_after,
    resolve_recurrence_base,
)
from waypoint.schemas import (
    PLUGIN_USAGE_SELECTION,
    USAGE_SELECTION_FIELDS,
    HeldMessageOrigin,
    HeldMessageRecord,
    IdleMessageBatchMode,
    ScheduleCreateRequest,
    ScheduledMessageCreateRequest,
    ScheduledMessageRecord,
    ScheduledMessageStatus,
    ScheduledMessageTrigger,
    ScheduledSessionRecord,
    SchedulerHoldReason,
    SchedulerState,
    ScheduleStatus,
    SessionCreateRequest,
    SessionEnvelope,
    SessionInputRequest,
    SessionRecord,
    SessionSource,
    SessionStatus,
    UsageSelection,
)
from waypoint.transports import InputNotSubmittedError

if TYPE_CHECKING:
    from waypoint.runtime import SessionRuntime

log = logging.getLogger("waypoint.scheduler")

POLL_INTERVAL_SECONDS = 5.0
# The loop's wait with nothing to fire; a new schedule or a resume wakes it.
NOTHING_DUE_WAIT_SECONDS = 60.0


def validate_timing_mode(
    delay_seconds: int | None,
    scheduled_at: datetime | None,
    cron: str | None,
    timezone: str | None,
    start_at: str | None = None,
) -> None:
    """Enforce the timing-mode exclusivity matrix, raising HTTP 400.

    Runs at the scheduler boundary rather than as a Pydantic validator so the
    API returns 400 (not the 422 a request-body validator would produce).
    """
    if cron is not None and timezone is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="a recurring schedule needs both cron and timezone",
        )
    if timezone is not None and cron is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="timezone is only valid together with cron for a recurring schedule",
        )
    recurring = cron is not None
    if start_at is not None and not recurring:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="start_at is only valid for a recurring schedule",
        )
    has_one_time = delay_seconds is not None or scheduled_at is not None
    if recurring and has_one_time:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "one-time timing (delay_seconds/scheduled_at) cannot be combined "
                "with a recurring cron schedule"
            ),
        )
    if delay_seconds is not None and scheduled_at is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="provide either delay_seconds or scheduled_at, not both",
        )
    if not recurring and not has_one_time:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "provide one-time timing (delay_seconds or scheduled_at) or a "
                "recurring cron and timezone"
            ),
        )


def validate_permission_mode_for_backend(backend: str, mode: str | None) -> str | None:
    """Resolve a user-supplied starting mode for a given backend.

    Returns the canonical mode string when accepted, ``None`` when the caller
    didn't pick one (so the runtime can pick its own default), and raises a
    400 HTTPException for unknown modes.
    """
    if mode is None or mode == "":
        return None
    registry = get_registry()
    if not registry.has_backend(backend):
        return None
    plugin = registry.get(backend)
    allowed = tuple(spec.id for spec in plugin.capabilities.permission_modes)
    if not allowed:
        return None
    if mode not in allowed:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"unsupported {backend} permission mode: {mode}; "
                f"expected one of {', '.join(allowed)}"
            ),
        )
    return mode


class Scheduler:
    """Polls scheduled session entries and launches them when they come due."""

    def __init__(self, runtime: "SessionRuntime") -> None:
        self._runtime = runtime
        self._task: asyncio.Task[None] | None = None
        self._wakeup = asyncio.Event()
        # Message schedules being delivered, by the loop or a send-now request.
        self._sending: set[str] = set()
        # One-shots already run, by the loop or a send-now, until their row is seen
        # resolved. One whose outcome could not be written stays pending and must
        # not run again.
        self._attempted: set[str] = set()

    async def start(self) -> None:
        if self._task is not None:
            return
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        task = self._task
        self._task = None
        if task is not None:
            await cancel_and_wait(task)

    def state(self) -> SchedulerState:
        return self._runtime.storage.get_scheduler_state()

    def is_held(self) -> bool:
        """Whether automatic delivery is held: the loop fires nothing and the
        held queue releases nothing on its own."""
        return self.state().held

    def consume_hold_request(self) -> None:
        """Hold when the start request file exists, then delete the file so it
        asks once."""
        path = self._runtime.settings.scheduler_hold_request_path
        try:
            note = path.read_text(encoding="utf-8", errors="replace").strip()
        except FileNotFoundError:
            return
        except OSError:
            log.exception("hold request %s is unreadable; holding anyway", path)
            note = ""
        # On disk before the request goes, so a crash between the two holds again.
        self._runtime.storage.hold_scheduler(
            datetime.now(UTC), SchedulerHoldReason.STARTUP, note or None
        )
        self._runtime.storage.checkpoint()
        log.warning("automatic delivery held at start by %s", path)
        try:
            path.unlink()
        except OSError:
            log.exception("could not remove the hold request %s", path)

    def hold(self) -> SchedulerState:
        """Hold automatic delivery until ``resume``. A delivery or launch already
        under way completes."""
        state = self._runtime.storage.hold_scheduler(
            datetime.now(UTC), SchedulerHoldReason.COMMAND
        )
        asyncio.create_task(self._publish_update())
        return state

    def resume(self) -> SchedulerState:
        self._runtime.storage.resume_scheduler()
        self._wakeup.set()
        self._runtime.held.drain_all()
        asyncio.create_task(self._publish_update())
        return self.state()

    def list_schedules(self) -> list[ScheduledSessionRecord]:
        return self._runtime.storage.list_schedules()

    def create_schedule(
        self,
        request: ScheduleCreateRequest,
        *,
        preset_id: str | None = None,
        preset_name: str | None = None,
    ) -> ScheduledSessionRecord:
        scheduled_at = self._resolve_scheduled_at(request)
        permission_mode = self._resolve_permission_mode(request)
        # Validate launch target and transport up-front so the user gets
        # immediate feedback instead of a failure when the schedule fires.
        launch_target = None
        if request.launch_target_id:
            launch_target = self._runtime._resolve_launch_target(
                request.launch_target_id, request.backend
            )
        if request.transport is not None:
            self._runtime._validate_supported_transport(
                request.backend, request.transport
            )
        # Validate the account profile up-front and capture its label; the
        # config-dir is resolved from the profile at fire time (not snapshotted),
        # so the schedule launches under the profile as it exists when it fires.
        account_profile_label = None
        if request.account_profile_id is not None:
            account_profile_label = self._runtime._require_account_profile(
                request.backend, request.account_profile_id, launch_target
            ).label
        # Validate a chosen usage-limit source up-front; persist the normalized
        # triple so fire time can re-validate it. One left open is resolved when
        # the schedule fires.
        usage_chosen = bool(set(USAGE_SELECTION_FIELDS) & request.model_fields_set)
        usage_source, usage_provider_id, usage_account_key = (
            self._runtime.validate_usage_limit_selection(*UsageSelection.of(request))
            if usage_chosen
            else PLUGIN_USAGE_SELECTION
        )
        cwd = request.cwd
        if launch_target is not None and not cwd:
            cwd = launch_target.default_cwd
        now = datetime.now(UTC)
        record = ScheduledSessionRecord(
            id=self._generate_id(),
            backend=request.backend,
            cwd=cwd,
            launch_target_id=request.launch_target_id,
            launch_mode=request.launch_mode,
            transport=request.transport,
            title=request.title,
            args=list(request.args),
            config_overrides=list(request.config_overrides),
            launch_env=self._runtime._effective_launch_env_for_request(
                request, launch_target
            ),
            initial_prompt=request.initial_prompt,
            permission_mode=permission_mode,
            model=request.model or None,
            effort=request.effort or None,
            scheduled_at=scheduled_at,
            created_at=now,
            status=ScheduleStatus.PENDING,
            cron=request.cron,
            timezone=request.timezone,
            preset_id=preset_id,
            preset_name=preset_name,
            account_profile_id=request.account_profile_id,
            account_profile_label=account_profile_label,
            usage_limit_source=usage_source,
            usage_provider_id=usage_provider_id,
            usage_provider_account_key=usage_account_key,
            usage_limit_source_explicit=usage_chosen,
        )
        self._runtime.storage.create_schedule(record)
        self._wakeup.set()
        asyncio.create_task(self._publish_update())
        return record

    def cancel_schedule(self, schedule_id: str) -> ScheduledSessionRecord:
        existing = self._runtime.storage.get_schedule(schedule_id)
        if existing is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="schedule not found"
            )
        if existing.status == ScheduleStatus.PENDING:
            updated = self._runtime.storage.update_schedule(
                schedule_id, status=ScheduleStatus.CANCELLED
            )
            asyncio.create_task(self._publish_update())
            return updated
        # Already terminal — drop the row so the user can clear it from the
        # list. Returning the pre-delete record keeps the API symmetric.
        self._runtime.storage.delete_schedule(schedule_id)
        asyncio.create_task(self._publish_update())
        return existing

    def list_message_schedules(
        self, session_id: str | None = None
    ) -> list[ScheduledMessageRecord]:
        return self._runtime.storage.list_scheduled_messages(session_id=session_id)

    def create_message_schedule(
        self, session_id: str, request: ScheduledMessageCreateRequest
    ) -> ScheduledMessageRecord:
        session = self._runtime.storage.get_session(session_id)
        if session is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"session {session_id} not found",
            )
        if (
            request.text == ""
            and request.command is None
            and not request.items
            and not request.attachments
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="message schedule must have text, command, items, or attachments",
            )
        if request.trigger == ScheduledMessageTrigger.IDLE:
            return self._create_idle_message_schedule(session, request)
        if request.idle_batch_mode is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="idle_batch_mode is only valid with trigger=idle",
            )
        scheduled_at = self._resolve_scheduled_at(request)
        now = datetime.now(UTC)
        if request.scheduled_at is not None and scheduled_at <= now:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="scheduled_at must be in the future",
            )
        record = ScheduledMessageRecord(
            id=self._generate_id(),
            session_id=session_id,
            text=request.text,
            submit=request.submit,
            command=request.command,
            items=request.items,
            attachments=list(request.attachments),
            scheduled_at=scheduled_at,
            created_at=now,
            status=ScheduledMessageStatus.PENDING,
            cron=request.cron,
            timezone=request.timezone,
        )
        self._runtime.storage.create_scheduled_message(record)
        self._register_attachment_references(record)
        self._wakeup.set()
        asyncio.create_task(self._publish_update())
        return record

    def _create_idle_message_schedule(
        self, session: SessionRecord, request: ScheduledMessageCreateRequest
    ) -> ScheduledMessageRecord:
        if any(
            field is not None
            for field in (
                request.delay_seconds,
                request.scheduled_at,
                request.cron,
                request.timezone,
                request.start_at,
            )
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="trigger=idle cannot be combined with any timing/recurrence field",
            )
        if session.status in {SessionStatus.EXITED, SessionStatus.ERROR}:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"session {session.id} is {session.status} and cannot queue an idle message",
            )
        mode = request.idle_batch_mode or IdleMessageBatchMode.NEXT_CYCLE
        now = datetime.now(UTC)
        record = ScheduledMessageRecord(
            id=self._generate_id(),
            session_id=session.id,
            text=request.text,
            submit=request.submit,
            command=request.command,
            items=request.items,
            attachments=list(request.attachments),
            # The enqueue time, until a delivery overwrites it.
            scheduled_at=now,
            created_at=now,
            status=ScheduledMessageStatus.PENDING,
            trigger=ScheduledMessageTrigger.IDLE,
        )
        self._runtime.storage.create_idle_scheduled_message(
            record, mode, self._attempted
        )
        self._register_attachment_references(record)
        # An already-idle with_previous (new batch) delivers now; the wake lets
        # the loop pick it up without waiting for the fallback poll.
        self._wakeup.set()
        asyncio.create_task(self._publish_update())
        return record

    def cancel_message_schedule(self, message_id: str) -> ScheduledMessageRecord:
        existing = self._runtime.storage.get_scheduled_message(message_id)
        if existing is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="message schedule not found",
            )
        if message_id in self._sending:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="message schedule is being sent",
            )
        self._release_attachment_references(existing)
        if existing.status == ScheduledMessageStatus.PENDING:
            updated = self._runtime.storage.update_scheduled_message(
                message_id, status=ScheduledMessageStatus.CANCELLED
            )
            asyncio.create_task(self._publish_update())
            return updated
        self._runtime.storage.delete_scheduled_message(message_id)
        asyncio.create_task(self._publish_update())
        return existing

    async def send_message_now(
        self, message_id: str
    ) -> tuple[ScheduledMessageRecord, bool]:
        """Deliver a pending message schedule now; returns the record and whether
        the session held the message instead of sending it.

        A one-shot or when-idle record resolves to ``sent``; a recurring record
        delivers one occurrence and keeps its next run. A delivery that raises
        leaves the schedule pending, except that a deleted target session, or a
        message the session now holds as unsent, records a failure.
        """
        record = self._runtime.storage.get_scheduled_message(message_id)
        if record is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="message schedule not found",
            )
        if record.status != ScheduledMessageStatus.PENDING:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"message schedule is {record.status.value}",
            )
        if message_id in self._attempted:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="message schedule already ran, but its outcome was not saved",
            )
        if message_id in self._sending:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="message schedule is already being sent",
            )
        with self._claim(message_id):
            try:
                return await self._send_now(record)
            finally:
                await self._publish_update()

    @contextmanager
    def _claim(self, message_id: str) -> Iterator[None]:
        self._sending.add(message_id)
        try:
            yield
        finally:
            self._sending.discard(message_id)

    def _record_delivery(
        self,
        record: ScheduledMessageRecord,
        failure: str | None = None,
        ran_at: datetime | None = None,
    ) -> ScheduledMessageRecord:
        """Write a delivery's outcome: a recurring record keeps its schedule and
        notes the run, any other resolves and drops its attachment pins."""
        outcome = ScheduledMessageStatus.SENT
        if failure is not None:
            outcome = ScheduledMessageStatus.FAILED
        fields: dict[str, Any]
        if record.cron is not None:
            fields = {
                "last_run_at": ran_at,
                "last_run_status": outcome.value,
                "last_failure_reason": failure,
            }
        else:
            self._attempted.add(record.id)
            fields = {"status": outcome, "failure_reason": failure}
            if ran_at is not None:
                fields["scheduled_at"] = ran_at
        try:
            updated = self._runtime.storage.update_scheduled_message(
                record.id, **fields
            )
        except KeyError:
            # Deleted with its session while the delivery was in flight.
            updated = record.model_copy(update=fields)
        if record.cron is None:
            self._release_attachment_references(record)
        return updated

    async def _send_now(
        self, record: ScheduledMessageRecord
    ) -> tuple[ScheduledMessageRecord, bool]:
        storage = self._runtime.storage
        now = datetime.now(UTC)
        if storage.get_session(record.session_id) is None:
            # A deleted target is final, so the schedule records it like a timed run.
            self._record_delivery(
                record, "session not found", now if record.cron else None
            )
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"session {record.session_id} not found",
            )
        in_oldest_batch = (
            record.trigger == ScheduledMessageTrigger.IDLE
            and self._batchable_idle(record.session_id)[0].idle_batch
            == record.idle_batch
        )
        claimed_next = None
        if (
            record.cron is not None
            and record.timezone is not None
            and record.scheduled_at <= now
        ):
            # The due occurrence is this send, so the loop must not run it too.
            try:
                claimed_next = next_occurrence_after(record.cron, record.timezone, now)
            except RecurrenceError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
                ) from exc
            storage.claim_recurring_message(
                record.id, record.scheduled_at, claimed_next
            )
        try:
            result = await self._send_input(record)
        except UnsentMessageKeptError as exc:
            # The session's queue holds the message now, so the schedule must not
            # send it again.
            self._record_delivery(record, exc.detail, now)
            self._consume_idle_point(record, in_oldest_batch)
            raise
        except Exception as exc:
            if claimed_next is not None:
                # Nothing was delivered, so the occurrence is still due.
                try:
                    storage.claim_recurring_message(
                        record.id, claimed_next, record.scheduled_at
                    )
                except Exception:  # noqa: BLE001
                    # The refusal below is what the person needs to see.
                    log.exception(
                        "send-now occurrence restore failed",
                        extra={"msg_id": record.id},
                    )
            if isinstance(exc, HTTPException):
                raise
            log.exception("send-now delivery failed", extra={"msg_id": record.id})
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)
            ) from exc
        try:
            updated = self._record_delivery(record, ran_at=now)
        finally:
            self._consume_idle_point(record, in_oldest_batch)
        return updated, isinstance(result, HeldMessageRecord)

    def _consume_idle_point(
        self, record: ScheduledMessageRecord, in_oldest_batch: bool
    ) -> None:
        """Emptying the oldest batch consumes this idle point, as a delivery at
        idle does."""
        if in_oldest_batch and all(
            item.idle_batch != record.idle_batch
            for item in self._batchable_idle(record.session_id)
        ):
            self._runtime.storage.arm_wait_for_oldest_idle_batch(
                record.session_id, self._attempted
            )

    def _batchable_idle(self, session_id: str) -> list[ScheduledMessageRecord]:
        # A record whose outcome was lost stays pending; it takes no further part
        # in batching, so the batches behind it still go out.
        return [
            item
            for item in self._runtime.storage.list_pending_idle_messages(session_id)
            if item.id not in self._attempted
        ]

    def _launch_still_pending(self, schedule_id: str) -> bool:
        # Re-read at its turn: earlier launches in the pass can outlast a cancel.
        if schedule_id in self._attempted:
            return False
        current = self._runtime.storage.get_schedule(schedule_id)
        return current is not None and current.status == ScheduleStatus.PENDING

    def _message_still_pending(self, message_id: str) -> bool:
        # Re-read at its turn: earlier deliveries in the pass can outlast a cancel
        # or a send-now.
        if message_id in self._sending or message_id in self._attempted:
            return False
        current = self._runtime.storage.get_scheduled_message(message_id)
        return current is not None and current.status == ScheduledMessageStatus.PENDING

    async def purge_session_messages(self, session_id: str) -> int:
        # The session's attachment dir (and its schedule-reference index) is
        # discarded wholesale when the session is deleted, so no per-record
        # release is needed here.
        removed = self._runtime.storage.delete_scheduled_messages_by_session(session_id)
        if removed:
            await self._publish_update()
        return removed

    def clear_message_history(self, session_id: str | None = None) -> int:
        for record in self._runtime.storage.list_scheduled_messages(
            [
                ScheduledMessageStatus.SENT,
                ScheduledMessageStatus.CANCELLED,
                ScheduledMessageStatus.FAILED,
            ],
            session_id=session_id,
        ):
            self._release_attachment_references(record)
        removed = self._runtime.storage.delete_scheduled_messages_by_status(
            [
                ScheduledMessageStatus.SENT,
                ScheduledMessageStatus.CANCELLED,
                ScheduledMessageStatus.FAILED,
            ],
            session_id=session_id,
        )
        if removed:
            asyncio.create_task(self._publish_update())
        return removed

    def _register_attachment_references(self, record: ScheduledMessageRecord) -> None:
        """Pin a pending schedule's attachments against the orphan sweep until it
        resolves."""
        if not record.attachments:
            return
        self._runtime.attachments.mark_schedule_references(
            record.session_id, record.id, list(record.attachments)
        )

    def _release_attachment_references(self, record: ScheduledMessageRecord) -> None:
        if not record.attachments:
            return
        self._runtime.attachments.release_schedule_references(
            record.session_id, record.id, list(record.attachments)
        )

    def notify_idle(self, session_id: str, idle_at: datetime) -> None:
        """A normalized event reports ``session_id`` is idle at ``idle_at``.

        Release the oldest pending idle batch's transition wait (only when that
        batch predates this idle point) and wake the loop so it delivers on the
        next turn instead of waiting for the bounded fallback poll.
        """
        try:
            self._runtime.storage.release_idle_wait_for_transition(
                session_id, idle_at, self._attempted
            )
        except Exception:  # noqa: BLE001
            log.exception("idle wait release failed", extra={"session_id": session_id})
        self._wakeup.set()

    def clear_history(self) -> int:
        removed = self._runtime.storage.delete_schedules_by_status(
            [
                ScheduleStatus.LAUNCHED,
                ScheduleStatus.CANCELLED,
                ScheduleStatus.FAILED,
            ]
        )
        if removed:
            asyncio.create_task(self._publish_update())
        return removed

    async def _loop(self) -> None:
        while True:
            try:
                await self._fire_due_schedules()
                next_wait = self._compute_wait_seconds()
            except Exception:  # noqa: BLE001
                log.exception("scheduler pass failed")
                next_wait = POLL_INTERVAL_SECONDS
            self._wakeup.clear()
            try:
                await asyncio.wait_for(self._wakeup.wait(), timeout=next_wait)
            except TimeoutError:
                pass

    @contextmanager
    def _isolated(self, **context: str) -> Iterator[None]:
        """Log one schedule's failure and let the pass go on."""
        try:
            yield
        except Exception:  # noqa: BLE001
            log.exception("scheduled item failed", extra=context)

    def _compute_wait_seconds(self) -> float:
        if self.is_held():
            return NOTHING_DUE_WAIT_SECONDS
        pending = self._runtime.storage.list_schedules([ScheduleStatus.PENDING])
        pending_msgs = self._runtime.storage.list_scheduled_messages(
            [ScheduledMessageStatus.PENDING]
        )
        self._attempted &= {item.id for item in pending} | {
            item.id for item in pending_msgs
        }
        # Only timed records feed the absolute due time. Idle records carry a
        # past enqueue timestamp; they wake on normalized idle events and fall
        # back to bounded polling, so they never drive the wait toward 0.
        has_idle = any(
            item.trigger == ScheduledMessageTrigger.IDLE for item in pending_msgs
        )
        all_times = [
            item.scheduled_at for item in pending if item.id not in self._attempted
        ]
        all_times.extend(
            item.scheduled_at
            for item in pending_msgs
            if item.trigger != ScheduledMessageTrigger.IDLE
            and item.id not in self._attempted
        )
        if not all_times:
            return POLL_INTERVAL_SECONDS if has_idle else NOTHING_DUE_WAIT_SECONDS
        soonest = min(all_times)
        delta = (soonest - datetime.now(UTC)).total_seconds()
        if delta <= 0:
            return 0.5
        return min(delta, POLL_INTERVAL_SECONDS)

    async def _fire_due_schedules(self) -> None:
        # One clock read for the batch so a slow sequential fire can't shift the
        # grace window under a later due occurrence.
        now = datetime.now(UTC)
        pending = self._runtime.storage.list_schedules([ScheduleStatus.PENDING])
        for schedule in pending:
            if schedule.scheduled_at > now:
                continue
            # At each item's turn: a hold can land while an earlier one fires.
            if self.is_held():
                return
            with self._isolated(schedule_id=schedule.id):
                if schedule.cron is not None:
                    await self._claim_and_fire(
                        schedule,
                        now,
                        self._runtime.storage.claim_recurring_schedule,
                        self._fire_recurring,
                        "schedule_id",
                    )
                elif self._launch_still_pending(schedule.id):
                    self._attempted.add(schedule.id)
                    await self._fire(schedule)
        pending_msgs = self._runtime.storage.list_scheduled_messages(
            [ScheduledMessageStatus.PENDING]
        )
        for msg in pending_msgs:
            # Idle records carry an enqueue timestamp in the past; they must not
            # be treated as time-due. They fire from the idle pass below.
            if msg.trigger == ScheduledMessageTrigger.IDLE or msg.scheduled_at > now:
                continue
            if self.is_held():
                return
            with self._isolated(msg_id=msg.id):
                if not self._message_still_pending(msg.id):
                    continue
                with self._claim(msg.id):
                    if msg.cron is not None:
                        await self._claim_and_fire(
                            msg,
                            now,
                            self._runtime.storage.claim_recurring_message,
                            self._fire_recurring_message,
                            "msg_id",
                        )
                    else:
                        await self._fire_message(msg)
        await self._fire_due_idle_messages()

    async def _fire_due_idle_messages(self) -> None:
        """Deliver at most the oldest eligible idle batch per idle session.

        Groups pending idle records by session and, for each session, delivers
        only its smallest batch number (in creation order) when the session is
        exactly IDLE and the batch is not waiting for a fresh idle transition.
        A later batch never dispatches in the same idle point.
        """
        pending = self._runtime.storage.list_pending_idle_messages()
        if not pending:
            return
        # Fixed with the listing: one sent by hand later in this pass still marks
        # its batch, so the batch behind it is not picked from this stale listing.
        lost = frozenset(self._attempted)
        by_session: dict[str, list[ScheduledMessageRecord]] = {}
        for record in pending:
            if record.id not in lost:
                by_session.setdefault(record.session_id, []).append(record)
        for session_id, records in by_session.items():
            if self.is_held():
                return
            with self._isolated(session_id=session_id):
                await self._fire_idle_batch(session_id, records)

    async def _fire_idle_batch(
        self, session_id: str, records: list[ScheduledMessageRecord]
    ) -> None:
        session = self._runtime.storage.get_session(session_id)
        if session is None:
            for record in records:
                self._record_delivery(record, "session not found")
            await self._publish_update()
            return
        if session.status != SessionStatus.IDLE:
            return
        # ``records`` is already FIFO by (batch, created_at, id); the first
        # record's batch is the smallest for this session.
        selected_batch = records[0].idle_batch
        batch = [r for r in records if r.idle_batch == selected_batch]
        if batch[0].wait_for_idle_transition:
            # Still waiting for a later idle transition (a next_cycle created
            # while already idle, or a batch armed after an earlier delivery).
            return
        fired = False
        cut_short = False
        for record in batch:
            with self._isolated(msg_id=record.id):
                if not self._message_still_pending(record.id):
                    continue
                if self.is_held():
                    cut_short = True
                    break
                fired = True
                with self._claim(record.id):
                    await self._fire_idle_message(record)
        if not fired:
            return
        # Consume this idle point regardless of per-message outcome so a later
        # batch cannot leak into the same cycle. A batch cut short by a hold is
        # still the oldest, and arming it would strand the rest of it when what
        # went out started no turn.
        if not cut_short:
            self._runtime.storage.arm_wait_for_oldest_idle_batch(
                session_id, self._attempted
            )
        await self._publish_update()

    async def _deliver_due(self, record: ScheduledMessageRecord) -> str | None:
        """Deliver a due message; returns why it failed, else None."""
        try:
            if self._runtime.storage.get_session(record.session_id) is None:
                log.warning(
                    "scheduled message target missing", extra={"msg_id": record.id}
                )
                return "session not found"
            await self._send_input(record)
        except UnsentMessageKeptError as exc:
            log.warning("scheduled message %s: %s", record.id, exc.detail)
            return exc.detail
        except Exception as exc:  # noqa: BLE001
            log.exception("scheduled message send failed", extra={"msg_id": record.id})
            return str(exc)
        return None

    async def _fire_idle_message(self, record: ScheduledMessageRecord) -> None:
        failure = await self._deliver_due(record)
        self._record_delivery(record, failure, datetime.now(UTC))

    async def _claim_and_fire(
        self,
        record: ScheduledSessionRecord | ScheduledMessageRecord,
        now: datetime,
        claim: Callable[
            [str, datetime, datetime],
            ScheduledSessionRecord | ScheduledMessageRecord | None,
        ],
        fire: Callable[[Any, datetime], Awaitable[None]],
        id_key: str,
    ) -> None:
        # Advance the recurrence to its next occurrence before running, so a
        # second poll or a restart cannot fire the same occurrence twice.
        occurrence = record.scheduled_at
        if record.cron is None or record.timezone is None:
            return
        try:
            next_at = next_occurrence_after(record.cron, record.timezone, now)
        except RecurrenceError:
            log.exception("recurrence advance failed", extra={id_key: record.id})
            return
        claimed = claim(record.id, occurrence, next_at)
        if claimed is None:
            return
        log.info(
            "recurrence claimed",
            extra={
                id_key: record.id,
                "occurrence": occurrence.isoformat(),
                "next_run": next_at.isoformat(),
            },
        )
        if (now - occurrence).total_seconds() > MISSED_RUN_GRACE_SECONDS:
            log.info(
                "recurrence misfire skipped",
                extra={id_key: record.id, "occurrence": occurrence.isoformat()},
            )
            await self._publish_update()
            return
        await fire(claimed, occurrence)

    async def _launch_session(self, schedule: ScheduledSessionRecord) -> str:
        # A provider selection is always a choice; a plugin one only if recorded
        # as such. Re-validate a chosen one at fire time so a provider/account
        # that disappeared since scheduling fails this run with a safe reason
        # rather than silently launching under the plugin source. Otherwise the
        # request carries none, and the launch takes the profile's default.
        usage_fields: dict[str, Any] = {}
        if (
            schedule.usage_limit_source_explicit
            or schedule.usage_limit_source == "usage_provider"
        ):
            selection = self._runtime.validate_usage_limit_selection(
                *UsageSelection.of(schedule)
            )
            usage_fields = selection.as_fields()
        session = await self._runtime.create_session(
            SessionCreateRequest(
                backend=schedule.backend,
                cwd=schedule.cwd,
                launch_target_id=schedule.launch_target_id,
                launch_mode=schedule.launch_mode,
                transport=schedule.transport,
                title=schedule.title,
                args=schedule.args,
                config_overrides=schedule.config_overrides,
                launch_env=schedule.launch_env,
                source_mode=SessionSource.MANAGED,
                permission_mode=schedule.permission_mode,
                model=schedule.model,
                effort=schedule.effort,
                account_profile_id=schedule.account_profile_id,
                **usage_fields,
            ),
            preset_id=schedule.preset_id,
            preset_name=schedule.preset_name,
        )
        if schedule.initial_prompt:
            # Some backends aren't idle the tick they finish boot.
            await asyncio.sleep(0.1)
            try:
                await self._runtime.handle_input(
                    session.id,
                    SessionInputRequest(text=schedule.initial_prompt, submit=True),
                )
            except InputNotSubmittedError as exc:
                # The schedule records no session for a failed launch.
                raise RuntimeError(
                    f"session {session.id} launched, but {exc.detail}"
                ) from exc
        return session.id

    async def _send_input(
        self, record: ScheduledMessageRecord
    ) -> SessionRecord | HeldMessageRecord:
        return await self._runtime.held.deliver(
            record.session_id,
            SessionInputRequest(
                text=record.text,
                submit=record.submit,
                command=record.command,
                items=record.items,
                attachments=list(record.attachments) if record.attachments else None,
            ),
            HeldMessageOrigin.SCHEDULE,
        )

    async def _fire_message(self, record: ScheduledMessageRecord) -> None:
        self._record_delivery(record, await self._deliver_due(record))
        await self._publish_update()

    def _record_launch(self, schedule_id: str, **fields: Any) -> None:
        """Write a launch's outcome; the row may have been cancelled and then
        dismissed while the session was launching."""
        try:
            self._runtime.storage.update_schedule(schedule_id, **fields)
        except KeyError:
            log.info(
                "schedule dismissed mid-launch", extra={"schedule_id": schedule_id}
            )

    async def _fire(self, schedule: ScheduledSessionRecord) -> None:
        try:
            session_id = await self._launch_session(schedule)
            self._record_launch(
                schedule.id,
                status=ScheduleStatus.LAUNCHED,
                session_id=session_id,
            )
        except Exception as exc:  # noqa: BLE001
            log.exception(
                "scheduled session launch failed",
                extra={"schedule_id": schedule.id},
            )
            self._record_launch(
                schedule.id,
                status=ScheduleStatus.FAILED,
                failure_reason=str(exc),
            )
        await self._publish_update()

    async def _fire_recurring(
        self, schedule: ScheduledSessionRecord, occurrence: datetime
    ) -> None:
        # Stays pending — the claim already advanced scheduled_at; a failure is
        # recorded in last_run_* without disabling the recurrence.
        try:
            session_id = await self._launch_session(schedule)
            self._record_launch(
                schedule.id,
                session_id=session_id,
                last_run_at=occurrence,
                last_run_status=ScheduleStatus.LAUNCHED.value,
                last_failure_reason=None,
            )
            log.info(
                "recurrence launched",
                extra={
                    "schedule_id": schedule.id,
                    "occurrence": occurrence.isoformat(),
                },
            )
        except Exception as exc:  # noqa: BLE001
            log.exception(
                "recurring session launch failed",
                extra={"schedule_id": schedule.id},
            )
            self._record_launch(
                schedule.id,
                last_run_at=occurrence,
                last_run_status=ScheduleStatus.FAILED.value,
                last_failure_reason=str(exc),
            )
        await self._publish_update()

    async def _fire_recurring_message(
        self, record: ScheduledMessageRecord, occurrence: datetime
    ) -> None:
        failure = await self._deliver_due(record)
        self._record_delivery(record, failure, occurrence)
        if failure is None:
            log.info(
                "recurrence sent",
                extra={"msg_id": record.id, "occurrence": occurrence.isoformat()},
            )
        await self._publish_update()

    async def _publish_update(self) -> None:
        await self._runtime.broadcast.publish(
            SessionEnvelope(
                type="schedule_list_update",
                payload={
                    "schedules": [
                        item.model_dump(mode="json") for item in self.list_schedules()
                    ],
                    "message_schedules": [
                        item.model_dump(mode="json")
                        for item in self.list_message_schedules()
                    ],
                    "scheduler": self.state().model_dump(mode="json"),
                },
            )
        )

    @staticmethod
    def _resolve_permission_mode(request: ScheduleCreateRequest) -> str | None:
        return validate_permission_mode_for_backend(
            request.backend, request.permission_mode
        )

    @staticmethod
    def _resolve_scheduled_at(
        request: ScheduleCreateRequest | ScheduledMessageCreateRequest,
    ) -> datetime:
        validate_timing_mode(
            request.delay_seconds,
            request.scheduled_at,
            request.cron,
            request.timezone,
            request.start_at,
        )
        if request.cron is not None and request.timezone is not None:
            try:
                base = resolve_recurrence_base(
                    datetime.now(UTC), request.timezone, request.start_at
                )
                return next_occurrence_after(request.cron, request.timezone, base)
            except RecurrenceError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
                ) from exc
        if request.scheduled_at is not None:
            scheduled_at = request.scheduled_at
            if scheduled_at.tzinfo is None:
                scheduled_at = scheduled_at.replace(tzinfo=UTC)
            return scheduled_at.astimezone(UTC)
        if request.delay_seconds is not None:
            if request.delay_seconds < 0:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="delay_seconds must be non-negative",
                )
            return datetime.now(UTC) + timedelta(seconds=request.delay_seconds)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="schedule must provide scheduled_at or delay_seconds",
        )

    @staticmethod
    def _generate_id() -> str:
        return f"sched-{secrets.token_hex(4)}"
