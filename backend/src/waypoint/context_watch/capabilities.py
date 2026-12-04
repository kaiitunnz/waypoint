"""How a session is compacted, from its agent and its transport.

The agent knows its compaction command and what the ended compaction's note
starts with; the transport knows whether it queues the command behind a running
turn and how long it must be quiet around one. Nothing here names a backend.
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from waypoint.backends.base import ContextCompaction
from waypoint.schemas import SessionRecord
from waypoint.transports.base import CompactionTransport

if TYPE_CHECKING:
    from waypoint.runtime import SessionRuntime

# The transport timing of a session whose transport cannot be resolved, which
# nothing is sent to anyway.
DEFAULT_TRANSPORT = CompactionTransport()


@dataclass(frozen=True, slots=True)
class Compaction:
    command: str
    note: str
    transport: CompactionTransport


def resolve_compaction(
    runtime: "SessionRuntime", session: SessionRecord
) -> Compaction | None:
    """The session's compaction, or ``None`` when its agent or its transport
    cannot be compacted by a watch."""
    try:
        agent = runtime.registry.get(session.backend)
        transport = runtime.transport_for(session).compaction
    except KeyError:
        return None
    if transport is None or not isinstance(agent, ContextCompaction):
        return None
    return Compaction(agent.compact_command, agent.compaction_note, transport)


def transport_timing(
    runtime: "SessionRuntime", session: SessionRecord
) -> CompactionTransport:
    """The quiet and settle seconds for the session's transport."""
    try:
        return runtime.transport_for(session).compaction or DEFAULT_TRANSPORT
    except KeyError:
        return DEFAULT_TRANSPORT
