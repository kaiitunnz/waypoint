"""Transcript byte sources for the claude_tty tailer.

A byte source abstracts *where* a Claude JSONL transcript lives so the tailer's
cursor / partial-record logic stays storage-independent. A local session reads
the file directly off the shared ``~/.claude/projects`` tree; a session on an
SSH launch target reads it over the existing ``RemoteTranscriptFilesystem``
seam — discovering the file by the Claude thread-artifact glob (never by
encoding a possibly non-canonical remote cwd) and reading bounded byte ranges.

Claude renames a transcript into another project folder when the session's
working folder changes (a worktree, ``/cd``). When the file at the last known
path is missing or replaced, a source finds it again by thread id. A moved file
keeps its identity, so the tailer's offset stays valid.

Every ``read_from`` returns a :class:`TranscriptRead`. ``observed=False`` means "nothing
actionable this tick" — a pre-first-turn missing file, an unresolved remote
glob, a throttled poll, or a transport error backing off; the tailer does
nothing (no offset advance, no discontinuity, no status change). ``observed=
True`` (even with empty ``data``) means the tailer has a valid file observation
and may parse and run its truncation checks. A read **never raises**: a
background tailer loop treats a raised exception as fatal, so all remote failure
modes degrade to an unobserved read that retries with backoff. The one lookup
that raises is ``copy_boundary``, with ``TranscriptUnavailableError`` for a host
that could not be asked; the tailer retries it.

A source also reads the files around the transcript, off the tail loop's cursor:
the transcript, its subagents' transcripts, and any file by path (the plan
file). A read that fails gives ``None``; an empty list means nothing there.
"""

import json
import logging
import os
import posixpath
import stat
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from waypoint.backends import transcript_fs_remote_script as host_fs
from waypoint.backends.claude_code.session_folder import launch_folder
from waypoint.backends.claude_code.thread_copies import (
    CopyCandidate,
    CopyLookup,
    ThreadLineage,
    copy_candidates_from,
    thread_lineage_from,
)
from waypoint.backends.claude_code.threads import (
    UUID_RE,
    claude_projects_root,
    claude_sessions_root,
    encode_project_dir,
    local_claude_thread_artifacts,
)
from waypoint.backends.transcript_fs_remote import (
    RemoteFolder,
    RemoteMissing,
    RemoteRead,
    RemoteStat,
    RemoteTranscriptFilesystem,
)
from waypoint.backends.transcript_fs_remote_script import (
    copy_boundary,
    find_clear_successors,
    find_copy_successors,
    thread_lineage,
)
from waypoint.launch_targets import SshLaunchTargetConfig

if TYPE_CHECKING:
    from waypoint.runtime import SessionRuntime

log = logging.getLogger("waypoint.backends.claude_tty")

_STEADY_INTERVAL = 1.0  # seconds between remote reads at steady state
_MAX_BACKOFF = 10.0  # cap on the exponential error backoff
READ_LIMIT = 256 * 1024  # max bytes fetched per read
# Seconds before a local search that found nothing is first repeated.
_SEARCH_BACKOFF = 1.0
# Cap on that wait, which doubles.
_MAX_SEARCH_BACKOFF = 10.0
# Where under ``<transcript stem>/subagents/`` the agents' files sit; a
# workflow's agents are one folder further down.
_SUBAGENT_FOLDERS = ("", "workflows/*/")
# The most of a subagent's meta file read; it is one small JSON object.
_META_LIMIT = 64 * 1024


def _single(ids: list[str]) -> str | None:
    # Several successors of one thread are ambiguous; follow none.
    return ids[0] if len(ids) == 1 else None


def _pick_moved[T](
    candidates: list[T],
    identity: tuple[int, int] | None,
    identity_of: Callable[[T], tuple[int, int] | None],
) -> T | None:
    """The candidate holding the transcript last read: the only one there is,
    else the one with its file identity."""
    if len(candidates) == 1:
        return candidates[0]
    if identity is None:
        return None
    return next((c for c in candidates if identity_of(c) == identity), None)


