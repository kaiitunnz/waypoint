"""Remote filesystem helper for RemoteTranscriptFilesystem.

Designed to be piped to ``python3 -`` over SSH on a remote launch target
(model: ``claude_code/remote_probe_script.py``). The operation and its
arguments travel as trailing argv after the ``-`` (stdin carries only this
script's own source), since stdin is already spent on the script body. Prints
one sentinel-framed JSON line to stdout describing the result.

Stdlib-only; targets Python 3.8+ so it runs on most pre-installed remote
interpreters without a virtualenv. The local filesystem calls ``file_size``,
``starts_with`` and ``copy_file`` too.

Output schema (always one line, ``SENTINEL`` immediately followed by JSON,
``\\n``-terminated) — query ops:

    {"exists": bool}
    {"is_dir": bool}
    {"is_symlink": bool}
    {"target": str} | {"error": str}            # readlink
    {"entries": [str, ...]} | {"error": str}    # listdir
    {"paths": [str, ...]}                       # glob
    {"size": int | null} | {"error": str}       # size
    {"starts": bool} | {"error": str}           # starts_with
    {"files": [[str, int, int], ...]}           # glob_stat: path, size, mtime_ns
      | {"error": str}
    {"ids": [str, ...]} | {"error": str}        # find_clear_successors
    {"copies": [{"id": str, "mtime": float,     # find_copy_successors
                 "boundary": int | null}, ...]}
    {"offset": int | null}                      # copy_boundary
    {"compaction": str | null} | {"error": str} # last_compaction
    {"size": int, "device": int, "inode": int,  # read_range
     "mtime_ns": int, "data_b64": str} | {"missing": true} | {"error": str}
    {"files": [[str, int, int], ...], "now": float}  # list_folder: name, size,
      | {"missing": true} | {"error": str}           # mtime_ns

and mutating ops (mkdir, chmod, rmdir, symlink, copy_file, copy_prefix,
copy_range, remove, remove_files, replace_tree, remove_tree):

    {"ok": true} | {"error": str, "format": bool}
"""

# Deferred annotation evaluation lets this file carry modern-syntax type hints
# (for mypy, which runs on the dev machine) while never evaluating them on the
# remote Python 3.8+ interpreter that actually executes this script.
from __future__ import annotations

import base64
import glob as _glob
import json
import os
import re
import shutil
import stat as _stat
import sys
import tempfile
import time
from collections.abc import Callable

SENTINEL = "__WP_FS_BEGIN__"
# A Claude transcript's ``derived-from`` link sits in its first few records.
_HEADER_LINES = 16
# The ``derived-from`` edge an account copy and a terminal ``/branch`` write; a
# native fork writes ``fork`` alone and a ``/clear`` writes ``clear``.
FOLLOWED_COPY_VIAS = ("branch",)
# The first read of a transcript's start, searched for its lineage and copied
# records.
_HEAD_BYTES = 64 * 1024
# The read it widens to when the first shows neither a copied nor an ordinary
# record; a first record bigger than this hides them.
_COPY_HEAD_BYTES = 1024 * 1024
# A copy's copied records are tagged ``forkedFrom`` from its first lines.
_ANY_TAG = re.compile(rb'"forkedFrom"\s*:')
# How much of a transcript's end is searched for its own lineage; the CLI appends
# it again on a compaction or a resume, which can be megabytes apart.
_LINEAGE_TAIL_BYTES = 1024 * 1024
# How much of a transcript is read at a time looking for where a copy's own
# records start.
_BOUNDARY_CHUNK_BYTES = 4 * 1024 * 1024


def emit(payload):
    sys.stdout.write(SENTINEL)
    sys.stdout.write(json.dumps(payload))
    sys.stdout.write("\n")
    sys.stdout.flush()


def _u(path):
    # Expand a leading ``~`` against the remote home. Every path arg is run
    # through this so a ``~``-relative config_dir/shared dir resolves on the
    # remote host, not the backend host that built the command.
    return os.path.expanduser(path)


def file_size(path: str) -> int | None:
    """The length of the file at ``path``, ``None`` where there is none."""
    try:
        return os.stat(path).st_size
    except FileNotFoundError:
        return None


