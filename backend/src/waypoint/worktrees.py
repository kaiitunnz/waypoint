"""Git worktrees for sessions: made for a launch, discarded when the launch
fails before its agent starts, and removed with the session. Every function
runs git and blocks."""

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

    def __init__(self, message: str, *, about_repository: bool = False) -> None:
        super().__init__(message)
        # A refusal to do with reaching the repository, which a launch on an SSH
        # target reports as worktrees being made on the server.
        self.about_repository = about_repository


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
        raise WorktreeError(
            f"{repo} is not a folder on the server", about_repository=True
        )
    if (root := _capture(str(repo), "rev-parse", "--show-toplevel")) is None:
        raise WorktreeError(f"{repo} is not in a git repository", about_repository=True)
    branch = spec.branch
    # It expands `@{-1}` to a name, so the output has to match as well.
    if _capture(root, "check-ref-format", "--branch", branch) != branch:
        raise WorktreeError(f"{branch!r} is not a valid branch name")
    if _branch_commit(root, branch) is not None:
        raise WorktreeError(f"branch {branch!r} already exists")
    base = spec.base
    if base is None:
        base = _capture(root, "rev-parse", "--abbrev-ref", "HEAD") or "main"
    if (commit := _resolve_commit(root, base)) is None:
        raise WorktreeError(f"base {base!r} does not exist")
    parent = Path(root).parent if folder is None else folder.resolve()
    path = str(parent / f"{Path(root).name}-{branch.replace('/', '-')}")
    if folder is not None:
        try:
            parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise WorktreeError(
                f"cannot make the worktree folder {folder}: {exc.strerror}"
            ) from exc
    try:
        # Only one launch can make the folder, and git accepts an existing
        # empty folder, so making it reserves it.
        os.mkdir(path)
    except FileExistsError as exc:
        raise WorktreeError(f"{path} already exists") from exc
    except OSError as exc:
        raise WorktreeError(
            f"cannot make the worktree folder {path}: {exc.strerror}"
        ) from exc
    try:
        if path in _registered_worktrees(root):
            raise WorktreeError(
                f"{path} is still registered as a worktree of {root} although the "
                "folder is gone; `git worktree prune` there clears it"
            )
        return _create(root, path, branch, base, commit)
    except BaseException:
        # From the mkdir on the empty folder is this launch's to remove.
        with suppress(OSError):
            os.rmdir(path)
        raise


def _create(root: str, path: str, branch: str, base: str, commit: str) -> Worktree:
    # Git creates a branch only where there is none, so from here on the branch
    # is known to be this attempt's, and safe to delete.
    created = _run(root, "branch", "--", branch, base)
    if created.returncode != 0:
        raise WorktreeError(f"git branch failed: {_reason(created)}")
    try:
        tip = _branch_commit(root, branch) or commit
    except WorktreeError:
        tip = commit
    made = Worktree(path, root, branch, tip)
    try:
        added = _add_worktree(root, path, branch)
    except OSError as exc:
        discard_worktree(made)
        raise WorktreeError(f"git worktree add failed: {exc.strerror or exc}") from exc
    except WorktreeError:
        discard_worktree(made)
        raise
    if added.returncode != 0:
        # A failed hook leaves the worktree too.
        discard_worktree(made)
        raise WorktreeError(f"git worktree add failed: {_reason(added)}")
    return made


def discard_worktree(worktree: Worktree) -> None:
    """Undo a launch's worktree: remove it, its branch while that is still at
    the commit it was made at, and the empty folder it reserved. Best effort: a
    failure is logged."""
    try:
        _discard(worktree)
    finally:
        # Nothing but an empty folder goes this way.
        with suppress(OSError):
            os.rmdir(worktree.path)


def _discard(worktree: Worktree) -> None:
    root, branch = worktree.repo_root, worktree.branch
    try:
        registered = _registered_worktrees(root)
    except WorktreeError as exc:
        log.warning("could not list the worktrees of %s: %s", root, exc)
        registered = {}
    if registered.get(os.path.realpath(worktree.path)) == branch:
        try:
            removed = _run(root, "worktree", "remove", "--force", worktree.path)
        except WorktreeError as exc:
            log.warning("could not remove %s: %s", worktree.path, exc)
        else:
            if removed.returncode != 0:
                log.warning("could not remove %s: %s", worktree.path, _reason(removed))
    try:
        at = _branch_commit(root, branch)
    except WorktreeError as exc:
        log.warning("could not read branch %s: %s", branch, exc)
        return
    if at != worktree.commit:
        return
    try:
        deleted = _run(root, "branch", "-D", branch)
    except WorktreeError as exc:
        log.warning("could not delete branch %s: %s", branch, exc)
    else:
        if deleted.returncode != 0:
            log.warning("could not delete branch %s: %s", branch, _reason(deleted))


def remove_worktree(worktree_path: str, *, prune_branches: bool) -> None:
    """Remove a session's worktree and, where safe, its branch.

    The branch and the git common directory are captured from the live worktree
    *before* removal so cleanup needs no stored branch name and never stats a
    path git already deleted. Git then runs on that directory, not on the
    server's cwd or the folder above it, which can belong to another repository
    as a submodule's does. ``git branch -d`` (the default) refuses unmerged
    branches, protecting a worker reaped before its work merged;
    ``prune_branches`` upgrades to ``-D`` for crew teardown where the branches
    are meant to be discarded. Only the branch the worktree owned is ever
    touched, and a branch checked out elsewhere is left for git to refuse.
    """
    try:
        branch = _capture(worktree_path, "rev-parse", "--abbrev-ref", "HEAD")
        common_dir = _common_dir(worktree_path)
    except WorktreeError:
        # git cannot run, so there is nothing it could remove.
        return
    with suppress(Exception):
        _run(
            worktree_path if common_dir is not None else None,
            "worktree",
            "remove",
            "--force",
            worktree_path,
            git_dir=common_dir,
        )
    if branch is None or branch == "HEAD" or common_dir is None:
        return
    flag = "-D" if prune_branches else "-d"
    with suppress(Exception):
        _run(worktree_path, "branch", flag, branch, git_dir=common_dir)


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
    """The output of a git command, or ``None`` where it fails or says nothing.

    Raises ``WorktreeError`` where git cannot run at all."""
    result = _run(cwd, *args)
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
        said = output.read()
    return subprocess.CompletedProcess(result.args, result.returncode, said, said)


def _run(
    cwd: str | None,
    *args: str,
    log_to: IO[str] | None = None,
    git_dir: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run git on the repository at ``git_dir``, or in ``cwd`` where that is
    unset, capturing what it prints, or writing it to ``log_to``.

    ``git_dir`` names the repository's git directory directly, without a working
    folder above it that may belong to another repository."""
    if git_dir is not None:
        command = ["git", f"--git-dir={git_dir}", *args]
    elif cwd is not None:
        command = ["git", "-C", cwd, *args]
    else:
        command = ["git", *args]
    output = subprocess.PIPE if log_to is None else log_to
    try:
        return subprocess.run(
            command,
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
