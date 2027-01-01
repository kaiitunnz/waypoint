"""Worktrees the server makes for a launch, with real git in temporary folders."""

import asyncio
import shutil
import subprocess
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from waypoint import worktrees
from waypoint.api import create_app
from waypoint.backends.transcript_fs_remote import RemoteTranscriptFilesystem
from waypoint.launch_targets import SshLaunchTargetConfig
from waypoint.schemas import (
    SessionCreateRequest,
    SessionRecord,
    SessionSource,
    SessionStatus,
    WorktreeSpec,
)
from waypoint.settings import Settings, load_settings
from waypoint.worktrees import (
    Worktree,
    WorktreeError,
    discard_worktree,
    make_worktree,
    remove_worktree,
)

BRANCH = "feat/new"


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    )
    return result.stdout.strip()


def _commit(repo: Path, name: str) -> str:
    (repo / name).write_text("x\n")
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", name)
    return _git(repo, "rev-parse", "HEAD")


def _repo(path: Path) -> Path:
    path.mkdir(parents=True)
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.email", "t@example.com")
    _git(path, "config", "user.name", "Test")
    _commit(path, "README.md")
    return path.resolve()


def _branches(repo: Path) -> list[str]:
    return _git(repo, "branch", "--format=%(refname:short)").splitlines()


def _worktrees(repo: Path) -> list[str]:
    listed = _git(repo, "worktree", "list", "--porcelain").splitlines()
    return [line.split(" ", 1)[1] for line in listed if line.startswith("worktree ")]


def _untouched(repo: Path) -> bool:
    return _branches(repo) == ["main"] and _worktrees(repo) == [str(repo)]


def _spec(repo: Path, branch: str = BRANCH, base: str | None = None) -> WorktreeSpec:
    return WorktreeSpec(repo=str(repo), branch=branch, base=base)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return _repo(tmp_path / "repo")


# ── where it goes and what it starts from ────────────────────────────────────


def test_default_place_is_beside_the_repository(repo: Path) -> None:
    made = make_worktree(_spec(repo), None)
    assert made.path == str(repo.parent / "repo-feat-new")
    assert _git(Path(made.path), "rev-parse", "--abbrev-ref", "HEAD") == BRANCH


def test_the_base_defaults_to_the_checked_out_branch(repo: Path) -> None:
    _git(repo, "switch", "-q", "-c", "work")
    tip = _commit(repo, "work.txt")
    made = make_worktree(_spec(repo), None)
    assert _git(Path(made.path), "rev-parse", "HEAD") == tip == made.commit


def test_a_named_base_is_used(repo: Path) -> None:
    first = _git(repo, "rev-parse", "HEAD")
    _commit(repo, "later.txt")
    made = make_worktree(_spec(repo, base="HEAD~1"), None)
    assert _git(Path(made.path), "rev-parse", "HEAD") == first


def test_a_folder_inside_the_repository_names_its_top(repo: Path) -> None:
    (repo / "sub").mkdir()
    made = make_worktree(_spec(repo / "sub"), None)
    assert made.path == str(repo.parent / "repo-feat-new")


def test_a_set_folder_is_made_and_used(repo: Path, tmp_path: Path) -> None:
    folder = tmp_path / "fast" / "trees"
    made = make_worktree(_spec(repo), folder)
    assert made.path == str(folder / "repo-feat-new")
    assert (Path(made.path) / "README.md").exists()


# ── refusals ─────────────────────────────────────────────────────────────────


def _refused(spec: WorktreeSpec, folder: Path | None = None) -> str:
    with pytest.raises(WorktreeError) as caught:
        make_worktree(spec, folder)
    return str(caught.value)


def test_two_repositories_of_one_name_do_not_share_a_folder(tmp_path: Path) -> None:
    folder = tmp_path / "trees"
    first = _repo(tmp_path / "a" / "repo")
    second = _repo(tmp_path / "b" / "repo")
    made = make_worktree(_spec(first), folder)
    assert _refused(_spec(second), folder) == f"{made.path} already exists"
    assert _untouched(second)
    assert _git(Path(made.path), "rev-parse", "--abbrev-ref", "HEAD") == BRANCH


def test_an_existing_empty_folder_is_refused(repo: Path) -> None:
    (repo.parent / "repo-feat-new").mkdir()
    assert "already exists" in _refused(_spec(repo))
    assert _untouched(repo)


