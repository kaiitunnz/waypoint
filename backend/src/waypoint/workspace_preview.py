"""Workspace operations (``op_*``) for local and remote sessions.

Local sessions call the ops in-process; remote sessions pipe this file to
``python3 -`` on the SSH target, where ``_main`` runs one op and prints one
sentinel-framed JSON line. The module is stdlib-only and Python 3.8-compatible.
"""

# Required for PEP 585/604 annotations on a remote Python 3.8 interpreter.
from __future__ import annotations

import base64
import fnmatch
import json
import os
import subprocess
import sys
from collections import defaultdict
from collections.abc import Callable, Sequence, Set
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, TypedDict

# The denylist is the single filter knob. By default only VCS internals and
# SSH key material are hidden; ordinary dotfiles (.env, .gitignore, …) preview
# fine. Add globs like ".*" to hide all dotfiles, or set the denylist to an
# explicit empty list to disable filtering entirely.
DEFAULT_WORKSPACE_DENYLIST = [".git", ".ssh"]
# Waypoint's own private state, such as a session's pending requests: never
# listed or served, whatever the denylist.
PRIVATE_FOLDER = ".waypoint-private"

WorkspaceEntryKind = Literal["file", "dir", "symlink"]


SENTINEL = "__WP_WORKSPACE_BEGIN__"


class WorkspacePathError(ValueError):
    pass


class WorkspaceFileTooLargeError(ValueError):
    pass


class WorkspaceEntry(TypedDict):
    name: str
    kind: WorkspaceEntryKind
    size: int
    mtime: float


class DirListing(TypedDict):
    entries: list[WorkspaceEntry]
    truncated: bool
    overflow: int | None
    path: str


class WalkResult(TypedDict):
    paths: list[str]
    truncated: bool


class ResolvedPath(TypedDict):
    path: str
    # ``None`` when resolved without requiring the path to exist.
    kind: Literal["file", "dir"] | None


class FileContent(TypedDict):
    path: str
    size: int
    mtime: float
    encoding: str
    truncated: bool
    binary: bool
    content: str | None


def resolve_in_base(base: Path, rel: str, follow_symlinks: bool = False) -> Path:
    base_expanded = base.expanduser()
    base_resolved = base_expanded.resolve()
    target = base_expanded / rel
    lexical_target = Path(os.path.normpath(base_resolved / rel))
    resolved = Path(os.path.realpath(os.path.normpath(target)))
    if not _is_within(resolved, base_resolved):
        raise WorkspacePathError("path escapes workspace")
    if not follow_symlinks and _has_symlink_component(base_resolved, lexical_target):
        raise WorkspacePathError("symlink paths are not allowed")
    return resolved


def _is_within(path: Path, base: Path) -> bool:
    try:
        path.relative_to(base)
    except ValueError:
        return False
    return True


def is_denied(
    name_or_path: str | Path,
    denylist: list[str] | None = None,
) -> bool:
    patterns = DEFAULT_WORKSPACE_DENYLIST if denylist is None else denylist
    deny_patterns = [pattern.lower() for pattern in [*patterns, PRIVATE_FOLDER]]
    path = Path(name_or_path)
    parts = [part for part in path.parts if part not in {"", "."}]
    if not parts:
        return False
    for part in parts:
        if any(fnmatch.fnmatch(part.lower(), pattern) for pattern in deny_patterns):
            return True
    normalized = path.as_posix().lower()
    return any(fnmatch.fnmatch(normalized, pattern) for pattern in deny_patterns)


def relative_to_base(base: Path, resolved: Path) -> str:
    relative = resolved.relative_to(base.expanduser().resolve())
    return "" if relative == Path(".") else relative.as_posix()


