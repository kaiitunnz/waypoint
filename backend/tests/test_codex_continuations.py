"""Deleting a Codex thread that another thread continues is refused."""

import json
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from waypoint.api import _continued_thread_detail, create_app
from waypoint.backends.base import ContinuingThread, ThreadCheckError
from waypoint.backends.codex.continuations import (
    local_continuations,
    remote_continuations,
)
from waypoint.backends.codex.schemas import CodexThreadSummary
from waypoint.launch_targets import SshLaunchTargetConfig
from waypoint.schemas import SessionRecord, SessionSource, SessionStatus
from waypoint.settings import Settings


def _rollout(
    home: Path,
    thread_id: str,
    continues: str | None = None,
    store: str = "sessions/2026/12/31",
    **meta: Any,
) -> Path:
    path = home / store / f"rollout-2026-12-31T10-00-00-{thread_id}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {"id": thread_id, **meta}
    if continues is not None:
        payload["history_base"] = {"thread_id": continues, "end_byte_offset": 1}
    path.write_text(json.dumps({"type": "session_meta", "payload": payload}) + "\n")
    return path


def _ids(count: int) -> list[str]:
    return [str(uuid.uuid4()) for _ in range(count)]


def _fork_of_fork(home: Path) -> list[str]:
    """A thread, its fork, the fork's fork, and two threads that only name it."""
    first, second, third, copy, other = _ids(5)
    _rollout(home, first)
    _rollout(home, second, continues=first, forked_from_id=first)
    _rollout(home, third, continues=second, forked_from_id=second)
    # A sub-agent given the context holds a copy of it, and needs no other file.
    _rollout(home, copy, forked_from_id=first, parent_thread_id=first)
    _rollout(home, other)
    return [first, second, third]


def test_only_a_thread_that_continues_one_is_found(tmp_path: Path) -> None:
    first, second, third = _fork_of_fork(tmp_path)

    assert local_continuations(tmp_path, first) == [ContinuingThread(second, False)]
    assert local_continuations(tmp_path, second) == [ContinuingThread(third, False)]
    assert local_continuations(tmp_path, third) == []


def test_an_archived_fork_is_found(tmp_path: Path) -> None:
    first, fork = _ids(2)
    _rollout(tmp_path, first)
    _rollout(tmp_path, fork, continues=first, store="archived_sessions")

    assert local_continuations(tmp_path, first) == [ContinuingThread(fork, True)]


def test_a_home_without_rollouts_has_none(tmp_path: Path) -> None:
    assert local_continuations(tmp_path / "none", _ids(1)[0]) == []


@pytest.mark.parametrize("name", ["dangling", "compressed", "unknown form"])
def test_a_rollout_that_cannot_be_checked_is_reported(
    tmp_path: Path, name: str
) -> None:
    thread_id, other = _ids(2)
    day = tmp_path / "sessions" / "2026" / "12" / "31"
    day.mkdir(parents=True)
    path = day / f"rollout-2026-12-31T10-00-00-{other}.jsonl"
    if name == "dangling":
        path.symlink_to(tmp_path / "gone")
    elif name == "compressed":
        path.with_name(path.name + ".zst").write_bytes(b"compressed")
    else:
        path.write_text(f'["history_base", "{thread_id}"]\n')

    with pytest.raises(ThreadCheckError, match=path.name):
        local_continuations(tmp_path, thread_id)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any folder")
def test_a_folder_that_cannot_be_listed_is_reported(tmp_path: Path) -> None:
    first = _ids(1)[0]
    folder = _rollout(tmp_path, first).parent
    folder.chmod(0)
    try:
        with pytest.raises(ThreadCheckError, match="cannot list"):
            local_continuations(tmp_path, first)
    finally:
        folder.chmod(0o700)


# ── over SSH ────────────────────────────────────────────────────────────────


def _host(tmp_path: Path, home: Path, fails: bool = False) -> SshLaunchTargetConfig:
    """A launch target whose ``ssh`` runs the command here, with ``home``."""
    ssh = tmp_path / "ssh"
    ssh.write_text(
        "#!/bin/sh\n"
        "for command; do :; done\n"
        + ("exit 255\n" if fails else f'CODEX_HOME="{home}" sh -c "$command"\n')
    )
    ssh.chmod(0o755)
    return SshLaunchTargetConfig(
        id="box", name="Box", ssh_destination="box", ssh_bin=str(ssh)
    )


@pytest.mark.asyncio
async def test_remote_finds_the_threads_that_continue_one(tmp_path: Path) -> None:
    home = tmp_path / "a home"
    first, second, third = _fork_of_fork(home)
    archived = _ids(1)[0]
    _rollout(home, archived, continues=first, store="archived_sessions")
    target = _host(tmp_path, home)

    assert sorted(await remote_continuations(target, first)) == sorted(
        [ContinuingThread(second, False), ContinuingThread(archived, True)]
    )
    assert await remote_continuations(target, third) == []


@pytest.mark.asyncio
async def test_remote_home_without_rollouts_has_none(tmp_path: Path) -> None:
    target = _host(tmp_path, tmp_path / "none")

    assert await remote_continuations(target, _ids(1)[0]) == []