def test_an_existing_branch_is_refused(repo: Path) -> None:
    _git(repo, "branch", BRANCH)
    assert _refused(_spec(repo)) == f"branch '{BRANCH}' already exists"
    assert _worktrees(repo) == [str(repo)]


@pytest.mark.parametrize("branch", ["-x", "a..b", "a b", "@{-1}"])
def test_an_invalid_branch_name_is_refused(repo: Path, branch: str) -> None:
    _git(repo, "switch", "-q", "-c", "other")
    _git(repo, "switch", "-q", "main")
    assert "is not a valid branch name" in _refused(_spec(repo, branch))
    assert _worktrees(repo) == [str(repo)]


@pytest.mark.parametrize("base", ["nope", "-x", ""])
def test_a_missing_base_is_refused(repo: Path, base: str) -> None:
    assert _refused(_spec(repo, base=base)) == f"base '{base}' does not exist"
    assert _untouched(repo)


def test_a_base_only_the_remote_has_is_refused(repo: Path, tmp_path: Path) -> None:
    # git would ignore the new branch's name and make one named after the base.
    _git(repo, "branch", "remote-only")
    subprocess.run(
        ["git", "clone", "-q", str(repo), str(tmp_path / "clone")], check=True
    )
    clone = (tmp_path / "clone").resolve()
    assert "does not exist" in _refused(_spec(clone, base="remote-only"))
    assert _untouched(clone)
    made = make_worktree(_spec(clone, base="origin/remote-only"), None)
    assert _git(Path(made.path), "rev-parse", "--abbrev-ref", "HEAD") == BRANCH


def test_a_folder_outside_a_repository_is_refused(tmp_path: Path) -> None:
    (tmp_path / "plain").mkdir()
    assert "is not in a git repository" in _refused(_spec(tmp_path / "plain"))
    assert "is not a folder" in _refused(_spec(tmp_path / "gone"))


def test_a_worktree_folder_that_cannot_be_made(repo: Path, tmp_path: Path) -> None:
    (tmp_path / "file").write_text("")
    message = _refused(_spec(repo), tmp_path / "file" / "trees")
    assert "cannot make the worktree folder" in message
    assert _untouched(repo)


def test_a_folder_git_still_registers_is_refused_with_the_way_out(repo: Path) -> None:
    made = make_worktree(_spec(repo, "first"), None)
    _git(repo, "worktree", "move", made.path, str(repo.parent / "repo-feat-new"))
    shutil.rmtree(repo.parent / "repo-feat-new")
    message = _refused(_spec(repo))
    assert "still registered" in message and "git worktree prune" in message
    assert _branches(repo) == ["first", "main"]


def test_a_symlinked_folder_records_the_real_path(repo: Path, tmp_path: Path) -> None:
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    made = make_worktree(_spec(repo), tmp_path / "link")
    assert made.path == str(tmp_path.resolve() / "real" / "repo-feat-new")
    discard_worktree(made)
    assert _untouched(repo)


def test_a_process_a_hook_leaves_running_does_not_hold_the_launch(repo: Path) -> None:
    hook = repo / ".git" / "hooks" / "post-checkout"
    hook.write_text("#!/bin/sh\nsleep 30 &\n")
    hook.chmod(0o755)
    began = time.monotonic()
    make_worktree(_spec(repo), None)
    assert time.monotonic() - began < 15


def test_a_failing_hook_leaves_nothing(repo: Path) -> None:
    # git keeps both the worktree and the branch when the hook fails.
    hook = repo / ".git" / "hooks" / "post-checkout"
    hook.write_text("#!/bin/sh\necho hook-says-no >&2\nexit 7\n")
    hook.chmod(0o755)
    assert _refused(_spec(repo)) == "git worktree add failed: hook-says-no"
    assert _untouched(repo)
    assert not (repo.parent / "repo-feat-new").exists()


def test_a_branch_git_cannot_create_leaves_nothing(repo: Path) -> None:
    _git(repo, "branch", "feat")
    assert "git branch failed: cannot lock ref" in _refused(_spec(repo))
    assert _worktrees(repo) == [str(repo)]
    assert _branches(repo) == ["feat", "main"]
    assert not (repo.parent / "repo-feat-new").exists()