def starts_with(path: str, start: str) -> bool:
    """Whether the file at ``path`` starts with all of the one at ``start``."""
    with open(start, "rb") as shorter, open(path, "rb") as longer:
        while True:
            chunk = shorter.read(1 << 20)
            if not chunk:
                return True
            if longer.read(len(chunk)) != chunk:
                return False


def copy_file(
    src: str, dst: str, mode: int, replaces: int | None, within: float | None = None
) -> None:
    """Put a copy of ``src`` at ``dst``, whole or not at all. Raises ``OSError``,
    leaving ``dst``, unless it still holds ``replaces`` bytes (``None``: no file)
    and, with ``within``, no more than that many seconds have passed."""
    started = time.monotonic()
    final = os.path.realpath(dst)
    handle, staged = tempfile.mkstemp(
        suffix=".waypoint-copy", dir=os.path.dirname(final)
    )
    os.close(handle)
    try:
        shutil.copy2(src, staged)
        os.chmod(staged, mode)
        # Another switch, or an agent, may have written since the choice.
        if file_size(final) != replaces:
            raise OSError(dst + " changed while it was being copied")
        # The caller may have given up, and a session started on ``dst``.
        if within is not None and time.monotonic() - started > within:
            raise OSError(dst + " was not copied within the time limit")
        os.replace(staged, final)
    finally:
        if os.path.exists(staged):
            os.remove(staged)


def op_exists(path):
    emit({"exists": os.path.exists(_u(path))})


def op_is_dir(path):
    emit({"is_dir": os.path.isdir(_u(path))})


def op_is_symlink(path):
    emit({"is_symlink": os.path.islink(_u(path))})


def op_readlink(path):
    try:
        emit({"target": os.readlink(_u(path))})
    except OSError as exc:
        emit({"error": str(exc)})


def op_size(path):
    try:
        emit({"size": file_size(_u(path))})
    except OSError as exc:
        emit({"error": str(exc)})


def op_starts_with(path, start):
    try:
        emit({"starts": starts_with(_u(path), _u(start))})
    except OSError as exc:
        emit({"error": str(exc)})


def op_listdir(path):
    try:
        emit({"entries": os.listdir(_u(path))})
    except OSError as exc:
        emit({"error": str(exc)})


def op_mkdir(path, parents, exist_ok):
    path = _u(path)
    want_parents = parents == "1"
    want_exist_ok = exist_ok == "1"
    try:
        if want_parents:
            os.makedirs(path, exist_ok=want_exist_ok)
        else:
            os.mkdir(path)
    except FileExistsError:
        if want_exist_ok:
            emit({"ok": True})
        else:
            emit({"error": "path exists: " + path})
        return
    except OSError as exc:
        emit({"error": str(exc)})
        return
    emit({"ok": True})


def op_chmod(path, mode):
    try:
        os.chmod(_u(path), int(mode))
    except OSError as exc:
        emit({"error": str(exc)})
        return
    emit({"ok": True})


def op_rmdir(path):
    try:
        os.rmdir(_u(path))
    except OSError as exc:
        emit({"error": str(exc)})
        return
    emit({"ok": True})


def op_symlink(path, target):
    try:
        os.symlink(_u(target), _u(path))
    except OSError as exc:
        emit({"error": str(exc)})
        return
    emit({"ok": True})


def op_copy_file(src, dst, mode, replaces, within):
    held = None if replaces == "none" else int(replaces)
    try:
        copy_file(_u(src), _u(dst), int(mode), held, float(within))
    except OSError as exc:
        emit({"error": str(exc)})
        return
    emit({"ok": True})


def op_glob(config_dir, pattern):
    root = os.path.expanduser(config_dir)
    matches = sorted(_glob.glob(os.path.join(root, pattern)))
    emit({"paths": matches})


def op_glob_stat(root, pattern):
    # ``glob`` with each match's size and modification time, so a caller can
    # tell which files changed without a round trip for each.
    base = os.path.expanduser(root)
    files = []
    for match in sorted(_glob.glob(os.path.join(base, pattern))):
        try:
            st = os.stat(match)
        except FileNotFoundError:
            continue
        except OSError as exc:
            emit({"error": str(exc)})
            return
        files.append([match, st.st_size, st.st_mtime_ns])
    emit({"files": files})


# ``workspace_preview.PRIVATE_FOLDER``, repeated as this script runs without
# waypoint. Only that folder is removed as a tree.
_PRIVATE_FOLDER = ".waypoint-private"


