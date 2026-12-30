"""Unit tests for CodexPlugin launch-contract helpers."""

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from waypoint.backends.base import config_dir_for
from waypoint.backends.codex.plugin import CodexPlugin
from waypoint.backends.codex.usage_source import (
    CodexRolloutUsageSource,
    _parse_token_count_record,
    find_codex_rollout,
)
from waypoint.launch_targets import SshLaunchTargetConfig
from waypoint.schemas import SessionRecord, SessionSource, SessionStatus


def test_config_dir_for_resolves_from_launch_env(plugin: CodexPlugin) -> None:
    # The chokepoint every per-session on-disk op resolves the profile dir through.
    assert config_dir_for(plugin.capabilities, {"CODEX_HOME": "/x"}) == "/x"
    assert config_dir_for(plugin.capabilities, {}) is None
    assert plugin.default_config_dir() == "~/.codex"


def test_find_codex_rollout_honors_codex_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "default"))
    profile = tmp_path / "profile"
    sessions_dir = profile / "sessions" / "2026" / "05" / "16"
    sessions_dir.mkdir(parents=True)
    uuid = "55555555-5555-5555-5555-555555555555"
    (sessions_dir / f"rollout-2026-05-16T12-00-00-{uuid}.jsonl").write_text("{}\n")
    assert find_codex_rollout(uuid) is None
    assert find_codex_rollout(uuid, str(profile)) is not None


@pytest.fixture
def plugin() -> CodexPlugin:
    return CodexPlugin()


def test_launch_flags_codex_maps_model_and_permission_modes(
    plugin: CodexPlugin,
) -> None:
    assert plugin.launch_flags(
        model="gpt-5", effort="high", permission_mode="default"
    ) == ["-m", "gpt-5", "-a", "on-request", "-s", "workspace-write"]
    assert plugin.launch_flags(
        model=None, effort=None, permission_mode="full_access"
    ) == ["--dangerously-bypass-approvals-and-sandbox"]
    assert plugin.launch_flags(model=None, effort="high", permission_mode="plan") == []


def test_resume_args_codex_prepends_resume_subcommand(plugin: CodexPlugin) -> None:
    assert plugin.resume_args("abc-123", ["--model", "o3"]) == [
        "resume",
        "abc-123",
        "--model",
        "o3",
    ]
    assert plugin.resume_args("abc-123", ["resume", "old", "--model", "o3"]) == [
        "resume",
        "abc-123",
        "--model",
        "o3",
    ]


def test_pregenerate_thread_id_codex_returns_none(plugin: CodexPlugin) -> None:
    assert plugin.pregenerate_thread_id() is None


@pytest.mark.asyncio
async def test_restart_unpersisted_session_starts_new_thread(
    plugin: CodexPlugin, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC)
    session = SessionRecord(
        id="sess-1",
        backend="codex",
        source=SessionSource.MANAGED,
        transport="codex_app_server",
        title="t",
        cwd="/repo",
        status=SessionStatus.EXITED,
        created_at=now,
        updated_at=now,
        last_event_at=now,
        raw_log_path="/raw",
        structured_log_path="/structured",
        transport_state={"thread_id": "old-thread"},
        launch_env={"CODEX_HOME": "/target-home"},
    )
    updates: list[dict[str, Any]] = []
    events: list[tuple[str, str, SessionStatus]] = []

    class _Storage:
        def update_session(self, _session_id: str, **fields: Any) -> None:
            updates.append(fields)

    class _Runtime:
        storage = _Storage()

        def _find_launch_target(self, _target_id: str | None) -> None:
            return None

        def _agent_process_env(
            self, _backend: str, launch_env: dict[str, str], *, session_id: str
        ) -> dict[str, str]:
            assert session_id == "sess-1"
            return launch_env

        async def _record_system_event(
            self, _session_id: str, text: str, *, status: SessionStatus
        ) -> None:
            events.append((_session_id, text, status))

    adapter = MagicMock()
    adapter.start_session = AsyncMock(return_value="new-thread")
    plugin.adapter = adapter
    monkeypatch.setattr(plugin, "client_factory", MagicMock(return_value=MagicMock()))
    monkeypatch.setattr(plugin, "_effective_args", lambda *_a: ["--arg"])
    monkeypatch.setattr(plugin, "_effective_config_overrides", lambda *_a: ["x=1"])
    monkeypatch.setattr(plugin, "_register_rate_limit_probe", AsyncMock())

    await plugin.restart_unpersisted_session(_Runtime(), session)  # type: ignore[arg-type]

    adapter.start_session.assert_awaited_once()
    assert adapter.start_session.await_args.kwargs["launch_env"] == {
        "CODEX_HOME": "/target-home"
    }
    assert updates == [
        {
            "transport_state": {"thread_id": "new-thread"},
            "status": SessionStatus.IDLE,
        }
    ]
    assert events == [
        (
            "sess-1",
            "Codex started a fresh thread because the previous thread had no "
            "persisted transcript",
            SessionStatus.IDLE,
        )
    ]