def test_a_failed_add_deletes_the_branch_it_left(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # git creates the branch before the worktree add fails.
    real_run = worktrees._run

    def fail_add(
        cwd: str | None, *args: str, **kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        if args[:2] == ("worktree", "add"):
            if (log_to := kwargs.get("log_to")) is not None:
                log_to.write("fatal: no room\n")
            return subprocess.CompletedProcess(["git", *args], 128)
        return real_run(cwd, *args, **kwargs)

    monkeypatch.setattr("waypoint.worktrees._run", fail_add)
    assert _refused(_spec(repo)) == "git worktree add failed: no room"
    assert _untouched(repo)
    assert not (repo.parent / "repo-feat-new").exists()


def test_a_folder_that_cannot_be_reserved_is_refused_with_its_reason(
    repo: Path, tmp_path: Path
) -> None:
    folder = tmp_path / "read-only"
    folder.mkdir()
    folder.chmod(0o555)
    try:
        message = _refused(_spec(repo), folder)
    finally:
        folder.chmod(0o755)
    assert message.startswith(
        f"cannot make the worktree folder {folder.resolve() / 'repo-feat-new'}: "
    )
    assert _untouched(repo)
    assert not (folder / "repo-feat-new").exists()


# ── discarding ───────────────────────────────────────────────────────────────


def test_discard_removes_the_worktree_and_its_branch(repo: Path) -> None:
    made = make_worktree(_spec(repo), None)
    (Path(made.path) / "scratch.txt").write_text("untracked")
    discard_worktree(made)
    assert _untouched(repo)
    assert not Path(made.path).exists()


def test_discard_keeps_a_branch_that_holds_commits(repo: Path) -> None:
    made = make_worktree(_spec(repo), None)
    tip = _commit(Path(made.path), "work.txt")
    discard_worktree(made)
    assert not Path(made.path).exists()
    assert _git(repo, "rev-parse", BRANCH) == tip


# ── launches ─────────────────────────────────────────────────────────────────


class _Launch:
    """Stands in for the Codex plugin's launch, which records the session before
    it starts the agent."""

    def __init__(self) -> None:
        self.requests: list[SessionCreateRequest] = []
        self.error: Exception | None = None
        self.after_start: Exception | None = None

    async def __call__(
        self,
        runtime: Any,
        request: SessionCreateRequest,
        *,
        session_id: str,
        launch_target: SshLaunchTargetConfig | None,
        title: str,
        git_meta: Any,
        **_: Any,
    ) -> SessionRecord:
        self.requests.append(request)
        now = datetime.now(UTC)
        record = SessionRecord(
            id=session_id,
            backend=request.backend,
            transport="codex_app_server",
            source=SessionSource.MANAGED,
            title=title,
            cwd=request.cwd,
            launch_target_id=launch_target.id if launch_target else None,
            repo_name=git_meta.repo_name,
            branch=git_meta.branch,
            status=SessionStatus.STARTING,
            created_at=now,
            updated_at=now,
            last_event_at=now,
            raw_log_path="/r",
            structured_log_path="/e",
        )
        runtime.storage.create_session(record)
        if self.error is not None:
            runtime.storage.update_session(record.id, status=SessionStatus.ERROR)
            raise self.error
        runtime.storage.update_session(record.id, status=SessionStatus.IDLE)
        if self.after_start is not None:
            raise self.after_start
        return runtime.get_session(record.id)


class _Server:
    def __init__(self, app: FastAPI, launch: _Launch) -> None:
        self.app = app
        self.launch = launch
        self.runtime = app.state.context.runtime
        self.storage = app.state.context.storage
        self.token = app.state.context.tokens.issue().token

    async def post(self, **body: Any) -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test"
        ) as client:
            return await client.post(
                "/api/sessions",
                headers={"Authorization": f"Bearer {self.token}"},
                json={"backend": "codex", **body},
            )


def _server(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **settings: Any
) -> _Server:
    app = create_app(Settings(data_dir=tmp_path / "data", **settings))
    registry = app.state.context.runtime.registry
    plugin = registry.resolve("codex", "codex_app_server")
    launch = _Launch()
    monkeypatch.setattr(plugin, "create_session", launch)
    monkeypatch.setattr(plugin, "is_available_for_managed_launch", lambda _: True)
    monkeypatch.setattr(
        "waypoint.runtime.SessionRuntime._warm_command_completions",
        lambda *_, **__: None,
    )
    monkeypatch.setattr(
        "waypoint.runtime.SessionRuntime._start_context_usage_source",
        lambda *_, **__: None,
    )
    return _Server(app, launch)


def _asked(repo: Path, **extra: Any) -> dict[str, Any]:
    return {"worktree": {"repo": str(repo), "branch": BRANCH}, **extra}


async def test_a_launch_runs_in_the_worktree_it_asked_for(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, repo: Path
) -> None:
    server = _server(monkeypatch, tmp_path, worktree_dir=tmp_path / "trees")
    response = await server.post(**_asked(repo))
    assert response.status_code == 200, response.text
    session = response.json()["session"]
    path = str(tmp_path / "trees" / "repo-feat-new")
    assert session["cwd"] == session["worktree_path"] == path
    assert session["branch"] == BRANCH
    assert session["title"] == "codex repo-feat-new"
    assert server.launch.requests[0].cwd == path
    assert server.launch.requests[0].worktree is None


@pytest.mark.parametrize(
    "error",
    [HTTPException(status_code=400, detail="agent said no"), RuntimeError("boom")],
)
async def test_a_failed_launch_leaves_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, repo: Path, error: Exception
) -> None:
    server = _server(monkeypatch, tmp_path)
    server.launch.error = error
    if isinstance(error, HTTPException):
        response = await server.post(**_asked(repo))
        assert response.json()["detail"] == "agent said no"
    else:
        with pytest.raises(RuntimeError, match="boom"):
            await server.post(**_asked(repo))
    assert _untouched(repo)
    assert not (repo.parent / "repo-feat-new").exists()
    (record,) = server.storage.list_sessions()
    assert record.status == SessionStatus.ERROR
    assert record.worktree_path is None


