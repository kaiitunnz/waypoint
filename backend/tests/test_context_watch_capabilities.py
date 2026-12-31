"""What a context watch knows about compacting each agent and transport."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from waypoint.context_watch.capabilities import Compaction, resolve_compaction
from waypoint.runtime import SessionRuntime
from waypoint.schemas import SessionRecord, SessionSource, SessionStatus
from waypoint.settings import Settings
from waypoint.storage import Storage
from waypoint.transports.base import CompactionTransport

# The permission rule that lets a Claude Code session run its own command.
CLAUDE_RULE = "Bash({command}:*)"


def _runtime(tmp_path: Path) -> SessionRuntime:
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    return SessionRuntime(settings, Storage(settings.database_path))


def _session(backend: str, transport: str) -> SessionRecord:
    now = datetime.now(UTC)
    return SessionRecord(
        id="s",
        backend=backend,
        source=SessionSource.MANAGED,
        transport=transport,
        title="s",
        cwd="/tmp",
        status=SessionStatus.IDLE,
        created_at=now,
        updated_at=now,
        last_event_at=now,
        raw_log_path="/tmp/raw.log",
        structured_log_path="/tmp/events.jsonl",
    )


@pytest.mark.parametrize(
    ("backend", "transport", "note", "rule", "focus", "queues", "quiet", "settle"),
    [
        (
            "claude_code",
            "claude_cli",
            "Context compacted",
            CLAUDE_RULE,
            True,
            True,
            30,
            5,
        ),
        (
            "claude_code",
            "claude_tty",
            "Context compacted",
            CLAUDE_RULE,
            True,
            True,
            30,
            5,
        ),
        (
            "claude_tty",
            "claude_tty",
            "Context compacted",
            CLAUDE_RULE,
            True,
            True,
            30,
            5,
        ),
        ("codex", "codex_app_server", "Context compacted", None, False, False, 2, 2),
        ("opencode", "opencode_http", "Session compacted", None, False, False, 5, 5),
    ],
)
def test_each_agent_and_transport_declares_how_it_compacts(
    tmp_path: Path,
    backend: str,
    transport: str,
    note: str,
    rule: str | None,
    focus: bool,
    queues: bool,
    quiet: float,
    settle: float,
) -> None:
    found = resolve_compaction(_runtime(tmp_path), _session(backend, transport))
    assert found == Compaction(
        "/compact", note, rule, focus, CompactionTransport(queues, quiet, settle)
    )


@pytest.mark.parametrize("backend", ["claude_code", "codex", "opencode"])
def test_a_tmux_wrapped_agent_cannot_be_compacted(tmp_path: Path, backend: str) -> None:
    assert resolve_compaction(_runtime(tmp_path), _session(backend, "tmux")) is None