def _stat(path: Path) -> os.stat_result | None:
    try:
        return path.stat()
    except OSError:
        return None


def _stat_identity(st: os.stat_result) -> tuple[int, int]:
    return (st.st_dev, st.st_ino)


def _path_identity(path: Path) -> tuple[int, int] | None:
    st = _stat(path)
    return None if st is None else _stat_identity(st)


def resolve_remote_config_root(
    config_dir: str | None, cwd: str, fs: RemoteTranscriptFilesystem
) -> str:
    """Resolve the remote ``CLAUDE_CONFIG_DIR`` root for a session.

    ``None`` defaults to ``~/.claude``; an absolute or ``~``-anchored value is
    used verbatim; a relative value resolves against the session's remote cwd
    (not Waypoint's cwd or the SSH login dir).
    """
    if config_dir is None:
        return "~/.claude"
    if config_dir.startswith("/") or config_dir.startswith("~"):
        return config_dir
    base = fs.expanduser(cwd) if cwd.startswith("~") else cwd
    return posixpath.join(base, config_dir)


def transcript_path(cwd: str, session_uuid: str, config_dir: str | None = None) -> Path:
    """Return the Claude TUI's JSONL transcript path for a local session.

    Resolves the store root and the encoded project-dir name through the same
    helpers thread discovery uses, so the tailed path matches where the CLI
    actually writes — including for cwds with non-slash special characters
    (hidden dirs, worktrees). ``config_dir`` is the session's
    ``CLAUDE_CONFIG_DIR`` (e.g. an account profile's); pass it or the path
    resolves under the default ``~/.claude`` and the tailer reads the wrong
    file for a profile-scoped session — the session then never leaves
    ``running`` because no transcript records reach the normalizer.
    """
    return (
        claude_projects_root(config_dir)
        / encode_project_dir(cwd)
        / f"{session_uuid}.jsonl"
    )


def find_local_transcript(
    cwd: str, thread_id: str, config_dir: str | None
) -> Path | None:
    """The transcript where ``cwd`` puts it, else the only one named after
    ``thread_id`` in any project folder."""
    path = transcript_path(cwd, thread_id, config_dir)
    if _stat(path) is not None:
        return path
    candidates = local_claude_thread_artifacts(thread_id, config_dir)
    if len(candidates) > 1:
        log.warning(
            "multiple transcripts matched one thread", extra={"thread_id": thread_id}
        )
        return None
    return candidates[0] if candidates else None


class TranscriptRead:
    """The result of one poll of a transcript byte source.

    ``size`` and ``identity`` (``(device, inode)``) describe the file at read
    time so the tailer can detect a truncation (size drops below its cursor) or
    a replacement (identity changes) without re-reading the whole file.
    """

    __slots__ = ("observed", "data", "size", "identity")

    def __init__(
        self,
        *,
        observed: bool = False,
        data: bytes = b"",
        size: int | None = None,
        identity: tuple[int, int] | None = None,
    ) -> None:
        self.observed = observed
        self.data = data
        self.size = size
        self.identity = identity


@dataclass(frozen=True)
class Tail:
    """The end of a file. ``truncated`` says earlier bytes were left out."""

    data: bytes
    truncated: bool = False


@dataclass(frozen=True)
class FileChunk:
    """Bytes read from an offset, with the file's size and ``(device, inode)``."""

    data: bytes
    size: int
    identity: tuple[int, int]


@dataclass(frozen=True)
class SubagentTranscript:
    path: str
    agent_type: str | None
    name: str | None
    finished: bool = False
    # The transcript's size and modification time when it was listed.
    version: tuple[int, int] = (0, 0)


def _subagent(path: str, meta: bytes, version: tuple[int, int]) -> SubagentTranscript:
    try:
        fields = json.loads(meta)
    except ValueError:
        fields = None
    if not isinstance(fields, dict):
        fields = {}
    agent_type, name = fields.get("agentType"), fields.get("name")
    return SubagentTranscript(
        path=path,
        agent_type=agent_type if isinstance(agent_type, str) else None,
        name=name if isinstance(name, str) else None,
        finished=fields.get("finished") is True,
        version=version,
    )


