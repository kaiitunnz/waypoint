"""The one start or restart a state directory runs at a time.

The kernel releases the operation lock with the process that holds it, so an
operation that crashed never blocks the next one. A `stop` takes no part in that
lock: it cancels the running operation, which checks before it stops or starts
anything.
"""

import contextlib
import fcntl
import json
import os
import time
from pathlib import Path
from threading import Event
from typing import IO, NamedTuple, Self

from waypointctl.paths import state_run_dir

# `status` holds the operation lock for an instant to see whether it is free,
# so taking the lock retries for this long.
_PROBE_GRACE_SECONDS = 1.0
# How often it retries meanwhile.
_PROBE_POLL_SECONDS = 0.02
# How long a cancelled operation may take to end what it was running.
_CANCELLED_WAIT_SECONDS = 30.0
# How often a start or restart looks whether the cancelled one has let go.
_CANCELLED_POLL_SECONDS = 0.1


class OperationRecord(NamedTuple):
    """What is known of one operation."""

    # "start", "restart" or "redeploy".
    action: str
    # The service or group it was asked to act on.
    target: str
    # What it is doing; empty once it has ended.
    phase: str
    # Why it failed, once it has.
    error: str | None = None
    # Set once it has ended, well or not.
    ended: bool = False

    @property
    def succeeded(self) -> bool:
        return self.ended and self.error is None

    def describe(self) -> str:
        if self.error is not None:
            return f"{self.action} {self.target} failed: {self.error}"
        return f"{self.action} {self.target}: {self.phase}"


class OperationBusy(RuntimeError):
    """A start or restart cannot run: another one does, or a stop cancelled it."""


def hold_services() -> IO[str]:
    """Take the services lock, which closing the handle releases.

    It serialises a `stop` with an operation stopping and starting services.
    """
    handle = _open_lock("services.lock")
    fcntl.flock(handle, fcntl.LOCK_EX)
    return handle


def cancel_requested() -> bool:
    """Whether a stop has cancelled an operation since the last one began."""
    return _cancel_path().exists()


def request_cancel(reason: str) -> None:
    """Cancel the running operation. Call with the services lock held."""
    # A full stop stays one, so the operation it cut still leaves no record.
    if _cancel_reason() == "stop all":
        reason = "stop all"
    # The stop goes on where this cannot be written, and an empty file cancels too.
    with contextlib.suppress(OSError):
        _cancel_path().write_text(reason, encoding="utf-8")


def current_record() -> OperationRecord | None:
    """The running operation, or how the last one ended; None after a crash."""
    record = _read_record()
    if record is None or record.ended or _is_locked():
        return record
    # Unlocked but not ended: it ended after that read, or its process died.
    record = _read_record()
    return record if record is not None and record.ended else None


def clear_ended() -> None:
    """Forget how the last operation ended. Call with the services lock held."""
    record = _read_record()
    if record is not None and record.ended:
        _record_path().unlink(missing_ok=True)


class Operation:
    def __init__(self, lock: IO[str], action: str, target: str, cancel: Event) -> None:
        self._lock = lock
        self._cancel = cancel
        self.action = action
        self.target = target

    @classmethod
    def begin(cls, action: str, target: str, cancel: Event) -> Self:
        deadline = time.monotonic() + _CANCELLED_WAIT_SECONDS
        # When the holder this waits for was cancelled.
        waited_for: int | None = None
        while True:
            with hold_services():
                cancelled = _cancelled_at()
                if waited_for is not None and cancelled not in (None, waited_for):
                    # A stop given during the wait is a stop of this operation too.
                    raise OperationBusy(f"cancelled by {_cancel_reason()}")
                lock = _open_lock("operation.lock")
                if _acquire(lock):
                    # A stop from before this operation is not a stop of it.
                    _cancel_path().unlink(missing_ok=True)
                    first = OperationRecord(action, target, "checking what changed")
                    try:
                        _write_record(first)
                    except OSError:
                        lock.close()
                        raise
                    return cls(lock, action, target, cancel)
                lock.close()
                # Only a cancelled holder is waited for.
                if cancelled is None or time.monotonic() >= deadline:
                    raise OperationBusy(_busy_message())
                if waited_for is None:
                    waited_for = cancelled
            # Without the services lock, which the holder may need in order to end.
            time.sleep(_CANCELLED_POLL_SECONDS)

    def phase(self, text: str) -> None:
        # A write that fails leaves an older phase; `begin` wrote the target a stop
        # needs.
        with contextlib.suppress(OSError):
            _write_record(OperationRecord(self.action, self.target, text))

    def cancelled_by(self) -> str | None:
        """What asked this operation to end early, if anything did."""
        if self._cancel.is_set():
            return "waypointd shutting down"
        return _cancel_reason()

    def finish(self, error: str | None = None) -> None:
        """Record how the operation ended, ``error`` if it failed, and let go."""
        # What cannot be written does not change how the operation ended.
        with self._lock, contextlib.suppress(OSError):
            # A full stop clears the record, so the operation it cut leaves none.
            if self.cancelled_by() == "stop all":
                _record_path().unlink(missing_ok=True)
            else:
                reason = (
                    None if error is None else (error.splitlines() or ["failed"])[0]
                )
                _write_record(
                    OperationRecord(self.action, self.target, "", reason, ended=True)
                )


def _busy_message() -> str:
    record = _read_record()
    if record is None or record.ended:
        return (
            "another start or restart is already running; "
            "try again when it has finished"
        )
    message = (
        f"{record.action} {record.target} is already running ({record.phase}); "
        "try again when it has finished"
    )
    # A redeploy can hang in git or uv, which a stop does not end.
    if record.action == "redeploy":
        message += ", or run waypointctl daemon restart if it is stuck"
    return message


def _record_path() -> Path:
    return state_run_dir() / "operation.json"


def _cancel_path() -> Path:
    return state_run_dir() / "operation.cancel"


def _cancel_reason() -> str | None:
    """What the cancel file asks, None where there is none."""
    try:
        # One the disk had no room to fill still cancels.
        return _cancel_path().read_text(encoding="utf-8") or "stop"
    except FileNotFoundError:
        return None


def _cancelled_at() -> int | None:
    """When the cancel file was last written, None where there is none."""
    try:
        return _cancel_path().stat().st_mtime_ns
    except FileNotFoundError:
        return None


def _open_lock(name: str) -> IO[str]:
    state_run_dir().mkdir(parents=True, exist_ok=True)
    return (state_run_dir() / name).open("a", encoding="utf-8")


def _acquire(lock: IO[str]) -> bool:
    deadline = time.monotonic() + _PROBE_GRACE_SECONDS
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            if time.monotonic() >= deadline:
                return False
            time.sleep(_PROBE_POLL_SECONDS)


def _is_locked() -> bool:
    try:
        handle = (state_run_dir() / "operation.lock").open(encoding="utf-8")
    except OSError:
        return False
    with handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def _write_record(record: OperationRecord) -> None:
    path = _record_path()
    partial = path.with_name(f"{path.name}.{os.getpid()}")
    partial.write_text(json.dumps(record._asdict()), encoding="utf-8")
    partial.replace(path)


def _read_record() -> OperationRecord | None:
    try:
        return OperationRecord(**json.loads(_record_path().read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return None