def read_text_prefix(path: Path, max_bytes: int) -> tuple[str | None, bool, bool]:
    """Read at most ``max_bytes`` of UTF-8 text from the head of ``path``.

    Returns ``(content, truncated, binary)``, reading one byte past the ceiling
    to detect truncation and trimming a split multi-byte character from the
    tail.
    """
    with path.open("rb") as handle:
        data = handle.read(max_bytes + 1)
    truncated = len(data) > max_bytes
    data = data[:max_bytes]
    if b"\x00" in data:
        return None, truncated, True
    for trim in range(min(3, len(data)) + 1):
        kept = data[: len(data) - trim]
        try:
            return kept.decode("utf-8"), truncated, False
        except UnicodeDecodeError:
            # Only a split trailing character is recoverable.
            if not truncated:
                break
    return None, truncated, True


def read_text_capped(path: Path, max_bytes: int) -> tuple[str | None, bool, bool, str]:
    # An over-limit file yields no content (the workspace endpoint shows a size
    # notice); a truncated file is never reported as binary.
    content, truncated, binary = read_text_prefix(path, max_bytes)
    if truncated:
        return None, True, False, "utf-8"
    if binary:
        return None, False, True, "utf-8"
    return content, False, False, "utf-8"


def list_dir(
    base: Path,
    rel: str,
    cap: int,
    denylist: list[str] | None = None,
    follow_symlinks: bool = False,
    offset: int = 0,
    name_prefix: str = "",
) -> tuple[list[WorkspaceEntry], bool, int | None, Path]:
    if is_denied(rel, denylist):
        raise WorkspacePathError("path is denied")
    directory = resolve_in_base(base, rel, follow_symlinks=follow_symlinks)
    if not directory.exists():
        raise FileNotFoundError(directory)
    if not directory.is_dir():
        raise NotADirectoryError(directory)

    base_resolved = base.expanduser().resolve()
    needle = name_prefix.lower()
    allowed: list[WorkspaceEntry] = []
    for child in directory.iterdir():
        if needle and not child.name.lower().startswith(needle):
            continue
        child_rel = child.relative_to(base_resolved)
        if is_denied(child_rel, denylist):
            continue
        stat = child.lstat()
        allowed.append(
            {
                "name": child.name,
                "kind": _entry_kind(child),
                "size": stat.st_size,
                "mtime": stat.st_mtime,
            }
        )
    allowed.sort(key=lambda entry: (entry["kind"] != "dir", entry["name"].lower()))
    if cap < 0:
        cap = 0
    if offset < 0:
        offset = 0
    # The sort is stable, so paging by offset over an unchanged directory is
    # deterministic; ``overflow`` counts entries past this page so the caller can
    # request the next one.
    page = allowed[offset : offset + cap]
    overflow = max(len(allowed) - (offset + cap), 0)
    return page, overflow > 0, overflow or None, directory


def _entry_kind(path: Path) -> WorkspaceEntryKind:
    if path.is_symlink():
        return "symlink"
    if path.is_dir():
        return "dir"
    return "file"


def _has_symlink_component(base_resolved: Path, target: Path) -> bool:
    try:
        relative = target.relative_to(base_resolved)
    except ValueError:
        return False
    current = base_resolved
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            return True
    return False


# Hard cap on files visited by a walk so a query never traverses an unbounded
# tree.
WALK_VISIT_CAP = 20000

# Dependency trees and caches the walk leaves out by name.
BULKY_DIR_NAMES = frozenset(
    {
        ".cache",
        ".gradle",
        ".next",
        ".nuxt",
        ".parcel-cache",
        ".pnpm-store",
        ".svelte-kit",
        ".terraform",
        ".turbo",
        "__pycache__",
        "bower_components",
        "node_modules",
    }
)
# Files or folders that mark a directory as a cache or a virtual environment,
# which the walk leaves out whatever its name.
BULKY_DIR_MARKERS = frozenset({"CACHEDIR.TAG", "conda-meta", "pyvenv.cfg"})


def _is_bulky_dir(path: str) -> bool:
    return os.path.basename(path) in BULKY_DIR_NAMES or any(
        os.path.exists(os.path.join(path, marker)) for marker in BULKY_DIR_MARKERS
    )


