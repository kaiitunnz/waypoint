import subprocess
from pathlib import Path

import pytest

from waypoint.settings import SshLaunchTargetConfig
from waypoint.workspace_fs import (
    LocalWorkspaceFilesystem,
    RemoteWorkspaceFilesystem,
    WorkspaceFilesystem,
    WorkspaceUnavailableError,
)
from waypoint.workspace_git import (
    git_file_diff,
    git_list_files,
    git_status,
)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _init_repo(repo: Path) -> None:
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "commit.gpgsign", "false")


def _commit(repo: Path, message: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)


async def test_git_status_classifies_changes(
    tmp_path: Path, workspace_fs: WorkspaceFilesystem
) -> None:
    _init_repo(tmp_path)
    (tmp_path / "tracked.txt").write_text("one\n", encoding="utf-8")
    (tmp_path / "doomed.txt").write_text("bye\n", encoding="utf-8")
    _commit(tmp_path, "init")

    (tmp_path / "tracked.txt").write_text("one\ntwo\n", encoding="utf-8")  # modified
    (tmp_path / "doomed.txt").unlink()  # deleted
    (tmp_path / "fresh.txt").write_text("new\n", encoding="utf-8")  # untracked
    (tmp_path / "staged.txt").write_text("staged\n", encoding="utf-8")
    _git(tmp_path, "add", "staged.txt")  # staged add

    status = await git_status(workspace_fs, str(tmp_path))
    assert status is not None
    by_path = {entry.path: entry for entry in status.files}

    assert by_path["tracked.txt"].worktree_status == "M"
    assert by_path["doomed.txt"].worktree_status == "D"
    assert by_path["fresh.txt"].untracked is True
    assert by_path["staged.txt"].index_status == "A"