def list_folder(path):
    """The regular files in ``path`` as ``(name, size, mtime_ns)``, or None when
    there is no such folder. Raises ``OSError`` when it can't be read."""
    try:
        names = os.listdir(path)
    except FileNotFoundError:
        return None
    files = []
    for name in names:
        try:
            st = os.lstat(os.path.join(path, name))
        except FileNotFoundError:
            continue
        if _stat.S_ISREG(st.st_mode):
            files.append((name, st.st_size, st.st_mtime_ns))
    return files


def remove_files(paths):
    """Remove each file that is there."""
    for path in paths:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass


def _private(path):
    if _PRIVATE_FOLDER not in os.path.normpath(path).split(os.sep):
        raise OSError("not Waypoint's own folder: " + path)


def remove_tree(path):
    """Remove ``path`` and everything in it. Anything but a real folder is left
    alone."""
    _private(path)
    if not os.path.isdir(path) or os.path.islink(path):
        return
    shutil.rmtree(path)


def replace_tree(root, name, files):
    """Make ``root`` hold the folder ``name`` alone, with ``files`` (relative
    path to text, ``/`` separated) read-only in it. A file ending in ``/`` is an
    empty folder. Folders stay writable, so a tree holding this one can be
    removed."""
    remove_tree(root)
    base = os.path.join(root, name)
    os.makedirs(base, mode=0o700)
    for relative, text in files.items():
        target = os.path.join(base, *relative.strip("/").split("/"))
        if relative.endswith("/"):
            os.makedirs(target, mode=0o700, exist_ok=True)
            continue
        os.makedirs(os.path.dirname(target), mode=0o700, exist_ok=True)
        handle = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400)
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)


def op_list_folder(path):
    try:
        files = list_folder(_u(path))
    except OSError as exc:
        emit({"error": str(exc)})
        return
    if files is None:
        emit({"missing": True})
        return
    emit({"files": files, "now": time.time()})


def op_remove_files(*paths):
    try:
        remove_files([_u(path) for path in paths])
    except OSError as exc:
        emit({"error": str(exc)})
        return
    emit({"ok": True})


def op_replace_tree(root, name, files_b64):
    try:
        files = json.loads(base64.b64decode(files_b64))
        replace_tree(_u(root), name, files)
    except (OSError, ValueError) as exc:
        emit({"error": str(exc)})
        return
    emit({"ok": True})


def op_remove_tree(path):
    try:
        remove_tree(_u(path))
    except OSError as exc:
        emit({"error": str(exc)})
        return
    emit({"ok": True})


def _cleared_from(head, parent_id):
    for line in head.split(b"\n")[:_HEADER_LINES]:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict) or record.get("type") != "derived-from":
            continue
        sessions = record.get("sessions")
        if isinstance(sessions, list) and any(
            isinstance(entry, dict)
            and entry.get("id") == parent_id
            and entry.get("via") == "clear"
            for entry in sessions
        ):
            return True
    return False


def find_clear_successors(root, pattern, parent_id, max_age_seconds):
    cutoff = time.time() - max_age_seconds
    found = []
    for path in _glob.glob(os.path.join(_u(root), pattern)):
        try:
            if os.stat(path).st_mtime < cutoff:
                continue
            with open(path, "rb") as fh:
                head = fh.read(_HEAD_BYTES)
        except OSError:
            continue
        if _cleared_from(head, parent_id):
            found.append(os.path.splitext(os.path.basename(path))[0])
    return sorted(found)


def op_find_clear_successors(root, pattern, parent_id, max_age_seconds):
    try:
        max_age = float(max_age_seconds)
    except (TypeError, ValueError):
        emit({"error": "max_age_seconds must be a number"})
        return
    emit({"ids": find_clear_successors(root, pattern, parent_id, max_age)})


def _entries(record):
    sessions = record.get("sessions")
    if not isinstance(sessions, list):
        return None
    return [
        [entry["id"], entry.get("via")]
        for entry in sessions
        if isinstance(entry, dict) and isinstance(entry.get("id"), str)
    ]