class Absent(Enum):
    """The host answered, and there is no file."""

    ABSENT = "absent"


ABSENT = Absent.ABSENT


@dataclass(frozen=True)
class FolderListing:
    """A folder's regular files as ``(name, size, mtime_ns)``, and the host's
    clock when it was listed."""

    files: list[tuple[str, int, int]]
    now: float


def _meta_path(transcript: str) -> str:
    return transcript.removesuffix(".jsonl") + ".meta.json"


class TranscriptByteSource(Protocol):
    def read_from(
        self, offset: int, *, metadata_only: bool = False, force: bool = False
    ) -> TranscriptRead:
        """Read from ``offset``, at most ``READ_LIMIT`` bytes: a full read means
        more may follow.

        ``metadata_only`` asks for size + identity without fetching the body
        (start-at-end priming). ``force`` bypasses a source's poll cadence or
        search backoff.
        """
        ...


class TranscriptTreeReader(Protocol):
    """Reads of the files around a session's transcript. None of them raise."""

    def transcript_file(self) -> str | None:
        """The path of the session's transcript, or None when it can't be
        found."""
        ...

    def list_subagents(self) -> list[SubagentTranscript] | None:
        """The transcript's subagent transcripts, or None when they can't all
        be listed."""
        ...

    def read_tail(self, path: str, limit: int) -> Tail | None:
        """The last ``limit`` bytes of a file on the session's host, or None
        when it can't be read."""
        ...

    def file_size(self, path: str) -> int | None:
        """The size of a file on the session's host, or None when it can't be
        asked."""
        ...

    def read_range(self, path: str, offset: int, limit: int) -> FileChunk | None:
        """Up to ``limit`` bytes of a file from ``offset``, or None when it
        can't be read."""
        ...

    def home_dir(self) -> str | None:
        """The home directory on the session's host, or None when it can't be
        asked."""
        ...

    def list_folder(self, path: str) -> FolderListing | None:
        """A folder's files, empty when there is no folder, or None when it
        can't be asked."""
        ...

    def read_whole(self, path: str, limit: int) -> bytes | Absent | None:
        """A whole file's bytes; ``ABSENT`` when there is none; None when it
        can't be read, is not a regular file or is longer than ``limit``."""
        ...

    def remove_files(self, paths: Sequence[str]) -> None:
        """Remove the files that are there. Blocking."""
        ...


class TailedTranscript(TranscriptByteSource, TranscriptTreeReader, Protocol):
    """What a tailer reads: the transcript by offset, and the files around it."""


class ClaudeTranscriptSource(TailedTranscript, CopyLookup, Protocol):
    def find_clear_successor(
        self, parent_thread_id: str, max_age_seconds: float
    ) -> str | None:
        """The thread id of the transcript a ``/clear`` on ``parent_thread_id``
        started, if one was written within ``max_age_seconds``. Never raises."""
        ...

    def copy_boundary(self) -> int | None:
        """Where this transcript's own records start, when it is a copy: the offset
        just past its first lineage record. ``None`` while it is not written.
        Raises ``TranscriptUnavailableError`` when the host could not be asked."""
        ...


