"""Remote (SSH) implementation of the TranscriptFilesystem seam.

``RemoteTranscriptFilesystem`` drives the exact same
:mod:`waypoint.backends.transcripts` policy code as the local implementation,
substituting SSH round-trips (over the existing ControlMaster — see
``launch_targets.SshLaunchTargetConfig``/``ssh_master.py``) for local
``pathlib``/``shutil`` calls. One vendored, stdlib-only helper script
(:mod:`waypoint.backends.transcript_fs_remote_script`, piped to ``python3 -``)
implements every operation, so there is one remote command surface to reason
about instead of a bespoke ``ssh`` invocation per op.

Fail-before-destroy: read-only queries (``exists``/``is_dir``/``is_symlink``/
``listdir``/``glob``/``find_clear_successors``/
``find_copy_successors``) degrade to a "not found" answer when the round-trip
itself fails (timeout, dropped connection, bad output) rather than raising —
the worst outcome is a wrong turn that itself degrades to a clean,
non-destructive
:class:`~waypoint.backends.transcripts.TranscriptUnavailableError` further down
the policy (a stale symlink target compares unequal, a copy finds no source, a
final re-check reports the thread still unavailable). ``matches``, ``glob_artifacts`` and
``size`` raise that error instead: a switch that took "cannot tell" for "not
there" would use or copy over an older thread. ``copy_boundary`` raises it too:
its caller waits for a copy that is not written yet, and must not wait for a
host that could not be asked. Mutating ops
(``mkdir``/``chmod``/``rmdir``/``symlink``/``copy_file``/``readlink``/
``remove_files``/``replace_tree``/``remove_tree``) instead raise immediately on
any failure — remote or transport — since there is no safe default for "did the
write happen".

``shared_transcript_dir`` remote-locality is validated implicitly, not with a
dedicated check: ``ensure_symlink_shared`` always calls ``fs.mkdir`` on it
first, so a dangling or unreachable shared dir (wrong host, bad permissions,
a path that only makes sense on the machine running waypoint) surfaces as a
loud ``TranscriptUnavailableError`` from that remote ``mkdir`` before any
symlink or copy is attempted — mirroring how the local implementation never
special-cases this either.
"""

import base64
import binascii
import importlib.resources
import json
import logging
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, NamedTuple

from waypoint.backends.transcript_fs import LocalTranscriptFilesystem
from waypoint.backends.transcript_fs_remote_script import TranscriptFormatError
from waypoint.backends.transcripts import TranscriptUnavailableError
from waypoint.launch_targets import SshLaunchTargetConfig
from waypoint.schemas import SessionRecord

_LINES_FIRST_BYTES = 64 * 1024
_LINES_CHUNK_BYTES = 4 * 1024 * 1024
log = logging.getLogger("waypoint.backends.transcript_fs_remote")

SENTINEL = "__WP_FS_BEGIN__"
DEFAULT_TIMEOUT_SECONDS = 20.0
# The share of a call's time limit in which the host may still replace a file. Its
# clock starts after the call's, and it runs on once the call has given up.
_REPLACE_WITHIN = 0.8


@dataclass(frozen=True)
class RemoteRead:
    """One bounded read of a remote file: bytes plus size and stable identity.

    ``size`` is the file's length at read time and ``(device, inode)`` its
    identity, so a caller polling by offset can detect truncation (size drops
    below its cursor) or replacement (identity changes) without downloading the
    whole file.
    """

    data: bytes
    size: int
    device: int
    inode: int
    mtime_ns: int

    @property
    def identity(self) -> tuple[int, int]:
        return (self.device, self.inode)


@dataclass(frozen=True)
class RemoteMissing:
    """The host answered, and there is no file at the path."""


@dataclass(frozen=True)
class RemoteStat:
    """A file's size and modification time at the time it was listed."""

    path: str
    size: int
    mtime_ns: int


class FileEntry(NamedTuple):
    """A regular file in a listed folder."""

    name: str
    size: int
    mtime_ns: int


@dataclass(frozen=True)
class FolderListing:
    """A folder's files and the host's clock when it was listed."""

    files: list[FileEntry]
    # Seconds since the epoch, by the host.
    now: float


_SCRIPT_BYTES: bytes | None = None