async def test_a_launch_refused_before_the_agent_starts_leaves_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, repo: Path
) -> None:
    server = _server(monkeypatch, tmp_path)

    def forbidden(*_: Any, **__: Any) -> None:
        raise AssertionError("a worktree was made for a refused request")

    monkeypatch.setattr("waypoint.runtime.make_worktree", forbidden)
    response = await server.post(**_asked(repo, permission_mode="nope"))
    assert response.status_code == 400
    assert server.launch.requests == []


async def test_a_running_session_keeps_its_worktree(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, repo: Path
) -> None:
    server = _server(monkeypatch, tmp_path)

    async def fail(*_: Any) -> SessionRecord:
        raise HTTPException(status_code=500, detail="after the launch")

    monkeypatch.setattr(server.runtime, "_apply_usage_selection", fail)
    assert (await server.post(**_asked(repo))).status_code == 500
    (record,) = server.storage.list_sessions()
    assert record.worktree_path is not None
    assert Path(record.worktree_path).is_dir()


async def test_a_failure_after_the_agent_starts_keeps_its_worktree(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, repo: Path
) -> None:
    server = _server(monkeypatch, tmp_path)
    server.launch.after_start = OSError("disk full")
    with pytest.raises(OSError, match="disk full"):
        await server.post(**_asked(repo))
    path = str(repo.parent / "repo-feat-new")
    (record,) = server.storage.list_sessions()
    assert record.status is SessionStatus.IDLE
    assert record.worktree_path == path
    assert Path(path).is_dir()
    assert BRANCH in _branches(repo)
    await server.runtime.delete(record.id, force=True)
    assert _untouched(repo)


async def test_a_cancelled_launch_leaves_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, repo: Path
) -> None:
    server = _server(monkeypatch, tmp_path)
    plugin = server.runtime.registry.resolve("codex", "codex_app_server")
    entered = asyncio.Event()

    async def wait(*_: Any, **__: Any) -> SessionRecord:
        entered.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    monkeypatch.setattr(plugin, "create_session", wait)
    post = asyncio.create_task(server.post(**_asked(repo)))
    await asyncio.wait_for(entered.wait(), 5)
    post.cancel()
    with pytest.raises(asyncio.CancelledError):
        await post
    assert _untouched(repo)
    assert not (repo.parent / "repo-feat-new").exists()


