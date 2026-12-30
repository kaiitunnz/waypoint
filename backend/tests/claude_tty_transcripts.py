"""Fake Claude transcripts, main and subagent, on disk for claude_tty tests."""

import json
import os
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

from waypoint.backends.claude_tty.byte_source import (
    Absent,
    FileChunk,
    FileStamp,
    FolderListing,
    LocalTranscriptByteSource,
    SubagentTranscript,
    TranscriptRead,
    transcript_path,
)
from waypoint.backends.claude_tty.pending_calls import PendingCall, TranscriptCalls
from waypoint.backends.claude_tty.plugin import ClaudeTtyPlugin
from waypoint.launch_targets import SshLaunchTargetConfig

FIXTURES = Path(__file__).parent / "fixtures" / "claude_tty_pane"
THREAD = "0f8fad5b-d9cb-469f-a165-70867728950e"
CWD = "/tmp/probe/repo"
# The calls ``approval_subagent_bash_decoy.txt`` and ``approval_fetch_subagent.txt``
# show.
SUBAGENT_COMMAND = "mkdir -p sub_probe_dir_xyz && echo from-subagent"
FETCH_INPUT = {
    "url": "https://example.com/",
    "prompt": "What is the exact text of the page's <title> (or the main heading if "
    "no title is present)? Report only the title text.",
}
# Approvals captured from Claude Code 2.1.345, 120 columns wide unless the name says
# narrow: (fixture, tool, target, the row declining).
APPROVALS_2_1_345 = [
    ("approval_bash_2_1_345.txt", "Bash", "mkdir /tmp/probe/repo/probe_subdir", 4),
    ("approval_bash_narrow_2_1_345.txt", "Bash", "touch narrow1", 4),
    ("approval_bash_narrowest_2_1_345.txt", "Bash", "touch narrow3", 4),
    ("approval_with_queued_2_1_345.txt", "Bash", "mkdir /tmp/probe/repo/qd2", 4),
    ("approval_write_2_1_345.txt", "Write", "probe_out.txt", 3),
    ("approval_edit_2_1_345.txt", "Edit", "edit_me.txt", 3),
    ("approval_fetch_subagent_2_1_345.txt", "WebFetch", None, 3),
]


def use(
    tool_use_id: str,
    name: str,
    tool_input: dict[str, Any],
    msg: str = "msg-1",
    at: datetime | None = None,
) -> dict[str, Any]:
    return {
        **({"timestamp": at.isoformat()} if at else {}),
        "type": "assistant",
        "cwd": CWD,
        "message": {
            "id": msg,
            "content": [
                {
                    "type": "tool_use",
                    "id": tool_use_id,
                    "name": name,
                    "input": tool_input,
                }
            ],
        },
    }


def result(
    tool_use_id: str, content: str = "ok", at: datetime | None = None
) -> dict[str, Any]:
    return {
        **({"timestamp": at.isoformat()} if at else {}),
        "type": "user",
        "message": {
            "content": [
                {"type": "tool_result", "tool_use_id": tool_use_id, "content": content}
            ]
        },
    }


def prompt(text: str, **extra: Any) -> dict[str, Any]:
    return {"type": "user", "message": {"content": text}, **extra}


def jsonl(*records: dict[str, Any]) -> bytes:
    return b"".join(json.dumps(record).encode() + b"\n" for record in records)