# Each ``derived-from`` record written under ``thread_id`` among ``lines``, which
# start at offset ``base``, as (offset just past it, entries). A Waypoint fork is a
# byte copy whose records carry the source's id, so it has none under its own.
def _own_records(lines, base, thread_id):
    offset = base
    for line in lines:
        offset += len(line) + 1
        if b"derived-from" not in line:
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if (
            isinstance(record, dict)
            and record.get("type") == "derived-from"
            and record.get("sessionId") == thread_id
        ):
            yield offset, _entries(record)


# The entries of the last own ``derived-from`` record in ``data``, which starts at
# offset ``base`` on a line boundary, as ``[id, via]`` pairs, or None; and where a
# copy's own records start: the offset just past the first, when a copied record
# comes before it.
def _lineage_in(data, base, thread_id):
    lineage = first = None
    for end, entries in _own_records(data.split(b"\n")[:-1], base, thread_id):
        first = first or end
        lineage = entries or lineage
    tag = _ANY_TAG.search(data)
    if first is not None and (tag is None or base + tag.start() >= first):
        first = None
    return lineage, first


# The last lineage in the end of the transcript, else the one the copy wrote when
# it started: its parents never change after that. A copy's copied records come
# before its own lineage, so an end that holds some has none to find yet. The
# search from the start only runs for a transcript that names itself, since a byte
# copy of a copy carries its source's id and has no record of its own to find.
# Returns the lineage and where a copy's own records start, each None when not
# found.
def own_lineage(path, thread_id):
    try:
        with open(path, "rb") as fh:
            start = max(0, fh.seek(0, 2) - _LINEAGE_TAIL_BYTES)
            fh.seek(start)
            window = fh.read()
            whole = start == 0
            if not whole:
                # The window may begin inside a line.
                cut = window.find(b"\n") + 1
                start, window = start + cut, window[cut:]
            lineage, boundary = _lineage_in(window, start, thread_id)
            if lineage is not None or whole or _ANY_TAG.search(window):
                return lineage, boundary
            fh.seek(0)
            head = fh.read(_HEAD_BYTES)
    except OSError:
        return None, None
    own = rb'"sessionId"\s*:\s*"' + re.escape(thread_id.encode("utf-8")) + rb'"'
    if not re.search(own, head):
        return None, None
    first = _first_own_record(path, thread_id)
    return (None, None) if first is None else (_entries(first[1]), first[0])


# The thread a transcript copies: its lineage's last entry other than itself (the
# CLI adds a ``compact`` edge to its own id), when the lineage records a followed
# edge to it.
def copy_parent(lineage, thread_id):
    others = [entry for entry in lineage or () if entry[0] != thread_id]
    if not others:
        return None
    parent = others[-1][0]
    followed = any(i == parent and via in FOLLOWED_COPY_VIAS for i, via in others)
    return parent if followed else None


# The first ``derived-from`` record under ``thread_id``, as (offset just past it,
# record), or None while it is not written. It marks where a copy's own records
# start, after the copied prefix, which can be large; the raw search parses only
# the lines holding the id.
def _first_own_record(path, thread_id):
    own = thread_id.encode("utf-8")
    offset = 0
    carry = b""
    try:
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(_BOUNDARY_CHUNK_BYTES)
                if not chunk:
                    return None
                data = carry + chunk
                base = offset - len(carry)
                offset += len(chunk)
                cut = data.rfind(b"\n") + 1
                carry = data[cut:]
                pos = 0
                while True:
                    hit = data.find(b'"derived-from"', pos, cut)
                    if hit < 0:
                        break
                    start = data.rfind(b"\n", 0, hit) + 1
                    end = data.find(b"\n", hit)
                    pos = end + 1
                    line = data[start:end]
                    if own not in line:
                        continue
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
                    if (
                        isinstance(record, dict)
                        and record.get("type") == "derived-from"
                        and record.get("sessionId") == thread_id
                    ):
                        return base + end + 1, record
    except OSError:
        return None


def copy_boundary(path, thread_id):
    found = _first_own_record(path, thread_id)
    return None if found is None else found[0]


def _find_thread_file(root, pattern, thread_id):
    folder = os.path.dirname(pattern)
    paths = _glob.glob(os.path.join(_u(root), folder, thread_id + ".jsonl"))
    if not paths:
        return None
    try:
        return max(paths, key=lambda path: os.stat(path).st_mtime)
    except OSError:
        return None


