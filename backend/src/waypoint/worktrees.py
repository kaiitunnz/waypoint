"""Git worktrees for sessions: made for a launch, discarded when it fails, and
removed with the session. Every function runs git and blocks."""

import logging
import os
import subprocess
import tempfile
from contextlib import suppress
from pathlib import Path
from typing import IO, NamedTuple

from waypoint.schemas import WorktreeSpec

log = logging.getLogger("waypoint.worktrees")


class WorktreeError(ValueError):
    """Why a worktree cannot be made, as one sentence for the caller."""


class Worktree(NamedTuple):
    """A worktree made for a launch."""

    # The worktree's folder.
    path: str
    # The top folder of the checkout it was made from.
    repo_root: str
    # The new branch it has checked out.
    branch: str
    # The commit the branch was made at.
    commit: str


def make_worktree(spec: WorktreeSpec, folder: Path | None) -> Worktree:
    """Make ``spec``'s worktree on a new branch, in ``folder``, or beside the
    repository where there is none."""
    repo = Path(spec.repo).expanduser()
    if not repo.is_dir():
        raise WorktreeError(f"{repo} is not a folder on the server")
    if (root := _capture(str(repo), "rev-parse", "--show-toplevel")) is None:
        raise WorktreeError(f"{repo} is not in a git repository")
    branch = spec.branch
    # It expands `@{-1}` to a name, so the output has to match as well.
    if _capture(root, "check-ref-format", "--branch", branch) != branch:
        raise WorktreeError(f"{branch!r} is not a valid branch name")
    if _branch_commit(root, branch) is not None:
        raise WorktreeError(f"branch {branch!r} already exists")
    base = spec.base or _capture(root, "rev-parse", "--abbrev-ref", "HEAD") or "main"
    if (commit := _resolve_commit(root, base)) is None:
        raise WorktreeError(f"base {base!r} does not exist")
    parent = Path(root).parent if folder is None else folder.resolve()
    path = str(parent / f"{Path(root).name}-{branch.replace('/', '-')}")
    if os.path.lexists(path):
        raise WorktreeError(f"{path} already exists")
    if path in _registered_worktrees(root):
        raise WorktreeError(
            f"{path} is still registered as a worktree of {root} although the "
            "folder is gone; `git worktree prune` there clears it"
        )
    if folder is not None:
        try:
            parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise WorktreeError(
                f"cannot make the worktree folder {folder}: {exc.strerror}"
            ) from exc
    # Git creates a branch only where there is none, so from here on the branch
    # is known to be this attempt's, and safe to delete.
    created = _run(root, "branch", "--", branch, base)
    if created.returncode != 0:
        raise WorktreeError(f"git branch failed: {_reason(created)}")
    made = Worktree(path, root, branch, _branch_commit(root, branch) or commit)
    added = _add_worktree(root, path, branch)
    if added.returncode != 0:
        # A failed hook leaves the worktree too.
        discard_worktree(made)
        raise WorktreeError(f"git worktree add failed: {_reason(added)}")
    return made


def discard_worktree(worktree: Worktree) -> None:
    """Undo a launch's worktree: remove it, and its branch while that is still
    at the commit it was made at."""
    root, branch = worktree.repo_root, worktree.branch
    if _registered_worktrees(root).get(os.path.realpath(worktree.path)) == branch:
        removed = _run(root, "worktree", "remove", "--force", worktree.path)
        if removed.returncode != 0:
            log.warning("could not remove %s: %s", worktree.path, _reason(removed))
    if _branch_commit(root, branch) == worktree.commit:
        deleted = _run(root, "branch", "-D", branch)
        if deleted.returncode != 0:
            log.warning("could not delete branch %s: %s", branch, _reason(deleted))