def _script_bytes() -> bytes:
    global _SCRIPT_BYTES
    if _SCRIPT_BYTES is None:
        _SCRIPT_BYTES = (
            importlib.resources.files("waypoint.backends")
            .joinpath("transcript_fs_remote_script.py")
            .read_bytes()
        )
    return _SCRIPT_BYTES


class RemoteTranscriptFilesystem:
    """Drives :mod:`transcript_fs_remote_script` over ``launch_target``."""

    def __init__(
        self,
        launch_target: SshLaunchTargetConfig,
        *,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._launch_target = launch_target
        self._timeout = timeout_seconds

    # -- query ops: degrade to a safe "not found" answer on transport failure

    def exists(self, path: str) -> bool:
        return bool(self._run("exists", path).get("exists", False))

    def is_dir(self, path: str) -> bool:
        return bool(self.probe_dir(path))

    def probe_dir(self, path: str) -> bool | None:
        """``is_dir``, or ``None`` when the host could not be asked."""
        result = self._run("is_dir", path)
        return None if "error" in result else bool(result.get("is_dir"))

    def is_symlink(self, path: str) -> bool:
        return bool(self._run("is_symlink", path).get("is_symlink", False))

    def listdir(self, path: str) -> list[str]:
        entries = self._run("listdir", path).get("entries", [])
        return entries if isinstance(entries, list) else []

    def glob(self, root: str, pattern: str) -> list[str]:
        paths = self._run("glob", root, pattern).get("paths", [])
        return paths if isinstance(paths, list) else []

    def glob_stat(self, root: str, pattern: str) -> list[RemoteStat] | None:
        """The files ``pattern`` matches with their size and modification time,
        or ``None`` when the host could not be asked."""
        files = self._run("glob_stat", root, pattern).get("files")
        if not isinstance(files, list):
            return None
        found = []
        for entry in files:
            match entry:
                case [str(path), int(size), int(mtime_ns)]:
                    found.append(RemoteStat(path, size, mtime_ns))
                case _:
                    return None
        return found

    def matches(self, root: str, pattern: str) -> list[str]:
        result = self._run("glob", root, pattern)
        if not isinstance(paths := result.get("paths"), list):
            raise TranscriptUnavailableError(
                f"cannot look for the transcript: {result.get('error', 'no answer')}"
            )
        return paths

    def glob_artifacts(
        self, session: SessionRecord, plugin: Any, config_dir: str
    ) -> list[str]:
        pattern = plugin.native_thread_artifact_glob(session)
        if pattern is None:
            return []
        return self.matches(config_dir, pattern)

    def find_clear_successors(
        self, root: str, pattern: str, parent_id: str, max_age_seconds: float
    ) -> list[str]:
        result = self._run(
            "find_clear_successors", root, pattern, parent_id, str(max_age_seconds)
        )
        ids = result.get("ids", [])
        if not isinstance(ids, list):
            return []
        return [item for item in ids if isinstance(item, str)]

    def find_copy_successors(
        self, root: str, pattern: str, parent_id: str
    ) -> list[Any]:
        copies = self._run("find_copy_successors", root, pattern, parent_id).get(
            "copies"
        )
        return copies if isinstance(copies, list) else []

    def copy_boundary(self, path: str, thread_id: str) -> int | None:
        """Where the copy ``thread_id``'s own records start, or ``None`` while it
        has written none. Raises ``TranscriptUnavailableError`` when the host could
        not be asked."""
        result = self._run("copy_boundary", path, thread_id)
        if "error" in result:
            raise TranscriptUnavailableError(
                f"remote copy boundary lookup failed: {result['error']}"
            )
        offset = result.get("offset")
        return offset if isinstance(offset, int) else None

    def last_compaction(self, path: str) -> str | None:
        """The timestamp of the transcript's last compaction, or ``None`` without
        one. Raises ``TranscriptUnavailableError`` when the host could not be
        asked."""
        result = self._run("last_compaction", path)
        if "error" in result:
            raise TranscriptUnavailableError(
                f"remote compaction lookup failed: {result['error']}"
            )
        stamp = result.get("compaction")
        return stamp if isinstance(stamp, str) else None

    def last_compacted(
        self, path: str, limit: int | None = None
    ) -> dict[str, Any] | None:
        """What the last ``compacted`` record of a Codex rollout, or of its first
        ``limit`` bytes, holds, or ``None`` without one. Raises
        ``TranscriptUnavailableError`` when the host could not be asked."""
        bound = [] if limit is None else [str(limit)]
        result = self._run("last_compacted", path, *bound)
        if "error" in result:
            raise TranscriptUnavailableError(
                f"remote compaction lookup failed: {result['error']}"
            )
        payload = result.get("payload")
        return payload if isinstance(payload, dict) else None

    def read_range(
        self, path: str, offset: int, limit: int
    ) -> RemoteRead | RemoteMissing | None:
        """Read up to ``limit`` bytes of ``path`` starting at ``offset``.

        Read-only and never raises. A missing file is ``RemoteMissing``; any
        failure — transport, malformed payload, undecodable base64 — degrades
        to ``None`` (an unavailable read). A live
        transcript tailer polls this on a background loop, so a raised exception
        would kill the loop; ``None`` lets it retry with backoff instead. The
        decoded payload is capped to ``limit`` defensively.
        """
        result = self._run("read_range", path, str(offset), str(limit))
        if result.get("missing"):
            return RemoteMissing()
        if "error" in result:
            return None
        size = result.get("size")
        device = result.get("device")
        inode = result.get("inode")
        mtime_ns = result.get("mtime_ns")
        data_b64 = result.get("data_b64")
        if (
            not isinstance(size, int)
            or not isinstance(device, int)
            or not isinstance(inode, int)
            or not isinstance(mtime_ns, int)
            or not isinstance(data_b64, str)
        ):
            return None
        try:
            data = base64.b64decode(data_b64, validate=True)
        except (binascii.Error, ValueError):
            return None
        return RemoteRead(
            data=data[:limit],
            size=size,
            device=device,
            inode=inode,
            mtime_ns=mtime_ns,
        )

    # -- mutating ops: raise on any failure, transport or remote

    def starts_with(self, path: str, start: str) -> bool:
        # Compared on the host: the files can be large.
        result = self._run("starts_with", path, start)
        if not isinstance(starts := result.get("starts"), bool):
            raise TranscriptUnavailableError(
                f"cannot compare {path} with {start}: "
                f"{result.get('error', 'no answer')}"
            )
        return starts

    def size(self, path: str) -> int | None:
        result = self._run("size", path)
        size = result.get("size")
        if "size" not in result or not isinstance(size, int | None):
            raise TranscriptUnavailableError(
                f"remote size lookup failed for {path}: "
                f"{result.get('error', 'unknown error')}"
            )
        return size

    def readlink(self, path: str) -> str:
        result = self._run("readlink", path)
        target = result.get("target")
        if not isinstance(target, str):
            raise TranscriptUnavailableError(
                f"remote readlink failed for {path}: "
                f"{result.get('error', 'unknown error')}"
            )
        return target

    def mkdir(
        self, path: str, *, parents: bool = False, exist_ok: bool = False
    ) -> None:
        self._mutate("mkdir", path, "1" if parents else "0", "1" if exist_ok else "0")

    def chmod(self, path: str, mode: int) -> None:
        self._mutate("chmod", path, str(mode))

    def rmdir(self, path: str) -> None:
        self._mutate("rmdir", path)

    def symlink(self, path: str, target: str) -> None:
        self._mutate("symlink", path, target)

    def copy_file(self, src: str, dst: str, mode: int, replaces: int | None) -> None:
        held = "none" if replaces is None else str(replaces)
        within = str(self._timeout * _REPLACE_WITHIN)
        self._mutate("copy_file", src, dst, str(mode), held, within)

    def copy_prefix(self, src: str, dst: str, length: int) -> None:
        self._mutate("copy_prefix", src, dst, str(length))

    def copy_range(self, src: str, dst: str, start: int, end: int) -> None:
        """``copy_range`` on the host; raises ``TranscriptFormatError`` for a
        transcript it cannot read."""
        result = self._run("copy_range", src, dst, str(start), str(end))
        if result.get("format"):
            raise TranscriptFormatError(str(result.get("error")))
        if not result.get("ok"):
            raise TranscriptUnavailableError(
                f"remote transcript fs op 'copy_range' failed: "
                f"{result.get('error', 'unknown error')}"
            )

    def lines(self, path: str) -> Iterator[bytes]:
        """The lines of the file at ``path``, each with its newline, read a chunk
        at a time. Raises ``TranscriptUnavailableError`` when it cannot be read."""
        rest = b""
        offset = 0
        limit = _LINES_FIRST_BYTES
        while True:
            if not (data := self.read_bytes(path, offset, limit)):
                break
            offset += len(data)
            # Only the first read is small: a reader of the first record alone
            # pays for no more, and a whole read costs one call more.
            limit = _LINES_CHUNK_BYTES
            pieces = (rest + data).split(b"\n")
            rest = pieces.pop()
            for piece in pieces:
                yield piece + b"\n"
        if rest:
            yield rest

    def read_bytes(self, path: str, offset: int, limit: int) -> bytes:
        if not isinstance(read := self.read_range(path, offset, limit), RemoteRead):
            raise TranscriptUnavailableError("cannot read the remote transcript")
        return read.data

    def remove(self, path: str) -> None:
        self._mutate("remove", path)

    def list_folder(self, path: str) -> FolderListing | RemoteMissing | None:
        """A folder's regular files and the host's time. Never raises."""
        result = self._run("list_folder", path)
        if result.get("missing"):
            return RemoteMissing()
        files, now = result.get("files"), result.get("now")
        if not isinstance(files, list) or not isinstance(now, int | float):
            return None
        found = []
        for entry in files:
            match entry:
                case [str(name), int(size), int(mtime_ns)]:
                    found.append(FileEntry(name, size, mtime_ns))
                case _:
                    return None
        return FolderListing(found, float(now))

    def remove_files(self, paths: list[str]) -> None:
        self._mutate("remove_files", *paths)

    def replace_tree(self, root: str, name: str, files: dict[str, str]) -> None:
        payload = base64.b64encode(json.dumps(files).encode()).decode("ascii")
        self._mutate("replace_tree", root, name, payload)

    def remove_tree(self, path: str) -> None:
        self._mutate("remove_tree", path)

    def expanduser(self, path: str) -> str:
        # Resolve ``~`` against the *remote* home (never the backend host's).
        # Absolute paths skip the round-trip. The policy logic downstream
        # (``relative_to``, symlink-target comparison) needs the same absolute
        # form the remote glob/symlink ops produce, so this must expand rather
        # than leave ``~`` for per-op expansion.
        if not path.startswith("~"):
            return path
        result = self._run("expanduser", path)
        expanded = result.get("path")
        if not isinstance(expanded, str) or expanded.startswith("~"):
            raise TranscriptUnavailableError(
                f"could not expand remote path {path!r}: "
                f"{result.get('error', 'unknown error')}"
            )
        return expanded

    # -- transport --------------------------------------------------------

    def _run(self, op: str, *args: str) -> dict[str, Any]:
        argv = self._launch_target.build_remote_exec_args(["python3", "-", op, *args])
        try:
            completed = subprocess.run(
                argv,
                input=_script_bytes(),
                capture_output=True,
                timeout=self._timeout,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {"error": f"transport failure running {op!r}: {exc}"}
        if completed.returncode != 0:
            stderr = completed.stderr.decode("utf-8", errors="replace").strip()
            return {
                "error": f"remote {op!r} exited {completed.returncode}: {stderr[:240]}"
            }
        stdout = completed.stdout.decode("utf-8", errors="replace")
        index = stdout.find(SENTINEL)
        if index == -1:
            return {"error": f"remote {op!r} produced no sentinel-framed output"}
        line = stdout[index + len(SENTINEL) :].strip().splitlines()[0:1]
        if not line:
            return {"error": f"remote {op!r} produced an empty payload"}
        try:
            payload = json.loads(line[0])
        except json.JSONDecodeError:
            return {"error": f"remote {op!r} produced non-JSON output"}
        if not isinstance(payload, dict):
            return {"error": f"remote {op!r} produced a malformed payload"}
        return payload

    def _mutate(self, op: str, *args: str) -> None:
        result = self._run(op, *args)
        if not result.get("ok"):
            raise TranscriptUnavailableError(
                f"remote transcript fs op {op!r} failed: "
                f"{result.get('error', 'unknown error')}"
            )


def transcript_lines(
    path: str, launch_target: SshLaunchTargetConfig | None
) -> Iterator[bytes]:
    """The lines of a transcript here or on ``launch_target``, each with its
    newline. Blocking."""
    fs = (
        LocalTranscriptFilesystem()
        if launch_target is None
        else RemoteTranscriptFilesystem(launch_target)
    )
    yield from fs.lines(path)