def _is_utf8(path: str) -> bool:
    # A name that is not UTF-8 reads as surrogates, which no JSON client can
    # send back.
    try:
        path.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def walk_files(
    base: Path,
    denylist: list[str] | None = None,
    follow_symlinks: bool = False,
    visit_cap: int = WALK_VISIT_CAP,
    roots: Sequence[str] = ("",),
    exclude: Set[str] = frozenset(),
) -> tuple[list[str], bool]:
    # Walks ``roots`` (``base``-relative files and directories, ``""`` for
    # ``base`` itself) one depth at a time, so that under the cap a deep folder
    # does not starve a shallower one. Returns ``base``-relative file paths
    # outside ``exclude`` and whether the visit cap was hit. Denied and bulky
    # directories are never descended.
    base_resolved = base.expanduser().resolve()
    top = str(base_resolved)
    out: list[str] = []
    seen_files: set[str] = set()
    seen_dirs: set[str] = set()
    # What is left to visit, by depth: directories with the identities of those
    # above them, which stops a followed symlink from looping, and ``None`` for
    # a root that is a file.
    levels: defaultdict[int, list[tuple[str, frozenset[tuple[int, int]] | None]]]
    levels = defaultdict(list)

    def enqueue(rel: str, above: frozenset[tuple[int, int]] | None) -> None:
        depth = rel.count("/") + 1 if rel else 0
        levels[depth].append((rel, above))

    def add_dir(rel: str, above: frozenset[tuple[int, int]]) -> None:
        if (
            rel in seen_dirs
            or os.path.basename(rel) in BULKY_DIR_NAMES
            or is_denied(rel, denylist)
        ):
            return
        seen_dirs.add(rel)
        if follow_symlinks:
            try:
                stat = os.stat(os.path.join(top, rel))
            except OSError:
                return
            identity = (stat.st_dev, stat.st_ino)
            if identity in above:
                return
            above = above | {identity}
        enqueue(rel, above)

    def add_file(rel: str) -> bool:
        # ``False`` once the cap is spent.
        if rel in seen_files or rel in exclude:
            return True
        seen_files.add(rel)
        if len(seen_files) > visit_cap:
            return False
        if _is_utf8(rel) and not is_denied(rel, denylist):
            out.append(rel)
        return True

    def skips_link(path: str) -> bool:
        # A followed link must resolve inside ``base``, as ``resolve_in_base``
        # demands of a path it opens.
        return not follow_symlinks or not _is_within(
            Path(os.path.realpath(path)), base_resolved
        )

    @lru_cache(maxsize=1024)
    def is_bulky(rel: str) -> bool:
        return _is_bulky_dir(os.path.join(top, rel))

    for root in roots:
        if not root:
            add_dir("", frozenset())
            continue
        parts = root.split("/")
        path = os.path.join(top, root)
        if any(is_bulky("/".join(parts[:end])) for end in range(1, len(parts))):
            continue
        if os.path.islink(path) and skips_link(path):
            continue
        if os.path.isdir(path):
            add_dir(root, frozenset())
        elif os.path.lexists(path):
            enqueue(root, None)

    depth = 0
    while levels:
        for rel, above in levels.pop(depth, []):
            if above is None:
                if not add_file(rel):
                    return out, True
                continue
            try:
                with os.scandir(os.path.join(top, rel)) as scan:
                    entries = list(scan)
            except OSError:
                continue
            if rel and any(entry.name in BULKY_DIR_MARKERS for entry in entries):
                continue
            for entry in entries:
                child = f"{rel}/{entry.name}" if rel else entry.name
                if entry.is_symlink() and skips_link(entry.path):
                    continue
                try:
                    is_dir = entry.is_dir()
                except OSError:
                    is_dir = False
                if is_dir:
                    add_dir(child, above)
                elif not add_file(child):
                    return out, True
        depth += 1
    return out, False