def remove_worktree(worktree_path: str, *, prune_branches: bool) -> None:
    """Remove a session's worktree and, where safe, its branch.

    The branch and the main repo root are captured from the live worktree
    *before* removal so cleanup needs no stored branch name and never
    stats a path git already deleted. ``git branch -d`` (the default)
    refuses unmerged branches, protecting a worker reaped before its work
    merged; ``prune_branches`` upgrades to ``-D`` for crew teardown where
    the branches are meant to be discarded. Only the branch the worktree
    owned is ever touched, and a branch checked out elsewhere is left for
    git to refuse.
    """
    branch = _capture(worktree_path, "rev-parse", "--abbrev-ref", "HEAD")
    common_dir = _common_dir(worktree_path)
    repo_root = str(Path(common_dir).parent) if common_dir else None
    # Drive the removal (and branch delete) from the main worktree, not the
    # server's cwd which may sit outside this session's repo.
    remove_cmd = ["git", "worktree", "remove", "--force", worktree_path]
    if repo_root is not None:
        remove_cmd[1:1] = ["-C", repo_root]
    with suppress(Exception):
        subprocess.run(remove_cmd, check=False)
    if branch is None or branch == "HEAD" or repo_root is None:
        return
    flag = "-D" if prune_branches else "-d"
    with suppress(Exception):
        subprocess.run(
            ["git", "-C", repo_root, "branch", flag, branch],
            capture_output=True,
            check=False,
        )


def _registered_worktrees(repo_root: str) -> dict[str, str | None]:
    """The branch each registered worktree of a repository has checked out, by
    folder."""
    listed = _capture(repo_root, "worktree", "list", "--porcelain") or ""
    found: dict[str, str | None] = {}
    for entry in listed.split("\n\n"):
        fields = dict(line.partition(" ")[::2] for line in entry.splitlines())
        if path := fields.get("worktree"):
            ref = fields.get("branch", "")
            found[os.path.realpath(path)] = ref.removeprefix("refs/heads/") or None
    return found


def _common_dir(cwd: str) -> str | None:
    return _capture(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")


def _branch_commit(repo_root: str, branch: str) -> str | None:
    return _resolve_commit(repo_root, f"refs/heads/{branch}")


def _resolve_commit(repo_root: str, revision: str) -> str | None:
    return _capture(
        repo_root,
        "rev-parse",
        "--verify",
        "--quiet",
        "--end-of-options",
        f"{revision}^{{commit}}",
    )


def _capture(cwd: str, *args: str) -> str | None:
    """The output of a git command, or ``None`` where it fails or says nothing."""
    try:
        result = _run(cwd, *args)
    except WorktreeError:
        return None
    if result.returncode != 0:
        return None
    return (result.stdout or "").strip() or None


def _add_worktree(
    repo_root: str, path: str, branch: str
) -> subprocess.CompletedProcess[str]:
    # A hook may leave a process running, which would hold a pipe open, and the
    # result with it, until that ends.
    with tempfile.TemporaryFile("w+", errors="replace") as output:
        result = _run(repo_root, "worktree", "add", "--", path, branch, log_to=output)
        output.seek(0)
        result.stderr = output.read()
    return result


def _run(
    cwd: str, *args: str, log_to: IO[str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Run git in ``cwd``, capturing what it prints, or writing it to ``log_to``."""
    output = subprocess.PIPE if log_to is None else log_to
    try:
        return subprocess.run(
            ["git", "-C", cwd, *args],
            stdout=output,
            stderr=output,
            text=True,
            errors="replace",
            stdin=subprocess.DEVNULL,
            # Nobody can answer a prompt, as one from a large file filter.
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            check=False,
        )
    except OSError as exc:
        raise WorktreeError(f"cannot run git: {exc.strerror}") from exc


def _reason(result: subprocess.CompletedProcess[str]) -> str:
    """The line of a failed git command that says why."""
    lines = [line.strip() for line in result.stderr.splitlines() if line.strip()]
    for line in lines:
        for prefix in ("fatal: ", "error: "):
            if line.startswith(prefix):
                return line.removeprefix(prefix)
    return lines[-1] if lines else f"exit status {result.returncode}"
