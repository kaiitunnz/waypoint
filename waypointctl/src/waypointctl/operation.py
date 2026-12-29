"""The one start or restart a state directory runs at a time.

The kernel releases the operation lock with the process that holds it, so an
operation that crashed never blocks the next one. A `stop` takes no part in that
lock: it cancels the running operation, which checks before it stops or starts
anything.
"""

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
    # What the operation is doing.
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
    """Another start or restart holds the operation lock."""


def hold_services() -> IO[str]:
    """Take the services lock, which closing the handle releases.

    It serialises a `stop` with an operation stopping and starting services.
    """
    handle = _open_lock("services.lock")
    fcntl.flock(handle, fcntl.LOCK_EX)
    return handle


def request_cancel(reason: str) -> None:
    """Cancel the running operation. Call with the services lock held."""
    _cancel_path().write_text(reason, encoding="utf-8")


def running_record() -> OperationRecord | None:
    """The start or restart in progress, in this process or another."""
    record = current_record()
    return None if record is None or record.ended else record


def current_record() -> OperationRecord | None:
    """The running operation, or how the last one ended; None after a crash."""
    record = _read_record()
    if record is None or record.ended or _is_locked():
        return record
    # It ended between the two reads, or it never will.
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
        while True:
            with hold_services():
                lock = _open_lock("operation.lock")
                if _acquire(lock):
                    # A stop from before this operation is not a stop of it.
                    _cancel_path().unlink(missing_ok=True)
                    operation = cls(lock, action, target, cancel)
                    operation.phase("checking what changed")
                    return operation
                lock.close()
                # The holder has been cancelled and is about to let go.
                if not _cancel_path().exists() or time.monotonic() >= deadline:
                    raise OperationBusy(_busy_message())
            # Without the services lock, which the holder may need in order to end.
            time.sleep(_CANCELLED_POLL_SECONDS)

    def phase(self, text: str) -> None:
        _write_record(OperationRecord(self.action, self.target, text))

    def cancelled_by(self) -> str | None:
        """What asked this operation to end early, if anything did."""
        if self._cancel.is_set():
            return "waypointd shutting down"
        try:
            return _cancel_path().read_text(encoding="utf-8")
        except FileNotFoundError:
            return None

    def finish(self, error: str | None = None) -> None:
        """Record how the operation ended, ``error`` if it failed, and let go."""
        reason = None if error is None else (error.splitlines() or ["failed"])[0]
        _write_record(OperationRecord(self.action, self.target, "", reason, ended=True))
        self._lock.close()

    def forget(self) -> None:
        """Release the lock, leaving nothing to report."""
        _record_path().unlink(missing_ok=True)
        self._lock.close()


def _busy_message() -> str:
    record = _read_record()
    running = (
        f"{record.action} {record.target} is already running ({record.phase})"
        if record is not None and not record.ended
        else "another start or restart is already running"
    )
    return f"{running}; try again when it has finished"


def _record_path() -> Path:
    return state_run_dir() / "operation.json"


def _cancel_path() -> Path:
    return state_run_dir() / "operation.cancel"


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
