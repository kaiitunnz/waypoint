"""Remote filesystem helper for RemoteTranscriptFilesystem.

Designed to be piped to ``python3 -`` over SSH on a remote launch target
(model: ``claude_code/remote_probe_script.py``). The operation and its
arguments travel as trailing argv after the ``-`` (stdin carries only this
script's own source), since stdin is already spent on the script body. Prints
one sentinel-framed JSON line to stdout describing the result.

Stdlib-only; targets Python 3.8+ so it runs on most pre-installed remote
interpreters without a virtualenv.

Output schema (always one line, ``SENTINEL`` immediately followed by JSON,
``\\n``-terminated) — query ops:

    {"exists": bool}
    {"is_dir": bool}
    {"is_symlink": bool}
    {"target": str} | {"error": str}            # readlink
    {"entries": [str, ...]} | {"error": str}    # listdir
    {"paths": [str, ...]}                       # glob
    {"files": [[str, int, int], ...]}           # glob_stat: path, size, mtime_ns
      | {"error": str}
    {"ids": [str, ...]} | {"error": str}        # find_clear_successors
    {"copies": [{"id": str, "mtime": float}, ...]}   # find_copy_successors
    {"found": false} | {"found": true, "path": str,  # thread_lineage
     "mtime": float, "copied": bool | null, "lineage": [[str, str], ...] | null}
    {"size": int, "device": int, "inode": int,  # read_range
     "data_b64": str} | {"missing": true} | {"error": str}

and mutating ops (mkdir, chmod, rmdir, symlink, copy_file):

    {"ok": true} | {"error": str}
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
import time
from collections.abc import Callable

SENTINEL = "__WP_FS_BEGIN__"
# A Claude transcript's ``derived-from`` link sits in its first few records.
_HEADER_LINES = 16
_HEADER_BYTES = 64 * 1024
# The ``derived-from`` edges that make a transcript a copy to follow: the one
# an account copy and a terminal ``/branch`` write. A native fork writes
# ``fork`` alone and a ``/clear`` writes ``clear``.
FOLLOWED_COPY_VIAS = ("branch",)
# A copy's copied records are tagged ``forkedFrom`` from its first lines, so its
# head names the parent. Bounded: a first record bigger than this hides it.
_COPY_HEAD_BYTES = 1024 * 1024
_ANY_TAG = re.compile(rb'"forkedFrom"\s*:')
# Bounds the scan for ``derived-from`` records, which sit after the copied prefix.
_LINEAGE_SCAN_BYTES = 64 * 1024 * 1024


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


def op_copy_file(src, dst, mode):
    try:
        shutil.copy2(_u(src), _u(dst))
        os.chmod(_u(dst), int(mode))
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
                head = fh.read(_HEADER_BYTES)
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


def own_lineage(path, thread_id):
    """The lineage a transcript records for itself: the entries of the last
    ``derived-from`` record written under ``thread_id``, as ``[id, via]`` pairs,
    or ``None`` when it has none. A byte copy of another transcript (a Waypoint
    fork) carries that transcript's records, written under its id."""
    lineage = None
    scanned = 0
    try:
        with open(path, "rb") as fh:
            for line in fh:
                scanned += len(line)
                if scanned > _LINEAGE_SCAN_BYTES:
                    break
                if b"derived-from" not in line:
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if (
                    not isinstance(record, dict)
                    or record.get("type") != "derived-from"
                    or record.get("sessionId") != thread_id
                    or not isinstance(record.get("sessions"), list)
                ):
                    continue
                lineage = [
                    [entry["id"], entry.get("via")]
                    for entry in record["sessions"]
                    if isinstance(entry, dict) and isinstance(entry.get("id"), str)
                ]
    except OSError:
        return None
    return lineage


def copy_parent(lineage):
    """The thread a transcript is a copy of, from its lineage, or ``None``: its
    last entry names the parent and records a followed edge to it."""
    if not lineage:
        return None
    parent = lineage[-1][0]
    for entry_id, via in lineage:
        if entry_id == parent and via in FOLLOWED_COPY_VIAS:
            return parent
    return None


def _find_thread_file(root, pattern, thread_id):
    folder = os.path.dirname(pattern)
    paths = _glob.glob(os.path.join(_u(root), folder, thread_id + ".jsonl"))
    if not paths:
        return None
    try:
        return max(paths, key=lambda path: os.stat(path).st_mtime)
    except OSError:
        return None


def copied_head(head):
    """Whether a transcript's head shows copied records: ``True`` for one,
    ``False`` once it shows a conversation record that is not, ``None`` while it
    shows neither (the first prompt may lie past the head, or not be written)."""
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


def thread_lineage(root, pattern, thread_id):
    """``{"path", "mtime", "copied", "lineage"}`` for a thread's transcript, or
    ``None`` when it has none. ``copied`` is :func:`copied_head`'s answer, and the
    lineage is read unless it is ``False``, since only a copy is one to follow.
    ``pattern`` is the transcript glob, as for the clear lookup."""
    path = _find_thread_file(root, pattern, thread_id)
    if path is None:
        return None
    try:
        mtime = os.stat(path).st_mtime
        with open(path, "rb") as fh:
            copied = copied_head(fh.read(_COPY_HEAD_BYTES))
    except OSError:
        return None
    lineage = None if copied is False else own_lineage(path, thread_id)
    return {"path": path, "mtime": mtime, "copied": copied, "lineage": lineage}


def find_copy_successors(root, pattern, parent_id):
    """The copies of ``parent_id``, newest written first: transcripts in the
    parent's own project folder, written after the parent, that tag their copied
    records with the parent and record a followed edge to it. Never raises."""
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
        if candidate == parent_id:
            continue
        try:
            mtime = os.stat(path).st_mtime
            if mtime <= since:
                continue
            with open(path, "rb") as fh:
                head = fh.read(_COPY_HEAD_BYTES)
        except OSError:
            continue
        if tag.search(head) and copy_parent(own_lineage(path, candidate)) == parent_id:
            found.append({"id": candidate, "mtime": mtime})
    return sorted(found, key=lambda entry: entry["mtime"], reverse=True)


def op_thread_lineage(root, pattern, thread_id):
    info = thread_lineage(root, pattern, thread_id)
    emit({"found": False} if info is None else dict(info, found=True))


def op_find_copy_successors(root, pattern, parent_id):
    emit({"copies": find_copy_successors(root, pattern, parent_id)})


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
            "data_b64": base64.b64encode(data).decode("ascii"),
        }
    )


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
    "mkdir": op_mkdir,
    "chmod": op_chmod,
    "rmdir": op_rmdir,
    "symlink": op_symlink,
    "copy_file": op_copy_file,
    "glob": op_glob,
    "glob_stat": op_glob_stat,
    "read_range": op_read_range,
    "find_clear_successors": op_find_clear_successors,
    "find_copy_successors": op_find_copy_successors,
    "thread_lineage": op_thread_lineage,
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