@pytest.mark.asyncio
async def test_remote_host_that_does_not_answer_is_reported(tmp_path: Path) -> None:
    target = _host(tmp_path, tmp_path, fails=True)

    with pytest.raises(ThreadCheckError, match="Box did not answer"):
        await remote_continuations(target, _ids(1)[0])


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["compressed", "dangling"])
async def test_remote_rollout_that_cannot_be_read_is_reported(
    tmp_path: Path, name: str
) -> None:
    thread_id, other = _ids(2)
    path = _rollout(tmp_path / "home", other)
    if name == "compressed":
        path = path.with_name(path.name + ".zst")
        path.write_bytes(b"compressed")
    else:
        path.unlink()
        path.symlink_to(tmp_path / "gone")

    with pytest.raises(ThreadCheckError) as excinfo:
        await remote_continuations(_host(tmp_path, tmp_path / "home"), thread_id)

    assert "Box cannot read a rollout" in str(excinfo.value)
    assert path.name in str(excinfo.value)


# ── the API ─────────────────────────────────────────────────────────────────


def _session(tmp_path: Path, thread_id: str) -> SessionRecord:
    now = datetime.now(UTC)
    return SessionRecord(
        id="codex-fork",
        backend="codex",
        transport="codex_app_server",
        source=SessionSource.MANAGED,
        title="The fork",
        cwd=str(tmp_path),
        status=SessionStatus.EXITED,
        created_at=now,
        updated_at=now,
        last_event_at=now,
        raw_log_path=str(tmp_path / "raw"),
        structured_log_path=str(tmp_path / "events"),
        transport_state={"thread_id": thread_id},
    )


