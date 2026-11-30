"""Child processes that must not outlive the backend.

A server the backend starts in its own session (``start_new_session=True``) is
not in the backend's process group, so a backend that dies without its
shutdown path (a crash, SIGKILL, an OOM kill) leaves it running under init.
On Linux the kernel can signal such a child when its parent dies.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import signal
import sys
from collections.abc import Callable

_PR_SET_PDEATHSIG = 1


def _load_prctl() -> Callable[..., int] | None:
    if not sys.platform.startswith("linux"):
        return None
    try:
        libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
    except OSError:
        return None
    return getattr(libc, "prctl", None)


# Resolved in the parent: the child between fork and exec should not dlopen.
_PRCTL = _load_prctl()


def die_with_parent() -> Callable[[], None] | None:
    """A ``preexec_fn`` that sends the child SIGTERM when this process dies.

    Returns None where the platform has no such signal (anything but Linux),
    so callers pass it straight through as ``preexec_fn``.
    """
    prctl = _PRCTL
    if prctl is None:
        return None
    parent = os.getpid()

    def _arm() -> None:
        prctl(_PR_SET_PDEATHSIG, signal.SIGTERM, 0, 0, 0)
        # The parent may have died between the fork and the prctl call.
        if os.getppid() != parent:
            os.kill(os.getpid(), signal.SIGTERM)

    return _arm