@pytest.mark.asyncio
async def test_restore_session_starts_fresh_thread_when_rollout_is_missing(
    plugin: CodexPlugin, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC)
    session = SessionRecord(
        id="sess-1",
        backend="codex",
        source=SessionSource.MANAGED,
        transport="codex_app_server",
        title="t",
        cwd="/repo",
        status=SessionStatus.EXITED,
        created_at=now,
        updated_at=now,
        last_event_at=now,
        raw_log_path="/raw",
        structured_log_path="/structured",
        transport_state={"thread_id": "old-thread"},
    )
    runtime = MagicMock()
    runtime._find_launch_target.return_value = None
    runtime._has_durable_conversation.return_value = False
    monkeypatch.setattr(plugin, "conversation_exists", AsyncMock(return_value=False))
    fresh_start = AsyncMock()
    monkeypatch.setattr(plugin, "restart_unpersisted_session", fresh_start)

    await plugin.restore_session(runtime, session)

    fresh_start.assert_awaited_once_with(runtime, session)


@pytest.mark.asyncio
async def test_restore_session_rejects_missing_rollout_with_conversation_events(
    plugin: CodexPlugin, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC)
    session = SessionRecord(
        id="sess-1",
        backend="codex",
        source=SessionSource.MANAGED,
        transport="codex_app_server",
        title="t",
        cwd="/repo",
        status=SessionStatus.EXITED,
        created_at=now,
        updated_at=now,
        last_event_at=now,
        raw_log_path="/raw",
        structured_log_path="/structured",
        transport_state={"thread_id": "old-thread"},
    )
    updates: list[dict[str, Any]] = []
    events: list[tuple[str, str, SessionStatus]] = []

    class _Storage:
        def update_session(self, _session_id: str, **fields: Any) -> None:
            updates.append(fields)

    class _Runtime:
        storage = _Storage()

        def _find_launch_target(self, _target_id: str | None) -> None:
            return None

        def _has_durable_conversation(self, _session_id: str) -> bool:
            return True

        async def _record_system_event(
            self, _session_id: str, text: str, *, status: SessionStatus
        ) -> None:
            events.append((_session_id, text, status))

    runtime = _Runtime()
    monkeypatch.setattr(plugin, "conversation_exists", AsyncMock(return_value=False))
    fresh_start = AsyncMock()
    monkeypatch.setattr(plugin, "restart_unpersisted_session", fresh_start)

    await plugin.restore_session(runtime, session)  # type: ignore[arg-type]

    fresh_start.assert_not_awaited()
    assert updates == [{"status": SessionStatus.ERROR}]
    assert events == [
        (
            "sess-1",
            "Codex session restore failed: the native rollout is missing for a "
            "session with recorded conversation events",
            SessionStatus.ERROR,
        )
    ]


def test_codex_rollout_uuid_regex(plugin: CodexPlugin) -> None:
    filename = (
        "rollout-2026-05-16T12-00-00-" "01234567-89ab-cdef-0123-456789abcdef.jsonl"
    )
    match = plugin._ROLLOUT_UUID_RE.search(filename)
    assert match is not None
    assert match.group(1) == "01234567-89ab-cdef-0123-456789abcdef"
    assert plugin._ROLLOUT_UUID_RE.search("rollout-nope.jsonl") is None


def test_codex_rollout_matches_cwd_top_level(
    plugin: CodexPlugin, tmp_path: Path
) -> None:
    log = tmp_path / "rollout-2026-05-16T12-00-00-abc.jsonl"
    log.write_text(
        json.dumps({"id": "abc", "cwd": "/Users/me/proj", "timestamp": "..."}) + "\n"
    )

    assert plugin._codex_rollout_matches_cwd(log, "/Users/me/proj") is True
    assert plugin._codex_rollout_matches_cwd(log, "/Users/me/other") is False


def test_codex_rollout_matches_cwd_nested_payload(
    plugin: CodexPlugin, tmp_path: Path
) -> None:
    log = tmp_path / "rollout-2026-05-16T12-00-00-abc.jsonl"
    log.write_text(
        json.dumps(
            {
                "type": "session_meta",
                "payload": {"id": "abc", "cwd": "/Users/me/proj"},
            }
        )
        + "\n"
    )

    assert plugin._codex_rollout_matches_cwd(log, "/Users/me/proj") is True


def test_codex_rollout_matches_cwd_missing_or_bad_json(
    plugin: CodexPlugin, tmp_path: Path
) -> None:
    log = tmp_path / "garbage.jsonl"
    log.write_text("not json\n")

    assert plugin._codex_rollout_matches_cwd(log, "/anywhere") is False
    assert (
        plugin._codex_rollout_matches_cwd(tmp_path / "missing.jsonl", "/anywhere")
        is False
    )