def _subsequence_score(query: str, path: str) -> int | None:
    # Case-insensitive subsequence match with bonuses for word-boundary and
    # consecutive hits, and for matches landing in the basename. Returns ``None``
    # when ``query`` is not a subsequence of ``path``.
    if not query:
        return 0
    lowered = path.lower()
    needle = query.lower()
    score = 0
    qi = 0
    prev = -2
    for pi, ch in enumerate(lowered):
        if qi >= len(needle) or ch != needle[qi]:
            continue
        score += 1
        if pi == 0 or not lowered[pi - 1].isalnum():
            score += 10
        if pi == prev + 1:
            score += 5
        prev = pi
        qi += 1
    if qi != len(needle):
        return None
    basename = lowered.rsplit("/", 1)[-1]
    if needle in basename:
        score += 15
    score -= len(lowered) // 40  # shorter paths edge ahead on ties
    return score


_SEGMENT_SEPARATORS = "-_:. "
# One letter appears inside most names.
_MIN_INNER_SEGMENT_QUERY = 2


def _is_word_start(text: str, index: int) -> bool:
    if index == 0:
        return True
    prev, ch = text[index - 1], text[index]
    return prev in _SEGMENT_SEPARATORS or (prev.islower() and ch.isupper())


def _is_subsequence(needle: str, hay: str) -> bool:
    rest = iter(hay)
    return all(ch in rest for ch in needle)


def _segment_score(query: str, segment: str) -> int | None:
    # Mirrors matchText in packages/web-core/src/fuzzy.ts; keep the tiers in sync.
    needle = query.lower()
    hay = segment.lower()
    if hay == needle:
        return 100
    if hay.startswith(needle):
        return 80
    starts = [i for i in range(1, len(hay)) if _is_word_start(segment, i)]
    if any(hay.startswith(needle, i) for i in starts):
        return 60
    if len(needle) < _MIN_INNER_SEGMENT_QUERY:
        return None
    if hay[0] == needle[0] and _is_subsequence(needle[1:], hay[1:]):
        return 50
    if needle in hay:
        return 40
    for start in starts:
        if hay[start] == needle[0] and _is_subsequence(needle[1:], hay[start + 1 :]):
            return 20
    return None


def _segment_path_score(query: str, path: str) -> int | None:
    # Query segments match path segments in order, each within one segment;
    # folders between may be skipped. A trailing "/" matches any file under the
    # folders. Folders bind to the earliest match, as matchPath highlights them.
    parts = [part for part in query.split("/") if part]
    if not parts:
        return None
    *dirs, name = path.split("/")
    wants_name = not query.endswith("/")
    folder_parts = parts[:-1] if wants_name else parts
    score = 0
    if wants_name:
        if (name_score := _segment_score(parts[-1], name)) is None:
            return None
        score = 2 * name_score
    folders = iter(dirs)
    for part in folder_parts:
        hit = next(
            (s for f in folders if (s := _segment_score(part, f)) is not None), None
        )
        if hit is None:
            return None
        score += hit
    return score - (len(dirs) - len(folder_parts))


def rank_files(
    query: str,
    paths: list[str],
    denylist: list[str] | None = None,
    limit: int = 50,
) -> tuple[list[str], bool]:
    # Score, filter, and order candidate paths for the finder. Returns the top
    # ``limit`` matches and whether more matched than were returned. An empty
    # query matches nothing (callers should not search on a blank input).
    if not query:
        return [], False
    score_path = _segment_path_score if "/" in query else _subsequence_score
    scored: list[tuple[int, int, str]] = []
    for path in paths:
        if is_denied(path, denylist):
            continue
        result = score_path(query, path)
        if result is None:
            continue
        scored.append((result, len(path), path))
    scored.sort(key=lambda item: (-item[0], item[1], item[2]))
    truncated = len(scored) > limit
    return [path for _, _, path in scored[:limit]], truncated