@pytest.mark.asyncio
async def test_delete_is_refused_while_another_thread_continues_the_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "codex-home"
    monkeypatch.setenv("CODEX_HOME", str(home))
    first, fork = _ids(2)
    parent = _rollout(home, first)
    child = _rollout(home, fork, continues=first)
    app = create_app(Settings(data_dir=tmp_path / "data"))
    storage = app.state.context.storage
    storage.create_session(_session(tmp_path, fork))
    # What the list of threads to import holds, or the error reading it raises.
    listed: list[CodexThreadSummary] = []
    listings: list[Exception | None] = []

    async def list_threads(*_: Any) -> list[CodexThreadSummary]:
        if listings and (error := listings.pop()):
            raise error
        return listed

    plugin = app.state.context.runtime.registry.get("codex")
    monkeypatch.setattr(plugin, "list_threads", list_threads)
    headers = {"Authorization": f"Bearer {app.state.context.tokens.issue().token}"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:

        async def delete(thread_id: str) -> httpx.Response:
            url = f"/api/backends/codex/threads/{thread_id}"
            return await client.delete(url, headers=headers)

        named = await delete(first)
        storage.delete_session_record("codex-fork")
        unnamed = await delete(first)
        now = datetime.now(UTC)
        listed.append(
            CodexThreadSummary(
                id=fork,
                title="Fix the login",
                cwd=str(tmp_path),
                created_at=now,
                updated_at=now,
            )
        )
        titled = await delete(first)
        listed.append(listed[0].model_copy(update={"id": first}))
        namesake = await delete(first)
        listings.append(RuntimeError("no app-server"))
        unlisted = await delete(first)

        archive = home / "archived_sessions" / child.name
        archive.parent.mkdir()
        child.rename(archive)
        archived = await delete(first)
        archive.rename(child)

        compressed = parent.with_name(parent.name + ".zst")
        compressed.write_bytes(b"compressed")
        unchecked = await delete(first)
        compressed.unlink()

        assert parent.exists()
        assert (await delete(fork)).status_code == 200
        assert (await delete(first)).status_code == 200

    refused = (named, unnamed, titled, namesake, unlisted, archived, unchecked)
    assert [response.status_code for response in refused] == [409] * 7
    assert named.json()["detail"] == (
        "In use by session “The fork”; delete that session first"
    )
    assert unnamed.json()["detail"] == (
        f"In use by thread {fork}; delete that thread first"
    )
    assert titled.json()["detail"] == (
        "In use by thread “Fix the login”; delete that thread first"
    )
    assert namesake.json()["detail"] == (
        "In use by another thread “Fix the login”; delete that thread first"
    )
    assert unlisted.json()["detail"] == unnamed.json()["detail"]
    assert archived.json()["detail"] == (
        f"In use by archived thread {fork}; delete it with Codex first"
    )
    assert unchecked.json()["detail"].startswith("Not deleted, as its forks")
    assert compressed.name in unchecked.json()["detail"]
    assert not parent.exists() and not child.exists()


@pytest.mark.asyncio
async def test_a_symlinked_store_is_searched(tmp_path: Path) -> None:
    # Profiles that share transcripts hold ``sessions`` as a link.
    home, shared = tmp_path / "home", tmp_path / "shared"
    first, fork = _ids(2)
    _rollout(home, first)
    _rollout(home, fork, continues=first)
    (home / "sessions").rename(shared)
    (home / "sessions").symlink_to(shared)
    expected = [ContinuingThread(fork, False)]

    assert local_continuations(home, first) == expected
    assert await remote_continuations(_host(tmp_path, home), first) == expected


@pytest.mark.asyncio
async def test_remote_reads_a_record_that_holds_a_unicode_line_break(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    first, fork = _ids(2)
    for path in (
        _rollout(home, first, cwd="one\u2028two"),
        _rollout(home, fork, continues=first, cwd="one\u2028two"),
    ):
        # Codex writes the character as it is.
        path.write_text(path.read_text().replace("\\u2028", "\u2028"))

    found = await remote_continuations(_host(tmp_path, home), first)

    assert found == [ContinuingThread(fork, False)]


def test_several_continuing_threads_are_all_named() -> None:
    continuing = [ContinuingThread("b", False), ContinuingThread("c", True)]

    assert _continued_thread_detail("a", continuing, {}, {}, "Codex") == (
        "In use by thread b, archived thread c; delete those first"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["launch_target_id=box", "account_profile_id=one"])
async def test_delete_is_checked_where_it_would_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    # The default home holds nothing: only the named place has the fork.
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "default"))
    home = tmp_path / "codex-home"
    first, fork = _ids(2)
    parent = _rollout(home, first)
    _rollout(home, fork, continues=first)
    profile = {"label": "One", "config_dir": str(home)}
    app = create_app(
        Settings(
            data_dir=tmp_path / "data",
            ssh_targets=[_host(tmp_path, home)],
            plugin_configs={"codex": {"account_profiles": {"one": profile}}},
        )
    )

    async def list_threads(*_: Any) -> list[CodexThreadSummary]:
        return []

    plugin = app.state.context.runtime.registry.get("codex")
    monkeypatch.setattr(plugin, "list_threads", list_threads)
    headers = {"Authorization": f"Bearer {app.state.context.tokens.issue().token}"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        url = f"/api/backends/codex/threads/{first}?{where}"
        response = await client.delete(url, headers=headers)

    assert response.status_code == 409
    assert response.json()["detail"] == (
        f"In use by thread {fork}; delete that thread first"
    )
    assert parent.exists()


def _app(tmp_path: Path, **homes: Path) -> Any:
    """An app with a Codex account profile for each of ``homes``, listing no
    thread to import."""
    profiles = {
        name: {"label": name, "config_dir": str(home)} for name, home in homes.items()
    }
    return create_app(
        Settings(
            data_dir=tmp_path / "data",
            plugin_configs={"codex": {"account_profiles": profiles}},
        )
    )


async def _delete(app: Any, thread_id: str, where: str = "") -> httpx.Response:
    headers = {"Authorization": f"Bearer {app.state.context.tokens.issue().token}"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        url = f"/api/backends/codex/threads/{thread_id}{where}"
        return await client.delete(url, headers=headers)


@pytest.mark.asyncio
async def test_delete_reads_the_archive_of_every_home_that_shares_the_sessions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    default = tmp_path / "default"
    monkeypatch.setenv("CODEX_HOME", str(default))
    one, two, apart = (tmp_path / name for name in ("one", "two", "apart"))
    first, fork, unrelated, unlisted = _ids(4)
    parent = _rollout(one, first)
    two.mkdir()
    (two / "sessions").symlink_to(one / "sessions")
    _rollout(two, fork, continues=first, store="archived_sessions")
    # A home with sessions of its own cannot continue a thread of these.
    _rollout(apart, _ids(1)[0])
    _rollout(apart, unrelated, continues=first, store="archived_sessions")
    app = _app(tmp_path, one=one, two=two, apart=apart)

    response = await _delete(app, first, "?account_profile_id=one")

    assert response.status_code == 409
    assert response.json()["detail"] == (
        f"In use by archived thread {fork}; delete it with Codex first"
    )
    assert parent.exists()

    # The default home is no profile, and can share them too.
    (two / "archived_sessions").rename(tmp_path / "gone")
    default.mkdir()
    (default / "sessions").symlink_to(one / "sessions")
    _rollout(default, unlisted, continues=first, store="archived_sessions")
    response = await _delete(app, first, "?account_profile_id=one")

    assert response.json()["detail"] == (
        f"In use by archived thread {unlisted}; delete it with Codex first"
    )


@pytest.mark.asyncio
async def test_delete_is_refused_for_a_session_that_starts_during_the_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "codex-home"
    monkeypatch.setenv("CODEX_HOME", str(home))
    first = _ids(1)[0]
    path = _rollout(home, first)
    app = _app(tmp_path)
    plugin = app.state.context.runtime.registry.get("codex")
    check = plugin.continuing_threads

    async def check_while_a_session_starts(*args: Any) -> list[ContinuingThread]:
        found = await check(*args)
        app.state.context.storage.create_session(_session(tmp_path, first))
        return found

    monkeypatch.setattr(plugin, "continuing_threads", check_while_a_session_starts)

    response = await _delete(app, first)

    assert response.status_code == 409
    assert "delete that session first" in response.json()["detail"]
    assert path.exists()