def test_find_codex_thread_id_local_filters_by_cwd_and_since(
    plugin: CodexPlugin, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    codex_home = tmp_path / "codex"
    sessions_dir = codex_home / "sessions" / "2026" / "05" / "16"
    sessions_dir.mkdir(parents=True)
    older_uuid = "11111111-1111-1111-1111-111111111111"
    newer_uuid = "22222222-2222-2222-2222-222222222222"
    ignored_uuid = "33333333-3333-3333-3333-333333333333"
    older = sessions_dir / f"rollout-2026-05-16T12-00-00-{older_uuid}.jsonl"
    newer = sessions_dir / f"rollout-2026-05-16T12-00-01-{newer_uuid}.jsonl"
    ignored = sessions_dir / f"rollout-2026-05-16T12-00-02-{ignored_uuid}.jsonl"
    older.write_text(json.dumps({"cwd": "/repo"}) + "\n")
    newer.write_text(json.dumps({"payload": {"cwd": "/repo"}}) + "\n")
    ignored.write_text(json.dumps({"cwd": "/other"}) + "\n")
    older_ts = datetime(2026, 5, 16, 12, 0, 0, tzinfo=UTC).timestamp()
    newer_ts = datetime(2026, 5, 16, 12, 0, 1, tzinfo=UTC).timestamp()
    ignored_ts = datetime(2026, 5, 16, 12, 0, 2, tzinfo=UTC).timestamp()
    os.utime(older, (older_ts, older_ts))
    os.utime(newer, (newer_ts, newer_ts))
    os.utime(ignored, (ignored_ts, ignored_ts))
    monkeypatch.setenv("CODEX_HOME", str(codex_home))

    found = plugin._find_codex_thread_id_local(
        "/repo", datetime(2026, 5, 16, 11, 59, 59, tzinfo=UTC)
    )

    assert found == newer_uuid


def test_find_codex_thread_id_local_honors_config_dir(
    plugin: CodexPlugin, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The rollout lives under a profile's CODEX_HOME; passing config_dir must
    # find it even when the process env points elsewhere (else the thread id is
    # never captured and the session can't resume).
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "default"))
    profile = tmp_path / "profile"
    sessions_dir = profile / "sessions" / "2026" / "05" / "16"
    sessions_dir.mkdir(parents=True)
    uuid = "44444444-4444-4444-4444-444444444444"
    roll = sessions_dir / f"rollout-2026-05-16T12-00-00-{uuid}.jsonl"
    roll.write_text(json.dumps({"cwd": "/repo"}) + "\n")
    ts = datetime(2026, 5, 16, 12, 0, 0, tzinfo=UTC).timestamp()
    os.utime(roll, (ts, ts))

    assert (
        plugin._find_codex_thread_id_local(
            "/repo", datetime(2026, 5, 16, 11, 59, 59, tzinfo=UTC)
        )
        is None
    )
    assert (
        plugin._find_codex_thread_id_local(
            "/repo",
            datetime(2026, 5, 16, 11, 59, 59, tzinfo=UTC),
            str(profile),
        )
        == uuid
    )


@pytest.mark.asyncio
async def test_find_codex_thread_id_remote_filters_by_cwd(
    plugin: CodexPlugin, monkeypatch: pytest.MonkeyPatch
) -> None:
    uuid_a = "11111111-1111-1111-1111-111111111111"
    uuid_b = "22222222-2222-2222-2222-222222222222"
    payload = (
        f"/r/.codex/sessions/2099/01/01/rollout-2099-01-01T00-00-00-{uuid_a}.jsonl"
        "\t"
        f'{{"id": "{uuid_a}", "cwd": "/other/proj"}}\n'
        f"/r/.codex/sessions/2099/01/01/rollout-2099-01-01T00-00-01-{uuid_b}.jsonl"
        "\t"
        f'{{"id": "{uuid_b}", "cwd": "/remote/proj"}}\n'
    )

    async def fake_ssh_capture(self: SshLaunchTargetConfig, _remote_cmd: str) -> str:
        return payload

    monkeypatch.setattr(SshLaunchTargetConfig, "ssh_capture", fake_ssh_capture)

    found = await plugin._find_codex_thread_id_remote(
        "/remote/proj",
        datetime(2026, 1, 1, tzinfo=UTC),
        SshLaunchTargetConfig(id="t", name="t", ssh_destination="remote"),
    )

    assert found == uuid_b