def resolve_allowed(
    base: Path, rel: str, denylist: list[str] | None, follow_symlinks: bool
) -> Path:
    if is_denied(rel, denylist):
        raise WorkspacePathError("path is denied")
    return resolve_in_base(base, rel, follow_symlinks=follow_symlinks)


def resolve_existing_file(
    base: Path, rel: str, denylist: list[str] | None, follow_symlinks: bool
) -> Path:
    resolved = resolve_allowed(base, rel, denylist, follow_symlinks)
    if not resolved.is_file():
        raise FileNotFoundError(resolved)
    return resolved


def run_git_commands(base: str, commands: list[list[str]]) -> list[tuple[int, bytes]]:
    # ``git -C`` does no tilde expansion.
    cwd = os.path.expanduser(base)
    results: list[tuple[int, bytes]] = []
    for args in commands:
        try:
            completed = subprocess.run(
                ["git", "-C", cwd, *args],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        except FileNotFoundError:
            results.append((127, b""))
            continue
        results.append((completed.returncode, completed.stdout))
    return results


def op_list_dir(
    base: str,
    rel: str,
    cap: int,
    offset: int,
    denylist: list[str] | None,
    follow_symlinks: bool,
    name_prefix: str = "",
) -> DirListing:
    base_path = Path(base)
    entries, truncated, overflow, directory = list_dir(
        base_path, rel, cap, denylist, follow_symlinks, offset, name_prefix
    )
    return {
        "entries": entries,
        "truncated": truncated,
        "overflow": overflow,
        "path": relative_to_base(base_path, directory),
    }


def op_walk_files(
    base: str, denylist: list[str] | None, follow_symlinks: bool
) -> WalkResult:
    paths, truncated = walk_files(Path(base), denylist, follow_symlinks)
    return {"paths": paths, "truncated": truncated}


def nul_paths(output: bytes) -> list[str]:
    return [p for p in output.decode("utf-8", errors="replace").split("\0") if p]


def op_list_ignored(
    base: str, denylist: list[str] | None, follow_symlinks: bool
) -> WalkResult:
    # The files git ignores under ``base``, bulky directories aside. Empty
    # outside a repo.
    (repo_code, repo), (_, tracked), (self_ignored, _) = run_git_commands(
        base,
        [
            ["rev-parse", "--is-inside-work-tree"],
            ["ls-files", "-z"],
            ["check-ignore", "-q", "."],
        ],
    )
    if repo_code != 0 or repo.strip() != b"true":
        return {"paths": [], "truncated": False}

    def list_files(*options: str) -> list[str]:
        [(code, output)] = run_git_commands(base, [["ls-files", "-z", *options]])
        if code != 0:
            raise OSError(f"git ls-files exited {code}")
        return nul_paths(output)

    exclude = set(nul_paths(tracked))
    if self_ignored == 0:
        # git aborts on the ignored listing from two levels inside an ignored
        # directory, so the workspace is walked whole. ``check-ignore .`` also
        # matches a rule on a directory's contents (``tmp/*``), under which
        # another rule can re-include files.
        roots = [""]
        exclude.update(list_files("--others", "--exclude-standard"))
    else:
        # "./" names the workspace itself.
        roots = [
            "" if path == "./" else path.rstrip("/")
            for path in list_files(
                "--others", "--ignored", "--exclude-standard", "--directory"
            )
        ]
    paths, truncated = walk_files(
        Path(base),
        denylist,
        follow_symlinks,
        roots=roots,
        exclude=exclude,
    )
    return {"paths": paths, "truncated": truncated}


def op_resolve(
    base: str,
    rel: str,
    denylist: list[str] | None,
    follow_symlinks: bool,
    must_exist: bool,
) -> ResolvedPath:
    base_path = Path(base)
    resolved = resolve_allowed(base_path, rel, denylist, follow_symlinks)
    path = relative_to_base(base_path, resolved)
    if not must_exist:
        return {"path": path, "kind": None}
    if not resolved.exists():
        raise FileNotFoundError(resolved)
    return {"path": path, "kind": "dir" if resolved.is_dir() else "file"}


def op_read_file(
    base: str,
    rel: str,
    max_bytes: int,
    denylist: list[str] | None,
    follow_symlinks: bool,
) -> FileContent:
    base_path = Path(base)
    resolved = resolve_existing_file(base_path, rel, denylist, follow_symlinks)
    stat = resolved.stat()
    content, truncated, binary, encoding = read_text_capped(resolved, max_bytes)
    return {
        "path": relative_to_base(base_path, resolved),
        "size": stat.st_size,
        "mtime": stat.st_mtime,
        "encoding": encoding,
        "truncated": truncated,
        "binary": binary,
        "content": content,
    }


def op_read_raw(
    base: str,
    rel: str,
    max_bytes: int,
    denylist: list[str] | None,
    follow_symlinks: bool,
) -> dict[str, str]:
    resolved = resolve_existing_file(Path(base), rel, denylist, follow_symlinks)
    if resolved.stat().st_size > max_bytes:
        raise WorkspaceFileTooLargeError(str(resolved))
    return {
        "name": resolved.name,
        "data_b64": base64.b64encode(resolved.read_bytes()).decode("ascii"),
    }


def op_git(base: str, commands: list[list[str]]) -> dict[str, list[list[Any]]]:
    return {
        "results": [
            [code, base64.b64encode(out).decode("ascii")]
            for code, out in run_git_commands(base, commands)
        ]
    }


def op_list_dirs(
    prefix: str, limit: int, denylist: list[str] | None
) -> dict[str, list[str]]:
    # Completes a typed absolute or ``~``-relative directory path to its child
    # directories, keeping the typed form (a leading ``~`` stays unexpanded).
    if prefix == "~":
        prefix = "~/"
    if not prefix.startswith(("/", "~/")):
        return {"directories": []}
    parent_typed, partial = prefix.rsplit("/", 1)
    parent_typed += "/"
    if is_denied(parent_typed, denylist):
        return {"directories": []}
    show_hidden = partial.startswith(".")
    names: list[str] = []
    try:
        with os.scandir(os.path.expanduser(parent_typed)) as entries:
            for entry in entries:
                name = entry.name
                if not name.startswith(partial):
                    continue
                if name.startswith(".") and not show_hidden:
                    continue
                if is_denied(name, denylist):
                    continue
                try:
                    if entry.is_dir():
                        names.append(name)
                except OSError:
                    continue
    except OSError:
        return {"directories": []}
    names.sort(key=lambda name: (name.lower(), name))
    return {"directories": [parent_typed + name for name in names[:limit]]}


OPS: dict[str, Callable[..., Any]] = {
    "list_dir": op_list_dir,
    "walk_files": op_walk_files,
    "list_ignored": op_list_ignored,
    "resolve": op_resolve,
    "read_file": op_read_file,
    "read_raw": op_read_raw,
    "git": op_git,
    "list_dirs": op_list_dirs,
}

ERROR_CODES: tuple[tuple[type[Exception], str], ...] = (
    (WorkspacePathError, "denied"),
    (WorkspaceFileTooLargeError, "too_large"),
    (NotADirectoryError, "not_a_directory"),
    (FileNotFoundError, "not_found"),
)


def _main(argv: list[str]) -> None:
    try:
        payload = OPS[argv[1]](**json.loads(argv[2]))
    except Exception as exc:
        code = next((c for cls, c in ERROR_CODES if isinstance(exc, cls)), "failed")
        payload = {"error": code, "detail": str(exc)[:240]}
    sys.stdout.write(SENTINEL + json.dumps(payload) + "\n")
    sys.stdout.flush()


if __name__ == "__main__":
    _main(sys.argv)