async def test_a_delete_racing_a_new_worktree_leaves_the_new_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, repo: Path
) -> None:
    server = _server(monkeypatch, tmp_path)
    old = (await server.post(**_asked(repo))).json()["session"]
    # The old worktree and its branch went outside Waypoint; a new launch can
    # take the same folder, while the old session's delete has yet to clean up.
    _git(repo, "worktree", "remove", "--force", old["cwd"])
    _git(repo, "branch", "-D", BRANCH)
    real_broadcast = server.runtime.broadcast_session_list
    launched: list[dict[str, Any]] = []

    async def broadcast() -> None:
        if not launched:
            response = await server.post(**_asked(repo))
            assert response.status_code == 200, response.text
            launched.append(response.json()["session"])
        await real_broadcast()

    monkeypatch.setattr(server.runtime, "broadcast_session_list", broadcast)
    await server.runtime.delete(old["id"], force=True)
    (new,) = launched
    assert Path(new["worktree_path"]).is_dir()
    assert BRANCH in _branches(repo)


async def test_launches_racing_for_one_branch_leave_one_winner(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, repo: Path
) -> None:
    server = _server(monkeypatch, tmp_path)
    first, second = await asyncio.gather(
        server.post(**_asked(repo)), server.post(**_asked(repo))
    )
    assert sorted([first.status_code, second.status_code]) == [200, 400]
    winner, loser = (first, second) if first.status_code == 200 else (second, first)
    assert "already exists" in loser.json()["detail"]
    session = winner.json()["session"]
    assert Path(session["worktree_path"]).is_dir()
    assert sorted(_branches(repo)) == ["feat/new", "main"]
    assert len(_worktrees(repo)) == 2
    (record,) = server.storage.list_sessions()
    assert record.id == session["id"]
    await server.runtime.delete(session["id"], force=True)
    assert _untouched(repo)