def write_jsonl(
    path: Path, records: Sequence[dict[str, Any]], mtime: float | None = None
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(jsonl(*records))
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def derived(owner: str, *pairs: tuple[str, str]) -> dict[str, Any]:
    """The ``derived-from`` record ``owner`` writes, with ``(thread id, via)`` edges."""
    return {
        "type": "derived-from",
        "v": 1,
        "sessionId": owner,
        "sessions": [
            {"type": "claude_code_session", "id": thread, "via": via}
            for thread, via in pairs
        ],
    }


def copied_turns(parent: str, count: int = 3) -> list[dict[str, Any]]:
    """User and assistant records tagged as copied from ``parent``."""
    tag = {"sessionId": parent, "messageUuid": "m"}
    return [
        {"type": kind, "forkedFrom": tag, "message": {"content": f"{kind} {i}"}}
        for i in range(count)
        for kind in ("user", "assistant")
    ]


def copy_records(
    child: str,
    parent: str,
    *,
    ancestors: Sequence[tuple[str, str]] = (),
    prefix_bytes: int = 0,
) -> list[dict[str, Any]]:
    """What an account Copy and a terminal ``/branch`` write: the owner, the copied
    records, the lineage under the copy's own id, then its own records."""
    padding = {
        "type": "attachment",
        "forkedFrom": {"sessionId": parent},
        "blob": "x" * prefix_bytes,
    }
    return [
        {"type": "session-owner", "sessionId": child},
        {"type": "api-request-route", "sessionId": child},
        *copied_turns(parent),
        *([padding] if prefix_bytes else []),
        {"type": "atis-latch", "sessionId": child},
        derived(child, *ancestors, (parent, "branch")),
        {"type": "session-owner", "sessionId": child},
        derived(child, *ancestors, (parent, "branch"), (parent, "fork")),
        prompt("own message"),
    ]


def session_tree(tmp_path: Path) -> tuple[LocalTranscriptByteSource, Path]:
    config_dir = str(tmp_path / "config")
    main = transcript_path(CWD, THREAD, config_dir)
    main.parent.mkdir(parents=True)
    main.write_bytes(b"")
    return LocalTranscriptByteSource(CWD, THREAD, config_dir), main


def append(path: Path, *records: dict[str, Any]) -> None:
    with path.open("ab") as fh:
        fh.write(jsonl(*records))


def listed(calls: TranscriptCalls, agent: str | None = None) -> list[PendingCall]:
    """``calls``' pending calls of ``agent``, where they can all be read."""
    found = calls.candidates(agent, calls.list_subagents)
    assert found is not None
    return found


def write_request(
    path: Path,
    tool_input: dict[str, Any],
    tool: str = "Bash",
    cwd: str = CWD,
    **fields: Any,
) -> Path:
    """Write at ``path`` a request as the permission hook files it."""
    record = {
        "hook_event_name": "PermissionRequest",
        "tool_name": tool,
        "tool_input": tool_input,
        "cwd": cwd,
        **fields,
    }
    path.write_text(json.dumps(record))
    return path


def tty_runtime(sessions_dir: Path, launch_target: object = None) -> MagicMock:
    """A runtime as a claude_tty launch reads it, whose pane command is the
    arguments it would pass to ``claude``."""
    runtime = MagicMock()
    runtime.settings.sessions_dir = sessions_dir
    runtime.settings.plugin_config.return_value = None
    runtime._find_launch_target.return_value = launch_target
    runtime._command_for_backend.side_effect = lambda _, args, *a, **kw: list(args)
    return runtime


async def pane_launch(
    plugin: ClaudeTtyPlugin,
    runtime: MagicMock,
    session_id: str = "s1",
    launch_target: SshLaunchTargetConfig | None = None,
    cwd: str = "/tmp",
) -> tuple[list[str], dict[str, str]]:
    """The command of a new pane and the ``transport_state`` entries of its
    launch."""
    launch = await plugin._pane_command(runtime, session_id, [], launch_target, cwd, {})
    return launch.command, launch.state()


def write_subagent(
    main: Path,
    agent_id: str,
    agent_type: str,
    records: bytes,
    folder: str = "",
    meta: dict[str, Any] | None = None,
) -> Path:
    root = main.with_suffix("") / "subagents" / folder
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"agent-{agent_id}.jsonl"
    path.write_bytes(records)
    (root / f"agent-{agent_id}.meta.json").write_text(
        json.dumps({"agentType": agent_type, **(meta or {})})
    )
    return path


class NoTranscriptTree:
    """For a fake source whose session has no files around its transcript."""

    def transcript_file(self) -> str | None:
        return None

    def list_subagents(self) -> list[SubagentTranscript] | None:
        return None

    def file_size(self, path: str) -> int | None:
        return None

    def read_range(self, path: str, offset: int, limit: int) -> FileChunk | None:
        return None

    def home_dir(self) -> str | None:
        return None

    def list_folder(self, path: str) -> FolderListing | None:
        return None

    def file_stamp(self, path: str) -> FileStamp | None:
        return None

    def read_whole(self, path: str, limit: int) -> bytes | Absent | None:
        return None

    def remove_files(self, paths: Sequence[str]) -> None:
        return None


class FedSource(NoTranscriptTree):
    """A byte source that hands over fed bytes once, modeling a growing file."""

    def __init__(self) -> None:
        self._pending = b""
        self._size = 0

    def feed(self, data: bytes) -> None:
        self._pending += data

    def read_from(
        self, offset: int, *, metadata_only: bool = False, force: bool = False
    ) -> TranscriptRead:
        data = b"" if metadata_only else self._pending
        self._pending = b""
        self._size += len(data)
        return TranscriptRead(
            observed=True, data=data, size=self._size, identity=(1, 1)
        )
