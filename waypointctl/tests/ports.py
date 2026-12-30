"""Ports for the servers a test has another process start."""

import fcntl
import os
import random
import socket
import tempfile
from pathlib import Path
from typing import IO

# Held until the test process ends, so a run beside this one takes other ports.
_claims: list[IO[str]] = []


def _below_the_ephemeral_range() -> range:
    try:
        setting = Path("/proc/sys/net/ipv4/ip_local_port_range").read_text()
        lowest = int(setting.split()[0])
    except OSError:
        lowest = 49152
    first = max(lowest - 4000, 1024)
    return range(first, max(lowest, first + 4000))


def free_port() -> int:
    """A port for a server to bind later, handed to one caller only.

    It is outside the ephemeral range, so no outgoing connection and no bind to
    port 0 is given it in the meantime.
    """
    folder = Path(tempfile.gettempdir()) / f"waypointctl-test-ports-{os.getuid()}"
    folder.mkdir(exist_ok=True)
    ports = _below_the_ephemeral_range()
    for port in random.sample(ports, len(ports)):
        claim = (folder / str(port)).open("a")
        try:
            fcntl.flock(claim, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", port))
        except OSError:
            claim.close()
            continue
        _claims.append(claim)
        return port
    raise RuntimeError("no free port below the ephemeral range")
