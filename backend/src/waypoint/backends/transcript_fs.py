"""IO seam for native-thread transcript-availability policy.

``backends/transcripts.py`` implements the ``require_existing`` /
``symlink_shared`` / ``copy_thread_on_switch`` policy logic against this
minimal filesystem interface, so the same policy code runs unchanged whether
the target account profile is local or (a later phase) reached over SSH —
only the :class:`TranscriptFilesystem` implementation differs, never the
policy branching.
"""

import os
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from waypoint.backends import transcript_fs_remote_script as host_fs
from waypoint.schemas import SessionRecord

if TYPE_CHECKING:
    from waypoint.backends.base import BackendPlugin


class TranscriptFilesystem(Protocol):
    """Filesystem primitives the transcript policies need, local or remote."""

    def exists(self, path: str) -> bool:
        """Whether ``path`` exists (following symlinks)."""
        ...

    def is_dir(self, path: str) -> bool:
        """Whether ``path`` exists and is a directory."""
        ...

    def is_symlink(self, path: str) -> bool:
        """Whether ``path`` is a symlink (whatever it points at)."""
        ...

    def readlink(self, path: str) -> str:
        """The raw target ``path`` (a symlink) points at, unresolved."""
        ...

    def listdir(self, path: str) -> list[str]:
        """Entry names directly under directory ``path``."""
        ...

    def mkdir(
        self, path: str, *, parents: bool = False, exist_ok: bool = False
    ) -> None:
        """Create directory ``path`` (mirrors ``Path.mkdir``)."""
        ...

    def chmod(self, path: str, mode: int) -> None:
        """Set ``path``'s permission bits to ``mode``."""
        ...

    def rmdir(self, path: str) -> None:
        """Remove the empty directory at ``path``."""
        ...

    def symlink(self, path: str, target: str) -> None:
        """Create a symlink at ``path`` pointing to ``target``."""
        ...

    def copy_file(self, src: str, dst: str, mode: int, replaces: int | None) -> None:
        """Copy the file ``src`` to ``dst`` and set ``dst``'s mode. ``replaces``
        is the size of the file ``dst`` had when the copy was chosen, ``None``
        where there was none. Raises, leaving ``dst``, when that is no longer so."""
        ...

    def expanduser(self, path: str) -> str:
        """Expand a leading ``~`` against the home of the filesystem the path
        lives on, returning an absolute path.

        Local expands against this host; the remote implementation resolves it
        against the *remote* home (over SSH) — expanding a remote path against
        the backend host's home would glob the wrong directory, and returning
        it unexpanded would leave a ``~`` base that later ``relative_to`` /
        symlink-target comparisons can't match against the absolute paths the
        other ops produce. An absolute path is returned unchanged.
        """
        ...

    def matches(self, root: str, pattern: str) -> list[str]:
        """The full paths ``pattern`` matches under ``root``, ``[]`` for none.
        Over SSH, raises when the host cannot be asked."""
        ...

    def lines(self, path: str) -> Iterator[bytes]:
        """The lines of the file at ``path``, each with its newline."""
        ...

    def size(self, path: str) -> int | None:
        """The length in bytes of the file at ``path``, or ``None`` where there is
        none. Raises when that cannot be told."""
        ...

    def starts_with(self, path: str, start: str) -> bool:
        """Whether the file at ``path`` starts with all of the one at ``start``.
        Raises when that cannot be told."""
        ...

    def read_bytes(self, path: str, offset: int, limit: int) -> bytes:
        """At most ``limit`` bytes of the file at ``path`` from ``offset``. Raises
        when it cannot be read."""
        ...

    def glob_artifacts(
        self, session: SessionRecord, plugin: "BackendPlugin", config_dir: str
    ) -> list[str]:
        """Discover ``session``'s native thread artifact(s) under ``config_dir``.

        Runs ``plugin.native_thread_artifact_glob(session)`` against
        ``config_dir`` and returns the full matched path(s) (not truncated to
        a bare name) — the caller needs the path relative to ``config_dir`` to
        build a copy destination. Returns ``[]`` when the plugin has no
        pattern for this session (no native store, or no thread id yet) or
        nothing under ``config_dir`` matches.
        """
        ...


class LocalTranscriptFilesystem:
    """The seam over this machine's filesystem."""

    def exists(self, path: str) -> bool:
        return Path(path).exists()

    def is_dir(self, path: str) -> bool:
        return Path(path).is_dir()

    def is_symlink(self, path: str) -> bool:
        return Path(path).is_symlink()

    def readlink(self, path: str) -> str:
        return str(Path(path).readlink())

    def listdir(self, path: str) -> list[str]:
        return [entry.name for entry in Path(path).iterdir()]

    def mkdir(
        self, path: str, *, parents: bool = False, exist_ok: bool = False
    ) -> None:
        Path(path).mkdir(parents=parents, exist_ok=exist_ok)

    def chmod(self, path: str, mode: int) -> None:
        Path(path).chmod(mode)

    def rmdir(self, path: str) -> None:
        Path(path).rmdir()

    def symlink(self, path: str, target: str) -> None:
        Path(path).symlink_to(target, target_is_directory=True)

    def copy_file(self, src: str, dst: str, mode: int, replaces: int | None) -> None:
        host_fs.copy_file(src, dst, mode, replaces)

    def expanduser(self, path: str) -> str:
        return os.path.expanduser(path)

    def matches(self, root: str, pattern: str) -> list[str]:
        base = Path(root).expanduser()
        if not base.is_dir():
            return []
        return sorted(str(match) for match in base.glob(pattern))

    def lines(self, path: str) -> Iterator[bytes]:
        with Path(path).open("rb") as handle:
            yield from handle

    def size(self, path: str) -> int | None:
        return host_fs.file_size(path)

    def starts_with(self, path: str, start: str) -> bool:
        return host_fs.starts_with(path, start)

    def read_bytes(self, path: str, offset: int, limit: int) -> bytes:
        with Path(path).open("rb") as handle:
            handle.seek(offset)
            return handle.read(limit)

    def glob_artifacts(
        self, session: SessionRecord, plugin: "BackendPlugin", config_dir: str
    ) -> list[str]:
        pattern = plugin.native_thread_artifact_glob(session)
        if pattern is None:
            return []
        return self.matches(config_dir, pattern)