@pytest.mark.asyncio
async def test_capture_thread_id_pulls_uuid_from_filename(
    plugin: CodexPlugin, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: dict[str, object] = {}

    class _Session:
        transport_state: dict[str, object] = {}
        launch_env: dict[str, str] = {}

    class _Storage:
        def get_session(self, _sid: str) -> _Session:
            return _Session()

        def update_session(self, sid: str, **fields: object) -> None:
            captured[sid] = fields

    class _Runtime:
        storage = _Storage()
        _thread_id_watchers: dict[str, Any] = {}

    cwd = "/Users/me/proj"
    codex_home = tmp_path / "codex"
    sessions_dir = codex_home / "sessions" / "2026" / "05" / "16"
    sessions_dir.mkdir(parents=True)
    uuid_str = "01234567-89ab-cdef-0123-456789abcdef"
    rollout = sessions_dir / f"rollout-2026-05-16T12-00-00-{uuid_str}.jsonl"
    rollout.write_text(json.dumps({"id": uuid_str, "cwd": cwd}) + "\n")
    monkeypatch.setenv("CODEX_HOME", str(codex_home))

    async def fake_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr("waypoint.backends.codex.plugin.asyncio.sleep", fake_sleep)

    await plugin.capture_thread_id(
        _Runtime(),  # type: ignore[arg-type]
        "sess-1",
        cwd,
        datetime.now(UTC),
        None,
    )

    assert captured["sess-1"] == {"transport_state": {"thread_id": uuid_str}}


def test_parse_token_count_record_returns_snapshot() -> None:
    record = {
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {
                "last_token_usage": {
                    "total_tokens": 8000,
                    "input_tokens": 6000,
                    "cached_input_tokens": 1500,
                    "output_tokens": 400,
                    "reasoning_output_tokens": 100,
                },
                "model_context_window": 200000,
            },
        },
    }
    snapshot = _parse_token_count_record(record)
    assert snapshot is not None
    assert snapshot.used_tokens == 8000
    assert snapshot.context_window_tokens == 200000
    assert snapshot.source == "codex"
    assert snapshot.breakdown == {
        "input_tokens": 6000,
        "cached_input_tokens": 1500,
        "output_tokens": 400,
        "reasoning_output_tokens": 100,
    }


def test_parse_token_count_record_ignores_non_token_count() -> None:
    assert _parse_token_count_record({"type": "session_meta", "payload": {}}) is None
    assert (
        _parse_token_count_record({"type": "event_msg", "payload": {"type": "other"}})
        is None
    )


def test_parse_token_count_record_omits_zero_breakdown_fields() -> None:
    record = {
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {
                "last_token_usage": {
                    "total_tokens": 100,
                    "input_tokens": 100,
                    "cached_input_tokens": 0,
                },
                "model_context_window": 50000,
            },
        },
    }
    snapshot = _parse_token_count_record(record)
    assert snapshot is not None
    assert "cached_input_tokens" not in snapshot.breakdown


def _token_count_line(total: int) -> str:
    return json.dumps(
        {
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {
                    "last_token_usage": {"total_tokens": total, "input_tokens": total},
                    "model_context_window": 200000,
                },
            },
        }
    )


@pytest.mark.asyncio
async def test_rollout_drain_publishes_and_dedupes(tmp_path: Path) -> None:
    runtime = MagicMock()
    runtime.update_session_fields = AsyncMock()
    source = CodexRolloutUsageSource("sess-1", runtime)

    path = tmp_path / "rollout.jsonl"
    path.write_text(
        "\n".join(
            [
                json.dumps({"type": "session_meta", "payload": {"cwd": "/x"}}),
                _token_count_line(5000),
                _token_count_line(5000),  # unchanged -> deduped
                _token_count_line(9000),
            ]
        )
        + "\n"
    )

    await source._drain(path)

    # 5000 (publish), 5000 (dedup), 9000 (publish) => two publishes
    assert runtime.update_session_fields.call_count == 2
    snapshots = [
        c.kwargs["context_usage"] for c in runtime.update_session_fields.call_args_list
    ]
    assert [s.used_tokens for s in snapshots] == [5000, 9000]
    assert snapshots[0].context_window_tokens == 200000
    assert all(
        c.args[0] == "sess-1" for c in runtime.update_session_fields.call_args_list
    )


def test_sessions_of_one_codex_home_share_a_restore_lane(
    plugin: CodexPlugin, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "home"))

    def lane(launch_env: dict[str, str], launch_target_id: str | None = None) -> Any:
        session = MagicMock(launch_env=launch_env, launch_target_id=launch_target_id)
        return plugin.restore_lane(MagicMock(), session)

    assert lane({}) == lane({"CODEX_HOME": str(tmp_path / "home")})
    assert lane({}) != lane({"CODEX_HOME": str(tmp_path / "profile")})
    # A launch target keeps its homes on its own host.
    assert lane({}, "s0") == lane({}, "s0")
    assert lane({}, "s0") != lane({}) and lane({}, "s0") != lane({}, "s1")