# Whether a transcript's head shows copied records: True for one, False once it
# shows a conversation record that is not, None while it shows neither (the first
# prompt may lie past the head, or not be written).
def copied_head(head):
    if _ANY_TAG.search(head):
        return True
    for line in head.split(b"\n")[:-1]:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict) and record.get("type") in ("user", "assistant"):
            return False
    return None


# The start of an open transcript: a small read, widened when it shows neither a
# copied nor an ordinary record.
def _read_head(fh):
    head = fh.read(_HEAD_BYTES)
    if len(head) == _HEAD_BYTES and copied_head(head) is None:
        head += fh.read(_COPY_HEAD_BYTES - len(head))
    return head


# The lineage is read unless the head shows the transcript is not a copy, since
# only a copy is one to follow.
def thread_lineage(root, pattern, thread_id):
    path = _find_thread_file(root, pattern, thread_id)
    if path is None:
        return {"found": False}
    try:
        with open(path, "rb") as fh:
            copied = copied_head(_read_head(fh))
    except OSError:
        return {"found": False}
    lineage, boundary = (
        (None, None) if copied is False else own_lineage(path, thread_id)
    )
    return {
        "found": True,
        "copied": copied,
        "lineage": lineage,
        "boundary": boundary,
    }


# Only transcripts written after the parent are candidates, since a copy is. Never
# raises.
def find_copy_successors(root, pattern, parent_id):
    parent_path = _find_thread_file(root, pattern, parent_id)
    if parent_path is None:
        return []
    try:
        since = os.stat(parent_path).st_mtime
    except OSError:
        return []
    tag = re.compile(
        rb'"forkedFrom"\s*:\s*\{[^}]*"sessionId"\s*:\s*"'
        + re.escape(parent_id.encode("utf-8"))
        + rb'"'
    )
    found = []
    for path in _glob.glob(os.path.join(os.path.dirname(parent_path), "*.jsonl")):
        candidate = os.path.splitext(os.path.basename(path))[0]
        try:
            mtime = os.stat(path).st_mtime
            if mtime <= since:
                continue
            with open(path, "rb") as fh:
                head = _read_head(fh)
        except OSError:
            continue
        if not tag.search(head):
            continue
        # A fork or a /clear successor writes its lineage first, so the head
        # settles it; a copy's sits after the copied records.
        lineage, boundary = _lineage_in(head, 0, candidate)
        if lineage is None:
            lineage, boundary = own_lineage(path, candidate)
        if copy_parent(lineage, candidate) == parent_id:
            found.append({"id": candidate, "mtime": mtime, "boundary": boundary})
    return found


def op_find_copy_successors(root, pattern, parent_id):
    emit({"copies": find_copy_successors(root, pattern, parent_id)})


def op_copy_boundary(path, thread_id):
    emit({"offset": copy_boundary(_u(path), thread_id)})


def op_read_range(path, offset, limit):
    # Bounded, read-only tail: seek to ``offset`` and read at most ``limit``
    # bytes of a regular file, returning the file's size and stable identity
    # (device, inode) so the caller can detect truncation/replacement. Bytes
    # travel only inside ``data_b64`` — nothing raw is ever printed.
    p = _u(path)
    try:
        want_offset = max(0, int(offset))
        want_limit = max(0, int(limit))
    except (TypeError, ValueError):
        emit({"error": "offset and limit must be integers"})
        return
    try:
        st = os.stat(p)
        if not _stat.S_ISREG(st.st_mode):
            emit({"error": "not a regular file: " + p})
            return
        if want_limit == 0:
            data = b""
        else:
            with open(p, "rb") as fh:
                # Describe the file the bytes come from: the path can be renamed
                # and reused between the stat and the open.
                st = os.fstat(fh.fileno())
                fh.seek(want_offset)
                data = fh.read(want_limit)
    except FileNotFoundError:
        emit({"missing": True})
        return
    except OSError as exc:
        emit({"error": str(exc)})
        return
    emit(
        {
            "size": st.st_size,
            "device": st.st_dev,
            "inode": st.st_ino,
            "mtime_ns": st.st_mtime_ns,
            "data_b64": base64.b64encode(data).decode("ascii"),
        }
    )