class LocalTranscriptByteSource:
    """Reads a transcript straight off the local filesystem."""

    def __init__(self, cwd: str, thread_id: str, config_dir: str | None) -> None:
        self._path = transcript_path(cwd, thread_id, config_dir)
        self._cwd = cwd
        self._thread_id = thread_id
        self._config_dir = config_dir
        self._identity: tuple[int, int] | None = None  # of the file last read
        # Monotonic time before which a miss does not search again.
        self._next_search_at = 0.0
        # Backoff after an empty search, which scans every project folder.
        self._search_delay = 0.0
        # The (mtime_ns, size) of the registry file last read.
        self._registry_key: tuple[int, int] | None = None
        # The thread that file named.
        self._registry_thread: str | None = None

    def read_from(
        self, offset: int, *, metadata_only: bool = False, force: bool = False
    ) -> TranscriptRead:
        st = self._locate(force)
        if st is None:
            # Missing before the first turn (or a transient stat error): keep
            # polling without disturbing the cursor.
            return TranscriptRead(observed=False)
        if metadata_only:
            self._identity = _stat_identity(st)
            return TranscriptRead(
                observed=True, size=st.st_size, identity=self._identity
            )
        try:
            with self._path.open("rb") as fh:
                opened = os.fstat(fh.fileno())
                if (identity := _stat_identity(opened)) != _stat_identity(st):
                    # Renamed and reused since the stat: locate it again.
                    return TranscriptRead(observed=False)
                fh.seek(offset)
                data = fh.read(READ_LIMIT)
        except OSError:
            return TranscriptRead(observed=False)
        self._identity = identity
        return TranscriptRead(
            observed=True, data=data, size=opened.st_size, identity=identity
        )

    def transcript_file(self) -> str | None:
        # Its own search: the tail loop's backoff may still be waiting.
        if _stat(self._path) is not None:
            return str(self._path)
        try:
            found = find_local_transcript(self._cwd, self._thread_id, self._config_dir)
        except OSError:
            return None
        return None if found is None else str(found)

    def list_subagents(self) -> list[SubagentTranscript] | None:
        root = self._path.with_suffix("") / "subagents"
        found = []
        try:
            for folder in _SUBAGENT_FOLDERS:
                for path in sorted(root.glob(f"{folder}agent-*.jsonl")):
                    st = path.stat()
                    try:
                        meta = Path(_meta_path(str(path))).read_bytes()
                    except FileNotFoundError:
                        meta = b""
                    version = (st.st_size, st.st_mtime_ns)
                    found.append(_subagent(str(path), meta, version))
        except OSError:
            return None
        return found

    def home_dir(self) -> str | None:
        try:
            return str(Path.home())
        except RuntimeError:
            return None

    def file_size(self, path: str) -> int | None:
        try:
            return Path(path).expanduser().stat().st_size
        except (OSError, RuntimeError):
            return None

    def read_tail(self, path: str, limit: int) -> Tail | None:
        try:
            with Path(path).expanduser().open("rb") as fh:
                start = max(0, os.fstat(fh.fileno()).st_size - limit)
                fh.seek(start)
                return Tail(fh.read(limit), truncated=start > 0)
        except (OSError, RuntimeError):
            return None

    def read_range(self, path: str, offset: int, limit: int) -> FileChunk | None:
        try:
            with Path(path).expanduser().open("rb") as fh:
                st = os.fstat(fh.fileno())
                fh.seek(offset)
                return FileChunk(fh.read(limit), st.st_size, _stat_identity(st))
        except (OSError, RuntimeError):
            return None

    def list_folder(self, path: str) -> FolderListing | None:
        try:
            files = host_fs.list_folder(os.path.expanduser(path))
        except OSError:
            return None
        return FolderListing(files or [], time.time())

    def read_whole(self, path: str, limit: int) -> bytes | Absent | None:
        target = os.path.expanduser(path)
        try:
            # Looked at first: opening a pipe or a device can block for good.
            st = os.stat(target)
            if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
                return None
            with open(target, "rb") as fh:
                data = fh.read(limit + 1)
        except FileNotFoundError:
            return ABSENT
        except OSError:
            return None
        return data if len(data) <= limit else None

    def remove_files(self, paths: Sequence[str]) -> None:
        try:
            host_fs.remove_files([os.path.expanduser(path) for path in paths])
        except OSError:
            log.warning("could not remove files", exc_info=True)

    def _locate(self, force: bool) -> os.stat_result | None:
        """Stat the transcript, searching for it when the known path lost it.

        A different file at that path is returned when the transcript last read
        is nowhere else, for the tailer to treat as a replacement.
        """
        st = _stat(self._path)
        replaced = st is not None and self._identity not in (None, _stat_identity(st))
        if st is not None and not replaced:
            self._next_search_at = self._search_delay = 0.0
            return st
        if not (replaced or force or time.monotonic() >= self._next_search_at):
            return None
        if (moved := self._search()) is None:
            self._search_delay = min(
                max(self._search_delay * 2, _SEARCH_BACKOFF), _MAX_SEARCH_BACKOFF
            )
            self._next_search_at = time.monotonic() + self._search_delay
            return st
        self._path = moved
        return _stat(moved)

    def _search(self) -> Path | None:
        try:
            if self._identity is None:
                return find_local_transcript(
                    self._cwd, self._thread_id, self._config_dir
                )
            candidates = local_claude_thread_artifacts(
                self._thread_id, self._config_dir
            )
        except OSError:
            return None
        return _pick_moved(candidates, self._identity, _path_identity)

    def find_clear_successor(
        self, parent_thread_id: str, max_age_seconds: float
    ) -> str | None:
        # Every project folder: the session may have changed folder since the
        # parent transcript's path was derived.
        return _single(
            find_clear_successors(
                str(claude_projects_root(self._config_dir)),
                "*/*.jsonl",
                parent_thread_id,
                max_age_seconds,
            )
        )

    def thread_lineage(self, thread_id: str) -> ThreadLineage | None:
        return thread_lineage_from(
            thread_lineage(
                str(claude_projects_root(self._config_dir)), "*/*.jsonl", thread_id
            )
        )

    def find_copy_successors(self, parent_thread_id: str) -> list[CopyCandidate]:
        return copy_candidates_from(
            find_copy_successors(
                str(claude_projects_root(self._config_dir)),
                "*/*.jsonl",
                parent_thread_id,
            )
        )

    def copy_boundary(self) -> int | None:
        if self._locate(True) is None:
            return None
        return copy_boundary(str(self._path), self._thread_id)

    def live_thread_id(self, pid: int, pane: str | None) -> str | None:
        # One stat per call; the file is read only when it changed.
        path = claude_sessions_root(self._config_dir) / f"{pid}.json"
        st = _stat(path)
        if st is None:
            self._registry_key = self._registry_thread = None
            return None
        key = (st.st_mtime_ns, st.st_size)
        if key != self._registry_key:
            try:
                record = json.loads(path.read_bytes())
            except (OSError, ValueError):
                return None
            if not isinstance(record, dict):
                record = {}
            thread = record.get("sessionId")
            where = record.get("tmux")
            # The file says which tmux pane the process runs in: another pane's,
            # or none, means the pid was reused.
            if pane and not (isinstance(where, str) and where.endswith(f".{pane}")):
                thread = None
            self._registry_key = key
            self._registry_thread = thread if isinstance(thread, str) else None
        return self._registry_thread