async def test_git_status_translates_subdir_prefix(
    tmp_path: Path, workspace_fs: WorkspaceFilesystem
) -> None:
    _init_repo(tmp_path)
    sub = tmp_path / "backend"
    sub.mkdir()
    (sub / "app.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "root.txt").write_text("root\n", encoding="utf-8")
    _commit(tmp_path, "init")
    (sub / "app.py").write_text("x = 2\n", encoding="utf-8")
    (tmp_path / "root.txt").write_text("changed\n", encoding="utf-8")

    # Browsing from the subdir, paths are reported relative to it and entries
    # outside the subtree are dropped.
    status = await git_status(workspace_fs, str(sub))
    assert status is not None
    paths = {entry.path for entry in status.files}
    assert "app.py" in paths
    assert all("root.txt" not in path for path in paths)


async def test_git_file_diff_tracked_modification(
    tmp_path: Path, workspace_fs: WorkspaceFilesystem
) -> None:
    _init_repo(tmp_path)
    (tmp_path / "f.txt").write_text("a\nb\n", encoding="utf-8")
    _commit(tmp_path, "init")
    (tmp_path / "f.txt").write_text("a\nc\n", encoding="utf-8")

    preview = await git_file_diff(workspace_fs, str(tmp_path), "f.txt", staged=False)
    assert preview is not None
    assert len(preview.files) == 1
    diff = preview.files[0].diff
    assert "-b" in diff and "+c" in diff
    assert preview.total_additions == 1
    assert preview.total_deletions == 1


async def test_git_file_diff_includes_full_file_context(
    tmp_path: Path, workspace_fs: WorkspaceFilesystem
) -> None:
    _init_repo(tmp_path)
    (tmp_path / "f.txt").write_text("l1\nl2\nl3\nl4\nl5\nl6\n", encoding="utf-8")
    _commit(tmp_path, "init")
    (tmp_path / "f.txt").write_text("l1\nl2\nl3\nCHANGED\nl5\nl6\n", encoding="utf-8")

    preview = await git_file_diff(workspace_fs, str(tmp_path), "f.txt", staged=False)
    assert preview is not None
    diff = preview.files[0].diff
    assert "-l4" in diff and "+CHANGED" in diff
    # Unchanged first and last lines are emitted as context, not elided.
    assert " l1" in diff and " l6" in diff


async def test_git_file_diff_staged_only(
    tmp_path: Path, workspace_fs: WorkspaceFilesystem
) -> None:
    _init_repo(tmp_path)
    (tmp_path / "f.txt").write_text("a\n", encoding="utf-8")
    _commit(tmp_path, "init")
    (tmp_path / "f.txt").write_text("a\nstaged\n", encoding="utf-8")
    _git(tmp_path, "add", "f.txt")
    (tmp_path / "f.txt").write_text("a\nstaged\nunstaged\n", encoding="utf-8")

    staged = await git_file_diff(workspace_fs, str(tmp_path), "f.txt", staged=True)
    assert staged is not None
    assert "+staged" in staged.files[0].diff
    assert "unstaged" not in staged.files[0].diff


async def test_git_file_diff_untracked_synthesizes_add(
    tmp_path: Path, workspace_fs: WorkspaceFilesystem
) -> None:
    _init_repo(tmp_path)
    (tmp_path / "seed.txt").write_text("seed\n", encoding="utf-8")
    _commit(tmp_path, "init")
    (tmp_path / "new.txt").write_text("hello\nworld\n", encoding="utf-8")

    preview = await git_file_diff(workspace_fs, str(tmp_path), "new.txt", staged=False)
    assert preview is not None
    assert preview.files[0].change_type == "add"
    assert "+hello" in preview.files[0].diff


async def test_git_file_diff_unchanged_returns_none(
    tmp_path: Path, workspace_fs: WorkspaceFilesystem
) -> None:
    _init_repo(tmp_path)
    (tmp_path / "f.txt").write_text("a\n", encoding="utf-8")
    _commit(tmp_path, "init")

    assert (
        await git_file_diff(workspace_fs, str(tmp_path), "f.txt", staged=False) is None
    )


async def test_git_status_reports_branch(
    tmp_path: Path, workspace_fs: WorkspaceFilesystem
) -> None:
    _init_repo(tmp_path)
    _git(tmp_path, "checkout", "-q", "-b", "feature/x")
    (tmp_path / "f.txt").write_text("a\n", encoding="utf-8")
    _commit(tmp_path, "init")

    status = await git_status(workspace_fs, str(tmp_path))
    assert status is not None
    assert status.branch == "feature/x"
    assert status.detached is False


async def test_git_status_detached_on_tag(
    tmp_path: Path, workspace_fs: WorkspaceFilesystem
) -> None:
    _init_repo(tmp_path)
    (tmp_path / "f.txt").write_text("a\n", encoding="utf-8")
    _commit(tmp_path, "init")
    _git(tmp_path, "tag", "v1.0.0")
    _git(tmp_path, "checkout", "-q", "v1.0.0")  # detaches HEAD onto the tag

    status = await git_status(workspace_fs, str(tmp_path))
    assert status is not None
    assert status.detached is True
    assert status.branch == "v1.0.0"  # the tag, never the literal "HEAD"


async def test_git_status_detached_on_commit(
    tmp_path: Path, workspace_fs: WorkspaceFilesystem
) -> None:
    _init_repo(tmp_path)
    (tmp_path / "f.txt").write_text("a\n", encoding="utf-8")
    _commit(tmp_path, "init")
    sha = subprocess.run(
        ["git", "-C", str(tmp_path), "rev-parse", "--short", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    _git(tmp_path, "checkout", "-q", sha)  # detaches onto a bare commit (no tags)

    status = await git_status(workspace_fs, str(tmp_path))
    assert status is not None
    assert status.detached is True
    assert status.branch is not None and status.branch != "HEAD"


async def test_git_list_files_includes_untracked_skips_ignored(
    tmp_path: Path, workspace_fs: WorkspaceFilesystem
) -> None:
    _init_repo(tmp_path)
    (tmp_path / "tracked.py").write_text("x\n", encoding="utf-8")
    (tmp_path / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
    _commit(tmp_path, "init")
    (tmp_path / "fresh.txt").write_text("new\n", encoding="utf-8")  # untracked, listed
    (tmp_path / "ignored.txt").write_text("no\n", encoding="utf-8")  # ignored, skipped

    listed = await git_list_files(workspace_fs, str(tmp_path))
    assert listed is not None
    assert "tracked.py" in listed
    assert "fresh.txt" in listed
    assert "ignored.txt" not in listed


def _touch(root: Path, *rels: str) -> None:
    for rel in rels:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x\n", encoding="utf-8")


def _ignoring_repo(root: Path) -> None:
    _init_repo(root)
    (root / ".gitignore").write_text(
        "tmp*\n*.log\ndist/\nnode_modules/\n.venv/\n", encoding="utf-8"
    )
    _touch(root, "src/app.py", "tmp/tracked.md")
    _git(root, "add", "src/app.py", ".gitignore")
    _git(root, "add", "-f", "tmp/tracked.md")
    _git(root, "commit", "-qm", "init")
    _touch(
        root,
        "tmp/notes/plan.md",
        "dist/bundle.js",
        "mixed/debug.log",
        "mixed/untracked.py",
        "node_modules/pkg/index.js",
        ".venv/pyvenv.cfg",
        ".venv/lib/site.py",
        ".mypy_cache/CACHEDIR.TAG",
        ".mypy_cache/3.12/data.json",
    )
    # A tool cache that ignores itself, as uv's and mypy's do.
    (root / ".mypy_cache" / ".gitignore").write_text("*\n", encoding="utf-8")


async def test_list_ignored_leaves_out_listed_and_bulky_files(
    tmp_path: Path, workspace_fs: WorkspaceFilesystem
) -> None:
    _ignoring_repo(tmp_path)

    listed = await workspace_fs.list_ignored(str(tmp_path))

    assert sorted(listed["paths"]) == [
        "dist/bundle.js",
        "mixed/debug.log",
        "tmp/notes/plan.md",
    ]
    assert listed["truncated"] is False


@pytest.mark.parametrize("tracked", [False, True])
async def test_list_ignored_deep_inside_an_ignored_folder(
    tmp_path: Path, workspace_fs: WorkspaceFilesystem, tracked: bool
) -> None:
    _ignoring_repo(tmp_path)
    _touch(tmp_path, "tmp/a/b/note.md", "tmp/a/b/c/other.md")
    if tracked:
        _git(tmp_path, "add", "-f", "tmp/a/b/note.md")

    listed = await workspace_fs.list_ignored(str(tmp_path / "tmp" / "a" / "b"))

    expected = ["c/other.md"] if tracked else ["c/other.md", "note.md"]
    assert sorted(listed["paths"]) == expected


async def test_list_ignored_where_git_names_the_workspace_itself(
    tmp_path: Path, workspace_fs: WorkspaceFilesystem
) -> None:
    _init_repo(tmp_path)
    (tmp_path / ".gitignore").write_text("*.log\n", encoding="utf-8")
    _touch(tmp_path, "kept.txt", "only/logs/build.log")
    _commit(tmp_path, "init")

    listed = await workspace_fs.list_ignored(str(tmp_path / "only" / "logs"))

    assert listed["paths"] == ["build.log"]


def _fake_git(
    monkeypatch: pytest.MonkeyPatch, tracked: bytes, listing: tuple[int, bytes]
) -> None:
    def run(base: str, commands: list[list[str]]) -> list[tuple[int, bytes]]:
        if commands[0][0] == "rev-parse":
            return [(0, b"true\n"), (0, tracked), (1, b"")]
        return [listing]

    monkeypatch.setattr("waypoint.workspace_preview.run_git_commands", run)


async def test_list_ignored_fails_when_git_cannot_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_git(monkeypatch, b"", (128, b""))

    with pytest.raises(WorkspaceUnavailableError):
        await LocalWorkspaceFilesystem([], False).list_ignored(str(tmp_path))


async def test_list_ignored_drops_tracked_files_of_a_listed_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An older git may name a folder that holds a tracked file.
    _touch(tmp_path, "tmp/kept.md", "tmp/new.md")
    _fake_git(monkeypatch, b"tmp/kept.md\0", (0, b"tmp/\0"))

    listed = await LocalWorkspaceFilesystem([], False).list_ignored(str(tmp_path))

    assert listed["paths"] == ["tmp/new.md"]


async def test_list_ignored_keeps_out_what_a_rule_re_includes(
    tmp_path: Path, workspace_fs: WorkspaceFilesystem
) -> None:
    _init_repo(tmp_path)
    (tmp_path / ".gitignore").write_text("tmp/*\n!tmp/keep/\n", encoding="utf-8")
    _touch(tmp_path, "tmp/scratch.md", "tmp/keep/wanted.md")

    listed = await workspace_fs.list_ignored(str(tmp_path / "tmp"))

    assert listed["paths"] == ["scratch.md"]


@pytest.mark.parametrize("follow", [False, True])
@pytest.mark.parametrize("remote", [False, True])
async def test_list_ignored_follows_links_only_inside_the_workspace(
    tmp_path: Path,
    loopback_target: SshLaunchTargetConfig,
    remote: bool,
    follow: bool,
) -> None:
    workspace = tmp_path / "ws"
    outside = tmp_path / "ws-outside"
    workspace.mkdir()
    _init_repo(workspace)
    (workspace / ".gitignore").write_text("out\nlinked*\n", encoding="utf-8")
    _touch(tmp_path, "ws/out/real/note.md", "ws-outside/secret.txt")
    # Links git names itself, and links in a folder it names.
    for folder in (workspace, workspace / "out"):
        (folder / "linked-dir-away").symlink_to(outside)
        (folder / "linked-file-away").symlink_to(outside / "secret.txt")
    (workspace / "linked-dir").symlink_to(workspace / "out" / "real")
    (workspace / "out" / "linked-file").symlink_to(
        workspace / "out" / "real" / "note.md"
    )
    filesystem: WorkspaceFilesystem = (
        RemoteWorkspaceFilesystem(loopback_target, [], follow)
        if remote
        else LocalWorkspaceFilesystem([], follow)
    )

    listed = await filesystem.list_ignored(str(workspace))

    linked = ["linked-dir/note.md", "out/linked-file"] if follow else []
    assert sorted(listed["paths"]) == sorted([*linked, "out/real/note.md"])


async def test_list_ignored_outside_a_repo_is_empty(
    tmp_path: Path, workspace_fs: WorkspaceFilesystem
) -> None:
    _touch(tmp_path, "tmp/notes.md")

    assert await workspace_fs.list_ignored(str(tmp_path)) == {
        "paths": [],
        "truncated": False,
    }


async def test_git_list_files_non_repo_returns_none(
    tmp_path: Path, workspace_fs: WorkspaceFilesystem
) -> None:
    assert await git_list_files(workspace_fs, str(tmp_path)) is None


async def test_non_repo_returns_none(
    tmp_path: Path, workspace_fs: WorkspaceFilesystem
) -> None:
    assert await git_status(workspace_fs, str(tmp_path)) is None


async def test_git_status_unborn_branch(
    tmp_path: Path, workspace_fs: WorkspaceFilesystem
) -> None:
    _init_repo(tmp_path)
    _git(tmp_path, "symbolic-ref", "HEAD", "refs/heads/trunk")
    (tmp_path / "new.txt").write_text("x\n", encoding="utf-8")
    status = await git_status(workspace_fs, str(tmp_path))
    assert status is not None
    assert status.branch == "trunk"
    assert status.detached is False
    assert [entry.path for entry in status.files] == ["new.txt"]


async def test_git_status_expands_tilde_base(
    tmp_path: Path, workspace_fs: WorkspaceFilesystem, monkeypatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    monkeypatch.setenv("HOME", str(tmp_path))
    status = await git_status(workspace_fs, "~/repo")
    assert status is not None