def _whole_lines(path):
    """The length of ``path`` up to and including its last newline."""
    with open(path, "rb") as handle:
        end = handle.seek(0, os.SEEK_END)
        while end:
            start = max(0, end - 64 * 1024)
            handle.seek(start)
            newline = handle.read(end - start).rfind(b"\n")
            if newline >= 0:
                return start + newline + 1
            end = start
    return 0


def _write_whole(dst, chunks):
    """Write ``chunks`` to ``dst``, readable by its owner only, whole or not at
    all."""
    partial = dst + ".partial"
    fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as target:
            target.writelines(chunks)
        os.replace(partial, dst)
    except BaseException:
        if os.path.exists(partial):
            os.remove(partial)
        raise


def _first_bytes(path, length):
    """The first ``length`` bytes of ``path``, in chunks."""
    with open(path, "rb") as source:
        remaining = length
        while remaining:
            chunk = source.read(min(remaining, 1024 * 1024))
            if not chunk:
                raise OSError("the file is shorter than " + str(length))
            yield chunk
            remaining -= len(chunk)


def copy_prefix(src, dst, length):
    """Write the first ``length`` bytes of ``src`` (-1: all its whole lines) to
    ``dst``."""
    if length < 0:
        length = _whole_lines(src)
    _write_whole(dst, _first_bytes(src, length))


# The records of a Claude transcript that ``parentUuid`` chains together.
CHAIN_TYPES = ("user", "assistant", "system", "attachment")
_THINKING = ("thinking", "redacted_thinking")


class TranscriptFormatError(ValueError):
    """A transcript that is not in the format this file knows."""


def copy_range(src, dst, start, end):
    """Write the conversation the Claude transcript at ``src`` holds from byte
    ``start`` to byte ``end`` (-1: its last whole line) to ``dst``, as a
    conversation of its own.

    The first record starts the chain, a record whose parent is left out hangs
    from the one before it, and thinking is dropped: the API ties a thinking
    block to what came before it."""
    with open(src, "rb") as source:
        source.seek(start)
        data = source.read() if end < 0 else source.read(end - start)
    lines = data[: data.rfind(b"\n") + 1].splitlines(keepends=True)
    _write_whole(dst, _rechained(lines))


def _rechained(lines):
    """``lines`` with their chain closed over what is not among them."""
    out = []
    # A dropped record's id, and what hung it.
    gone: dict[str, str | None] = {}
    kept: set[str] = set()
    last = None
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            raise TranscriptFormatError("a record is not JSON") from None
        if not isinstance(record, dict) or record.get("type") not in CHAIN_TYPES:
            out.append(line)
            continue
        if "uuid" not in record:
            out.append(line)
            continue
        uuid, parent = record["uuid"], record.get("parentUuid")
        if (
            not isinstance(uuid, str)
            or "parentUuid" not in record
            or not (parent is None or isinstance(parent, str))
        ):
            raise TranscriptFormatError("a record is not chained as expected")
        if not kept and record["type"] != "user":
            raise TranscriptFormatError("the copy does not start at a message")
        hung = parent
        while hung in gone:
            hung = gone[hung]
        if hung not in kept:
            hung = last
        changed = hung != parent
        if record["type"] == "assistant":
            message = record.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if not isinstance(message, dict) or not isinstance(content, list):
                raise TranscriptFormatError("a reply is not a list of blocks")
            said = [
                block
                for block in content
                if not isinstance(block, dict) or block.get("type") not in _THINKING
            ]
            if not said:
                gone[uuid] = hung
                continue
            if len(said) != len(content):
                record["message"] = dict(message, content=said)
                changed = True
        record["parentUuid"] = hung
        kept.add(uuid)
        if not record.get("isSidechain"):
            last = uuid
        if changed:
            text = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
            line = text.encode() + b"\n"
        out.append(line)
    if not kept:
        raise TranscriptFormatError("the copy holds no message")
    return out


def _compaction_in(line):
    """The timestamp of a main conversation's compaction record, else None."""
    if b"compact_boundary" not in line:
        return None
    try:
        record = json.loads(line)
    except ValueError:
        return None
    if (
        not isinstance(record, dict)
        or record.get("type") != "system"
        or record.get("subtype") != "compact_boundary"
        or record.get("isSidechain")
    ):
        return None
    return str(record.get("timestamp") or "")