class RemoteClaudeTranscriptByteSource:
    """Reads a remote Claude transcript over the SSH filesystem seam.

    Discovers the transcript by the Claude thread-artifact glob
    (``projects/*/<uuid>.jsonl``) under the session's config-dir root, then
    services each poll with a bounded ``read_range``, globbing again only when
    the file at the path is missing or changes. Throttles to a
    steady-state cadence and backs off exponentially on error; the tailer loop
    keeps ticking for its own pane/dialog work while this source no-ops between
    reads, so SSH stays to roughly one request per second per active tailer.
    """

    def __init__(
        self,
        runtime: "SessionRuntime",
        session_id: str,
        thread_id: str,
        launch_target: SshLaunchTargetConfig,
        config_dir: str | None,
    ) -> None:
        self._runtime = runtime
        self._session_id = session_id
        self._thread_id = thread_id
        self._fs = RemoteTranscriptFilesystem(launch_target)
        self._launch_target_id = launch_target.id
        self._config_dir = config_dir
        self._path: str | None = None
        self._identity: tuple[int, int] | None = None
        self._config_root: str | None = None
        self._home: str | None = None
        # Each subagent meta file's bytes, with the size and modification time
        # they were read at. A resumed agent's meta is rewritten.
        self._metas: dict[str, tuple[tuple[int, int], bytes]] = {}
        self._next_read_at = 0.0  # monotonic deadline; 0 = read immediately
        self._backoff = _STEADY_INTERVAL
        self._warned: set[str] = set()

    def read_from(
        self, offset: int, *, metadata_only: bool = False, force: bool = False
    ) -> TranscriptRead:
        if not force and time.monotonic() < self._next_read_at:
            return TranscriptRead(observed=False)
        try:
            return self._read(offset, metadata_only)
        except Exception:
            # A raised remote/transport error must never kill the tailer loop
            # (RFC req 8). ``expanduser`` on a relative config dir can raise;
            # everything degrades to an unobserved read with error backoff.
            self._schedule(error=True)
            self._warn_once("read-error", "remote transcript read failed")
            return TranscriptRead(observed=False)

    def find_clear_successor(
        self, parent_thread_id: str, max_age_seconds: float
    ) -> str | None:
        # A ``/clear`` before the first turn names a parent never written, so
        # there is no parent file to find the project dir from: scan them all.
        try:
            root = self._resolved_config_root()
        except Exception:
            self._warn_once("clear-lookup", "remote /clear successor lookup failed")
            return None
        if root is None:
            return None
        return _single(
            self._fs.find_clear_successors(
                root, "projects/*/*.jsonl", parent_thread_id, max_age_seconds
            )
        )

    def find_copy_successors(self, parent_thread_id: str) -> list[CopyCandidate]:
        try:
            root = self._resolved_config_root()
        except Exception:
            self._warn_once("copy", "remote copy lookup failed")
            return []
        if root is None:
            return []
        return copy_candidates_from(
            self._fs.find_copy_successors(root, "projects/*/*.jsonl", parent_thread_id)
        )

    def copy_boundary(self) -> int | None:
        if (path := self.transcript_file()) is None:
            return None
        return self._fs.copy_boundary(path, self._thread_id)

    def transcript_file(self) -> str | None:
        if self._path is not None:
            return self._path
        try:
            return self._resolve()
        except Exception:
            self._warn_once("read-error", "remote transcript read failed")
            return None

    def list_subagents(self) -> list[SubagentTranscript] | None:
        if (path := self.transcript_file()) is None:
            return None
        root = path.removesuffix(".jsonl") + "/subagents"
        found = []
        try:
            for folder in _SUBAGENT_FOLDERS:
                # Transcripts and their metas in one listing.
                if (files := self._fs.glob_stat(root, f"{folder}agent-*")) is None:
                    return None
                stats = {file.path: file for file in files}
                for file in files:
                    if not file.path.endswith(".jsonl"):
                        continue
                    meta = self._meta(stats.get(_meta_path(file.path)))
                    if meta is None:
                        return None
                    version = (file.size, file.mtime_ns)
                    found.append(_subagent(file.path, meta, version))
        except Exception:
            self._warn_once("subagents", "remote subagent listing failed")
            return None
        return found

    def _meta(self, listed: RemoteStat | None) -> bytes | None:
        """A meta file's bytes, read again only when its listing changed; empty
        when there is none, None when it can't be read."""
        if listed is None:
            return b""
        version = (listed.size, listed.mtime_ns)
        cached = self._metas.get(listed.path)
        if cached is not None and cached[0] == version:
            return cached[1]
        if (read := self._fs.read_range(listed.path, 0, _META_LIMIT)) is None:
            return None
        data = read.data if isinstance(read, RemoteRead) else b""
        self._metas[listed.path] = (version, data)
        return data

    def home_dir(self) -> str | None:
        if self._home is None:
            try:
                self._home = self._fs.expanduser("~")
            except Exception:
                self._warn_once("home", "remote home lookup failed")
        return self._home

    def file_size(self, path: str) -> int | None:
        chunk = self.read_range(path, 0, 0)
        return None if chunk is None else chunk.size

    def read_tail(self, path: str, limit: int) -> Tail | None:
        # Sized first, so a long file's head is not downloaded to be dropped.
        if (size := self.file_size(path)) is None:
            return None
        start = max(0, size - limit)
        if (chunk := self.read_range(path, start, limit)) is None:
            return None
        return Tail(chunk.data, truncated=start > 0)

    def read_range(self, path: str, offset: int, limit: int) -> FileChunk | None:
        try:
            read = self._fs.read_range(path, offset, limit)
        except Exception:
            self._warn_once("tail", "remote file read failed")
            return None
        if not isinstance(read, RemoteRead):
            return None
        return FileChunk(read.data, read.size, read.identity)

    def list_folder(self, path: str) -> FolderListing | None:
        try:
            folder = self._fs.list_folder(path)
        except Exception:
            self._warn_once("folder", "remote folder listing failed")
            return None
        if isinstance(folder, RemoteMissing):
            return FolderListing([], time.time())
        if not isinstance(folder, RemoteFolder):
            return None
        return FolderListing(
            [(file.path, file.size, file.mtime_ns) for file in folder.files],
            folder.now,
        )

    def read_whole(self, path: str, limit: int) -> bytes | Absent | None:
        try:
            read = self._fs.read_range(path, 0, limit + 1)
        except Exception:
            self._warn_once("tail", "remote file read failed")
            return None
        if isinstance(read, RemoteMissing):
            return ABSENT
        if not isinstance(read, RemoteRead) or read.size > limit:
            return None
        return read.data if len(read.data) <= limit else None

    def remove_files(self, paths: Sequence[str]) -> None:
        if not paths:
            return
        try:
            self._fs.remove_files(list(paths))
        except Exception:
            self._warn_once("remove", "remote file removal failed")

    def _read(self, offset: int, metadata_only: bool) -> TranscriptRead:
        if self._path is None:
            resolved = self._resolve()
            if resolved is None:
                # A clean glob miss is expected until Claude writes after the
                # first turn: keep the steady cadence rather than backing off.
                self._schedule(error=False)
                return TranscriptRead(observed=False)
            self._path = resolved
        limit = 0 if metadata_only else READ_LIMIT
        read = self._fs.read_range(self._path, offset, limit)
        replaced = isinstance(read, RemoteRead) and self._identity not in (
            None,
            read.identity,
        )
        if replaced or isinstance(read, RemoteMissing):
            moved = self._resolve()
            if moved is not None and moved != self._path:
                self._path = moved
                read = self._fs.read_range(moved, offset, limit)
        if not isinstance(read, RemoteRead):
            self._schedule(error=True)
            self._warn_once("read-error", "remote transcript read failed")
            return TranscriptRead(observed=False)
        self._schedule(error=False)
        self._identity = read.identity
        return TranscriptRead(
            observed=True, data=read.data, size=read.size, identity=self._identity
        )

    def _resolve(self) -> str | None:
        if not UUID_RE.match(self._thread_id):
            return None
        if (config_root := self._resolved_config_root()) is None:
            return None
        matches = self._fs.glob(config_root, f"projects/*/{self._thread_id}.jsonl")
        if not matches:
            return None
        found = _pick_moved(matches, self._identity, self._remote_identity)
        if found is None:
            # A UUID is unique under projects/; more than one match is
            # ambiguous — refuse to pick rather than tail an arbitrary file.
            self._warn_once("multi-match", "multiple transcripts matched one thread")
        return found

    def _remote_identity(self, path: str) -> tuple[int, int] | None:
        read = self._fs.read_range(path, 0, 0)
        return read.identity if isinstance(read, RemoteRead) else None

    def _resolved_config_root(self) -> str | None:
        if self._config_root is None:
            session = self._runtime.storage.get_session(self._session_id)
            if session is None:
                return None
            self._config_root = resolve_remote_config_root(
                self._config_dir, launch_folder(session), self._fs
            )
        return self._config_root

    def _schedule(self, *, error: bool) -> None:
        self._backoff = (
            min(self._backoff * 2, _MAX_BACKOFF) if error else _STEADY_INTERVAL
        )
        self._next_read_at = time.monotonic() + self._backoff

    def _warn_once(self, category: str, message: str) -> None:
        if category in self._warned:
            return
        self._warned.add(category)
        log.warning(
            message,
            extra={
                "session_id": self._session_id,
                "launch_target_id": self._launch_target_id,
                "category": category,
                "retry_delay": round(self._backoff, 1),
            },
        )
