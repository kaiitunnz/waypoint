"""Which Codex threads continue another thread's history.

A thread forked from another can write a rollout that holds only what follows,
and names the thread it continues in its first record. Deleting that thread
leaves the fork unable to resume, so a delete asks first. A check that cannot
read every rollout raises ``ThreadCheckError``.
"""

import os
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path

from waypoint.backends.base import ContinuingThread, ThreadCheckError
from waypoint.backends.codex.forking import RolloutFormatError, history_base
from waypoint.launch_targets import SshLaunchTargetConfig

_SESSIONS = "sessions"
_ARCHIVE = "archived_sessions"
# Where a Codex home keeps rollouts.
_STORES = (_SESSIONS, _ARCHIVE)
_ROLLOUT_PREFIX = "rollout-"
_ROLLOUT_SUFFIX = ".jsonl"
# Compressed rollouts, whose first record cannot be read here.
_COMPRESSED_SUFFIX = ".jsonl.zst"
_THREAD_ID_LENGTH = 36
_UNREADABLE = "__WP_UNREADABLE__"
_CHECKED = "__WP_CHECKED__"


def local_continuations(
    home: Path, thread_id: str, others: Sequence[Path] = ()
) -> list[ContinuingThread]:
    """The threads under the Codex ``home`` that continue ``thread_id``, and those
    archived in any of ``others`` that shares its ``sessions``. Blocking."""
    found: list[ContinuingThread] = []
    stores = {(home / store).resolve(): home / store for store in _STORES}
    for other in others:
        try:
            if not (other / _SESSIONS).samefile(home / _SESSIONS):
                continue
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise ThreadCheckError(f"cannot look into {other}: {exc.strerror}") from exc
        stores.setdefault((other / _ARCHIVE).resolve(), other / _ARCHIVE)
    for path in _rollouts(stores.values()):
        try:
            with path.open("rb") as handle:
                first = handle.readline()
        except OSError as exc:
            raise ThreadCheckError(f"cannot read {path}: {exc.strerror}") from exc
        if _continues(str(path), first, thread_id):
            found.append(_continuing(path))
    return found


def _rollouts(stores: Iterable[Path]) -> Iterator[Path]:
    def fail(exc: OSError) -> None:
        raise ThreadCheckError(f"cannot list {exc.filename}: {exc.strerror}") from exc

    for top in stores:
        try:
            top.stat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            fail(exc)
        for folder, _, names in os.walk(top, onerror=fail, followlinks=True):
            for name in names:
                if not name.startswith(_ROLLOUT_PREFIX):
                    continue
                if name.endswith(_COMPRESSED_SUFFIX):
                    raise ThreadCheckError(
                        f"cannot read the compressed thread file {Path(folder) / name}"
                    )
                if name.endswith(_ROLLOUT_SUFFIX):
                    yield Path(folder) / name


def _continues(path: str, first: bytes, thread_id: str) -> bool:
    """Whether the rollout with the ``first`` record continues ``thread_id``."""
    if thread_id.encode() not in first:
        return False
    try:
        base = history_base([first])
    except RolloutFormatError as exc:
        raise ThreadCheckError(f"cannot read {path}: {exc}") from exc
    return base is not None and base.thread_id == thread_id


def _continuing(rollout: Path) -> ContinuingThread:
    thread_id = rollout.name.removesuffix(_ROLLOUT_SUFFIX)[-_THREAD_ID_LENGTH:]
    return ContinuingThread(thread_id, archived=rollout.parent.name == _ARCHIVE)


def _remote_command(thread_id: str) -> str:
    """Print the path and first record of each rollout on the host whose first
    record mentions ``thread_id``, then ``_CHECKED``. One ``awk`` reads them all.
    What cannot be read is printed with its error, and ``_UNREADABLE``."""
    stores = " ".join(f'"$h/{store}"' for store in _STORES)
    first_record = 'FNR == 1 { if (index($0, id)) print FILENAME "\\t" $0; nextfile }'
    return f"""h="${{CODEX_HOME:-$HOME/.codex}}"
for d in {stores}; do
  [ -e "$d" ] || continue
  find -L "$d" -name '{_ROLLOUT_PREFIX}*{_COMPRESSED_SUFFIX}' \\
    -exec echo "{_UNREADABLE}" {{}} "is compressed" \\;
  find -L "$d" ! -type d -name '{_ROLLOUT_PREFIX}*{_ROLLOUT_SUFFIX}' \\
    -exec awk -v id={thread_id} '{first_record}' {{}} + 2>&1 ||
    echo "{_UNREADABLE}"
done
echo {_CHECKED}"""


async def remote_continuations(
    target: SshLaunchTargetConfig, thread_id: str
) -> list[ContinuingThread]:
    """``local_continuations`` of the Codex home on ``target``. ``thread_id`` must
    be a UUID, as it goes into the command."""
    output = await target.ssh_capture(_remote_command(thread_id))
    # A record can hold U+2028, which is not the end of a line here.
    lines = output.removesuffix("\n").split("\n")
    if lines[-1] != _CHECKED:
        raise ThreadCheckError(f"{target.name} did not answer")
    found: list[ContinuingThread] = []
    errors: list[str] = []
    for line in lines[:-1]:
        path, tab, first = line.partition("\t")
        if line.startswith(_UNREADABLE):
            said = line.removeprefix(_UNREADABLE).strip() or "".join(errors[:1])
            raise ThreadCheckError(f"{target.name} cannot read a thread file: {said}")
        if not tab:
            errors.append(line)
        elif _continues(path, first.encode(), thread_id):
            found.append(_continuing(Path(path)))
    return found