async def test_launches_racing_for_one_folder_leave_one_winner(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo_a = _repo(tmp_path / "one" / "app")
    repo_b = _repo(tmp_path / "two" / "app")
    server = _server(monkeypatch, tmp_path, worktree_dir=tmp_path / "trees")
    first, second = await asyncio.gather(
        server.post(**_asked(repo_a)), server.post(**_asked(repo_b))
    )
    assert sorted([first.status_code, second.status_code]) == [200, 400]
    winner_index = 0 if first.status_code == 200 else 1
    loser = (first, second)[1 - winner_index]
    session = (first, second)[winner_index].json()["session"]
    winner_repo, loser_repo = (repo_a, repo_b)[winner_index], (repo_a, repo_b)[
        1 - winner_index
    ]
    target = tmp_path / "trees" / "app-feat-new"
    assert loser.json()["detail"] == f"{target} already exists"
    assert session["worktree_path"] == str(target)
    assert (target / "README.md").is_file()
    assert sorted(_branches(winner_repo)) == ["feat/new", "main"]
    assert str(target) in _worktrees(winner_repo)
    assert _untouched(loser_repo)
    (record,) = server.storage.list_sessions()
    assert record.id == session["id"]
    await server.runtime.delete(session["id"], force=True)
    assert _untouched(winner_repo)
    assert not target.exists()


async def test_launches_racing_for_two_branches_of_one_folder_pick_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo = _repo(tmp_path / "repo")
    server = _server(monkeypatch, tmp_path)
    branches = ["feat/new", "feat-new"]
    first, second = await asyncio.gather(
        *(
            server.post(worktree={"repo": str(repo), "branch": branch})
            for branch in branches
        )
    )
    assert sorted([first.status_code, second.status_code]) == [200, 400]
    winner_index = 0 if first.status_code == 200 else 1
    winner, loser = (first, second)[winner_index], (first, second)[1 - winner_index]
    session = winner.json()["session"]
    target = repo.parent / "repo-feat-new"
    assert loser.json()["detail"] == f"{target} already exists"
    assert session["worktree_path"] == str(target)
    assert (target / "README.md").is_file()
    assert sorted(_branches(repo)) == sorted(["main", branches[winner_index]])
    assert server.launch.requests[0].cwd == str(target)
    (record,) = server.storage.list_sessions()
    assert record.id == session["id"]
    await server.runtime.delete(session["id"], force=True)
    assert _untouched(repo)
    assert not target.exists()


async def test_making_a_worktree_leaves_the_loop_free(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, repo: Path
) -> None:
    server = _server(monkeypatch, tmp_path)
    gate = threading.Event()
    threads: list[str] = []
    released: list[bool] = []

    def held(spec: WorktreeSpec, folder: Path | None, **_: Any) -> Worktree:
        threads.append(threading.current_thread().name)
        # A call made on the loop keeps the test from releasing it in time.
        released.append(gate.wait(5))
        return make_worktree(spec, folder)

    monkeypatch.setattr("waypoint.runtime.make_worktree", held)
    post = asyncio.create_task(server.post(**_asked(repo)))
    for _ in range(500):
        if threads:
            break
        await asyncio.sleep(0.01)
    else:
        pytest.fail("no worktree was made")
    gate.set()
    response = await asyncio.wait_for(post, 5)
    assert released == [True]
    assert threads[0].startswith("waypoint-worktree")
    assert response.status_code == 200, response.text


async def test_a_refused_worktree_is_a_400_with_its_reason(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, repo: Path
) -> None:
    server = _server(monkeypatch, tmp_path)
    _git(repo, "branch", BRANCH)
    response = await server.post(**_asked(repo))
    assert response.status_code == 400
    assert response.json()["detail"] == f"branch '{BRANCH}' already exists"
    assert server.storage.list_sessions() == []


@pytest.mark.parametrize("extra", [{"cwd": "/tmp"}, {"worktree_path": "/tmp"}])
async def test_a_worktree_takes_no_other_folder(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    repo: Path,
    extra: dict[str, str],
) -> None:
    server = _server(monkeypatch, tmp_path)
    response = await server.post(**_asked(repo, **extra))
    assert response.status_code == 400
    assert _untouched(repo)


async def test_an_older_cli_sends_the_worktree_it_made(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, repo: Path
) -> None:
    server = _server(monkeypatch, tmp_path, worktree_dir=tmp_path / "trees")
    made = str(tmp_path / "repo-old")
    _git(repo, "worktree", "add", "-q", made, "-b", "old")
    response = await server.post(cwd=made, worktree_path=made)
    assert response.status_code == 200, response.text
    assert response.json()["session"]["worktree_path"] == made
    assert not (tmp_path / "trees").exists()
    await server.runtime.delete(response.json()["session"]["id"], force=True)
    assert _untouched(repo)


@pytest.mark.parametrize("prune", [False, True])
async def test_deleting_a_session_in_a_set_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, repo: Path, prune: bool
) -> None:
    server = _server(monkeypatch, tmp_path, worktree_dir=tmp_path / "trees")
    session = (await server.post(**_asked(repo))).json()["session"]
    _commit(Path(session["cwd"]), "work.txt")
    server.storage.update_session(session["id"], status=SessionStatus.EXITED)
    await server.runtime.delete(session["id"], prune_branches=prune)
    assert not Path(session["cwd"]).exists()
    assert _worktrees(repo) == [str(repo)]
    assert (BRANCH in _branches(repo)) is not prune


def _submodule(tmp_path: Path) -> tuple[Path, Path]:
    """A repository with a submodule; both have their own ``BRANCH`` to lose."""
    library = _repo(tmp_path / "library")
    outer = _repo(tmp_path / "outer")
    allow = ["-c", "protocol.file.allow=always"]
    _git(outer, *allow, "submodule", "add", "-q", str(library), "sub")
    _git(outer, "commit", "-q", "-m", "add sub")
    _git(outer / "sub", "config", "user.email", "t@example.com")
    _git(outer / "sub", "config", "user.name", "Test")
    return outer, outer / "sub"


@pytest.mark.parametrize("prune", [False, True])
def test_deleting_a_submodules_worktree_leaves_the_superproject_alone(
    tmp_path: Path, prune: bool
) -> None:
    outer, sub = _submodule(tmp_path)
    _git(outer, "branch", BRANCH)
    made = make_worktree(_spec(sub), tmp_path / "trees")
    remove_worktree(made.path, prune_branches=prune)
    assert not Path(made.path).exists()
    assert BRANCH in _branches(outer)
    assert BRANCH not in _branches(sub)