def _lines_from_end(path, chunk_bytes, limit=None):
    """The lines of the file at ``path``, the last first, reading back from its
    end, or from ``limit`` bytes into it, a chunk at a time."""
    with open(path, "rb") as fh:
        end = fh.seek(0, os.SEEK_END)
        if limit is not None:
            end = min(end, limit)
        # The start of the line the chunk after this one began in the middle of.
        rest = b""
        while end > 0:
            start = max(0, end - chunk_bytes)
            fh.seek(start)
            lines = (fh.read(end - start) + rest).split(b"\n")
            rest = lines.pop(0) if start > 0 else b""
            yield from reversed(lines)
            end = start


def last_compaction(path, chunk_bytes=4 * 1024 * 1024):
    """The timestamp of the last compaction of the transcript at ``path``, else
    None, reading back from its end only as far as that compaction."""
    for line in _lines_from_end(path, chunk_bytes):
        stamp = _compaction_in(line)
        if stamp is not None:
            return stamp
    return None


def last_compacted(path, chunk_bytes=4 * 1024 * 1024, limit=None):
    """What the last ``compacted`` record of the Codex rollout at ``path`` holds,
    else None, reading back from its end, or from ``limit`` bytes into it, only as
    far as that record."""
    for line in _lines_from_end(path, chunk_bytes, limit):
        if b'"compacted"' not in line:
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict) or record.get("type") != "compacted":
            continue
        payload = record.get("payload")
        return payload if isinstance(payload, dict) else None
    return None


def op_copy_prefix(src, dst, length):
    try:
        copy_prefix(_u(src), _u(dst), int(length))
    except (OSError, ValueError) as exc:
        emit({"error": str(exc)})
        return
    emit({"ok": True})


def op_copy_range(src, dst, start, end):
    try:
        copy_range(_u(src), _u(dst), int(start), int(end))
    except (OSError, ValueError) as exc:
        emit({"error": str(exc), "format": isinstance(exc, TranscriptFormatError)})
        return
    emit({"ok": True})


def op_remove(path):
    try:
        os.remove(_u(path))
    except FileNotFoundError:
        pass
    except OSError as exc:
        emit({"error": str(exc)})
        return
    emit({"ok": True})


def op_last_compaction(path):
    try:
        emit({"compaction": last_compaction(_u(path))})
    except OSError as exc:
        emit({"error": str(exc)})


def op_last_compacted(path, limit=None):
    try:
        end = None if limit is None else int(limit)
        emit({"payload": last_compacted(_u(path), limit=end)})
    except OSError as exc:
        emit({"error": str(exc)})


def op_expanduser(path):
    # Resolve ``~`` against the remote home so the caller's policy logic
    # (relative_to, symlink-target comparison) works with absolute paths that
    # match what glob/symlink produce on this host.
    emit({"path": os.path.expanduser(path)})


OPS: dict[str, Callable[..., None]] = {
    "exists": op_exists,
    "is_dir": op_is_dir,
    "is_symlink": op_is_symlink,
    "readlink": op_readlink,
    "listdir": op_listdir,
    "size": op_size,
    "starts_with": op_starts_with,
    "mkdir": op_mkdir,
    "chmod": op_chmod,
    "rmdir": op_rmdir,
    "symlink": op_symlink,
    "copy_file": op_copy_file,
    "glob": op_glob,
    "glob_stat": op_glob_stat,
    "read_range": op_read_range,
    "list_folder": op_list_folder,
    "remove_files": op_remove_files,
    "replace_tree": op_replace_tree,
    "remove_tree": op_remove_tree,
    "find_clear_successors": op_find_clear_successors,
    "find_copy_successors": op_find_copy_successors,
    "copy_boundary": op_copy_boundary,
    "copy_prefix": op_copy_prefix,
    "copy_range": op_copy_range,
    "remove": op_remove,
    "last_compaction": op_last_compaction,
    "last_compacted": op_last_compacted,
    "expanduser": op_expanduser,
}


def main():
    if len(sys.argv) < 2:
        emit({"error": "missing op"})
        return
    op, args = sys.argv[1], sys.argv[2:]
    handler = OPS.get(op)
    if handler is None:
        emit({"error": "unknown op: " + op})
        return
    try:
        handler(*args)
    except TypeError:
        emit({"error": "wrong number of arguments for op: " + op})


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001
        emit({"error": "internal: " + repr(exc)})