async def test_a_new_worktree_ends_an_older_sessions_claim_on_its_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, repo: Path
) -> None:
    server = _server(monkeypatch, tmp_path)
    old = (await server.post(**_asked(repo))).json()["session"]
    # Its worktree goes without Waypoint, and another takes the folder.
    _git(repo, "worktree", "remove", "--force", old["cwd"])
    _git(repo, "branch", "-D", BRANCH)
    new = (await server.post(**_asked(repo))).json()["session"]
    assert new["worktree_path"] == old["worktree_path"]
    await server.runtime.delete(old["id"], force=True, prune_branches=True)
    assert Path(new["cwd"]).is_dir()
    assert BRANCH in _branches(repo)


# ── SSH launch targets ───────────────────────────────────────────────────────


def _devbox() -> list[SshLaunchTargetConfig]:
    return [SshLaunchTargetConfig(id="devbox", name="devbox", ssh_destination="d")]


@pytest.mark.parametrize("sees", [True, False, None])
async def test_a_launch_target_has_to_see_the_worktree(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, repo: Path, sees: bool | None
) -> None:
    server = _server(monkeypatch, tmp_path, ssh_targets=_devbox())
    asked: list[str] = []
    worktree_path = str(repo.parent / "repo-feat-new")

    def probe_dir(_: RemoteTranscriptFilesystem, path: str) -> bool | None:
        asked.append(path)
        return sees

    monkeypatch.setattr(RemoteTranscriptFilesystem, "probe_dir", probe_dir)
    response = await server.post(**_asked(repo, launch_target_id="devbox"))
    if sees is False:
        assert response.status_code == 400
        assert "cannot see the worktree" in response.json()["detail"]
        assert asked == [worktree_path]
        assert server.launch.requests == []
        assert _untouched(repo)
    else:
        # A target that cannot be asked is left to the launch.
        assert response.status_code == 200, response.text
        assert asked == [worktree_path, str(repo)]


async def test_a_launch_target_has_to_see_the_repository(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, repo: Path
) -> None:
    server = _server(monkeypatch, tmp_path, ssh_targets=_devbox())
    asked: list[str] = []

    def probe_dir(_: RemoteTranscriptFilesystem, path: str) -> bool:
        asked.append(path)
        return path != str(repo)

    monkeypatch.setattr(RemoteTranscriptFilesystem, "probe_dir", probe_dir)
    response = await server.post(**_asked(repo, launch_target_id="devbox"))
    assert asked == [str(repo.parent / "repo-feat-new"), str(repo)]
    assert response.status_code == 400
    assert response.json()["detail"].startswith(
        f"launch target 'devbox' cannot see the repository {repo}:"
    )
    assert server.launch.requests == []
    assert _untouched(repo)


async def test_a_launch_target_is_not_blamed_for_another_refusal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, repo: Path
) -> None:
    server = _server(monkeypatch, tmp_path, ssh_targets=_devbox())
    _git(repo, "branch", BRANCH)
    response = await server.post(**_asked(repo, launch_target_id="devbox"))
    assert response.status_code == 400
    assert response.json()["detail"] == f"branch '{BRANCH}' already exists"


async def test_a_repository_only_the_target_has_is_named_as_unsupported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    server = _server(monkeypatch, tmp_path, ssh_targets=_devbox())
    response = await server.post(
        **_asked(Path("/only/on/devbox"), launch_target_id="devbox")
    )
    assert response.status_code == 400
    assert response.json()["detail"] == (
        "/only/on/devbox is not a folder on the server "
        "(worktrees are made on the server, not on launch target 'devbox')"
    )


# ── the setting ──────────────────────────────────────────────────────────────


def test_the_folder_comes_from_the_config_file_and_the_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config = tmp_path / "waypoint.yaml"
    config.write_text("worktree_dir: ~/trees\n")
    assert load_settings(config).worktree_dir == Path.home() / "trees"
    monkeypatch.setenv("TREES", str(tmp_path))
    monkeypatch.setenv("WAYPOINT_WORKTREE_DIR", "$TREES/env")
    assert load_settings(config).worktree_dir == tmp_path / "env"
    monkeypatch.setenv("WAYPOINT_WORKTREE_DIR", "")
    assert load_settings(config).worktree_dir is None


def test_the_folder_is_unset_by_default_and_must_be_absolute(tmp_path: Path) -> None:
    assert Settings(data_dir=tmp_path).worktree_dir is None
    with pytest.raises(ValueError, match="absolute"):
        Settings(data_dir=tmp_path, worktree_dir="trees")
