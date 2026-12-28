"""An account profile's default usage source: launch precedence, schedules,
profile switches, config validation and the doctor check."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException

from test_launch_settings import _session as _tmux_session
from test_launch_settings import (
    _write_claude_onboarding_complete,
    _write_claude_thread,
)
from test_usage_limit_source import (
    _ACCOUNT_KEY,
    _CodexAdapter,
    _FakeProvider,
    _seed_preset,
    _session,
)
from waypoint.backends.account_profiles import redacted_profile_metadata
from waypoint.backends.codex.schemas import CodexThreadImportRequest
from waypoint.launch_targets import SshLaunchTargetConfig
from waypoint.presets import (
    resolve_schedule_create_request,
    resolve_session_create_request,
)
from waypoint.runtime import SessionRuntime
from waypoint.schemas import (
    PLUGIN_USAGE_SELECTION,
    AccountProbeResult,
    LaunchSettingsUpdateRequest,
    ProviderUsageSnapshot,
    ScheduleCreateRequest,
    ScheduleLaunchRequest,
    SessionCreateRequest,
    SessionLaunchRequest,
    SessionRateLimitUsage,
    SessionRecord,
    SessionSource,
    SessionStatus,
    UsageLimitSourceUpdateRequest,
    UsageSelection,
)
from waypoint.settings import AssistantConfig, Settings
from waypoint.storage import Storage
from waypoint.usage_providers.service import UsageProviderService

pytestmark = pytest.mark.asyncio

PLUGIN = PLUGIN_USAGE_SELECTION
LUMID = UsageSelection("usage_provider", "lumid", _ACCOUNT_KEY)
OTHER = UsageSelection("usage_provider", "ocgo", _ACCOUNT_KEY)


class _TwoAccounts(_FakeProvider):
    def buckets(self) -> list[ProviderUsageSnapshot]:
        first = super().buckets()
        second = first[0].model_copy(
            update={"account_key": "hmac:v1:b@x.com", "account_label": "b@x.com"}
        )
        return [*first, second]


def _profiles(tmp_path: Path, provider: str = "lumid") -> dict[str, Any]:
    return {
        "account_profiles": {
            "work": {
                "label": "Work",
                "config_dir": str(tmp_path / "codex-work"),
                "usage_provider": provider,
            },
            "home": {"label": "Home", "config_dir": str(tmp_path / "codex-home")},
        }
    }


# Disabled entries make the ids known to the config without building providers;
# the tests install their own doubles.
_PROVIDER_CONFIG = [
    {"id": "lumid", "token_env": "LUMID_TOKENS", "enabled": False},
    {"id": "ocgo", "token_env": "LUMID_TOKENS", "enabled": False},
]


def _set_accounts(runtime: SessionRuntime, *providers: _FakeProvider) -> None:
    installed = providers or (_FakeProvider("lumid"), _FakeProvider("ocgo"))
    runtime.usage_providers = UsageProviderService(
        list(installed), observer=runtime._project_provider_sessions
    )


def _runtime(
    tmp_path: Path,
    *providers: _FakeProvider,
    profiles: dict[str, Any] | None = None,
    **settings: Any,
) -> SessionRuntime:
    config = Settings(
        data_dir=tmp_path / "data",
        plugin_configs={"codex": profiles or _profiles(tmp_path)},
        usage_providers=_PROVIDER_CONFIG,
        **settings,
    )
    config.ensure_dirs()
    runtime = SessionRuntime(config, Storage(config.database_path))
    _set_accounts(runtime, *providers)
    runtime.registry.get("codex").adapter = _CodexAdapter()  # type: ignore[attr-defined]
    return runtime


def _request(**fields: Any) -> SessionCreateRequest:
    return SessionCreateRequest(
        **{
            "backend": "codex",
            "cwd": "/tmp",
            "transport": "codex_app_server",
            "account_profile_id": "work",
            **fields,
        }
    )


def _selected(runtime: SessionRuntime, session: SessionRecord) -> UsageSelection:
    return UsageSelection.of(runtime.get_session(session.id))


async def _launch(runtime: SessionRuntime, **fields: Any) -> UsageSelection:
    session = await runtime.create_session(_request(**fields))
    return _selected(runtime, session)


# ── launch precedence ────────────────────────────────────────────────────────


async def test_launch_without_a_choice_starts_on_the_profile_default(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path)
    session = await runtime.create_session(_request())
    assert _selected(runtime, session) == LUMID
    usage = runtime.get_session(session.id).rate_limit_usage
    assert usage is not None and usage.origin == "usage_provider"


@pytest.mark.parametrize("choice", [PLUGIN, OTHER], ids=["agent", "other-provider"])
async def test_explicit_choice_beats_the_default(
    tmp_path: Path, choice: UsageSelection
) -> None:
    runtime = _runtime(tmp_path)
    assert await _launch(runtime, **choice.as_fields()) == choice


async def test_preset_provider_beats_the_default(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    _seed_preset(runtime.storage, "p", **OTHER.as_fields())
    resolved, _ = resolve_session_create_request(
        runtime.storage,
        SessionLaunchRequest(
            backend="codex", cwd="/tmp", account_profile_id="work", preset_id="p"
        ),
    )
    assert runtime._effective_usage_selection(resolved) == OTHER


async def test_preset_saved_with_agent_is_not_a_choice(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    _seed_preset(
        runtime.storage,
        "p",
        backend="codex",
        account_profile_id="work",
        usage_limit_source="plugin",
    )
    resolved, _ = resolve_session_create_request(
        runtime.storage, SessionLaunchRequest(cwd="/tmp", preset_id="p")
    )
    assert runtime._effective_usage_selection(resolved) == LUMID


async def test_explicit_agent_survives_a_provider_preset(tmp_path: Path) -> None:
    # A form that applied a provider preset and was changed to Agent by hand
    # sends that Agent; the preset overlay must not bring the provider back.
    runtime = _runtime(tmp_path)
    _seed_preset(runtime.storage, "p", **OTHER.as_fields())
    resolved, _ = resolve_session_create_request(
        runtime.storage,
        SessionLaunchRequest(
            backend="codex",
            cwd="/tmp",
            account_profile_id="work",
            preset_id="p",
            **PLUGIN.as_fields(),
        ),
    )
    session = await runtime.create_session(resolved)
    assert _selected(runtime, session) == PLUGIN


@pytest.mark.parametrize("inherited", [PLUGIN, OTHER], ids=["agent", "provider"])
async def test_spawner_source_beats_the_default(
    tmp_path: Path, inherited: UsageSelection
) -> None:
    runtime = _runtime(tmp_path)
    _session(
        runtime.storage,
        "parent",
        account_profile_id="work",
        **inherited.as_fields(),
    )
    assert await _launch(runtime, spawner_session_id="parent") == inherited


async def test_child_on_another_account_takes_its_profile_default(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path)
    _session(runtime.storage, "parent", **OTHER.as_fields())
    assert await _launch(runtime, spawner_session_id="parent") == LUMID


async def test_child_of_an_unavailable_source_takes_the_default(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path)
    _session(
        runtime.storage,
        "parent",
        account_profile_id="work",
        usage_limit_source="usage_provider",
        usage_provider_id="lumid",
        usage_provider_account_key="hmac:v1:gone",
    )
    assert await _launch(runtime, spawner_session_id="parent") == LUMID


# ── a default never fails a launch ───────────────────────────────────────────


@pytest.mark.parametrize(
    "provider",
    [_FakeProvider("lumid", empty=True), _TwoAccounts("lumid"), None],
    ids=["no-account", "two-accounts", "disabled"],
)
async def test_unresolvable_default_starts_on_agent(
    tmp_path: Path, provider: _FakeProvider | None
) -> None:
    providers = (provider,) if provider else (_FakeProvider("ocgo"),)
    runtime = _runtime(tmp_path, *providers)
    assert await _launch(runtime) == PLUGIN


async def test_launch_target_override_names_its_own_provider(tmp_path: Path) -> None:
    target = SshLaunchTargetConfig.model_validate(
        {
            "id": "box",
            "name": "Box",
            "ssh_destination": "box",
            "plugin_configs": {
                "codex": {
                    "account_profiles": {
                        "work": {
                            "label": "Work",
                            "config_dir": "~/w",
                            "usage_provider": "ocgo",
                        }
                    }
                }
            },
        }
    )
    runtime = _runtime(tmp_path, ssh_targets=[target])
    assert runtime._profile_usage_default("codex", "work", "box") == OTHER
    assert runtime._profile_usage_default("codex", "work", None) == LUMID


# ── existing sessions stay, and can still choose ─────────────────────────────


async def test_refresh_leaves_existing_sessions_on_their_source(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path)
    _session(runtime.storage, "old", account_profile_id="work")
    assert runtime.usage_providers is not None
    await runtime.usage_providers.refresh_one("lumid")
    await runtime.usage_providers.refresh_one("ocgo")
    assert UsageSelection.of(runtime.get_session("old")) == PLUGIN


async def test_source_of_a_profile_session_can_be_changed(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    session = await runtime.create_session(_request())
    changed = await runtime.set_usage_limit_source(
        session.id, UsageLimitSourceUpdateRequest(usage_limit_source="plugin")
    )
    assert UsageSelection.of(changed) == PLUGIN


# ── derived sessions copy their source ───────────────────────────────────────


async def test_new_copies_the_source_not_the_default(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    _session(
        runtime.storage,
        "src",
        account_profile_id="work",
        transport="codex_app_server",
    )
    child = await runtime.clone_session_launch("src")
    assert _selected(runtime, child) == PLUGIN


def _fake_codex_import(
    runtime: SessionRuntime, monkeypatch: pytest.MonkeyPatch
) -> list[str]:
    """Stand in for the codex thread import, recording the threads it takes."""
    imported: list[str] = []

    async def fake_import(
        _rt: Any, request: CodexThreadImportRequest, **_: Any
    ) -> SessionRecord:
        imported.append(request.thread_id)
        return _session(
            runtime.storage, request.thread_id, transport="codex_app_server"
        )

    monkeypatch.setattr(runtime.registry.get("codex"), "import_thread", fake_import)
    return imported


async def test_imported_thread_takes_the_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _runtime(tmp_path)
    _fake_codex_import(runtime, monkeypatch)
    session = await runtime.import_thread(
        "codex", {"thread_id": "t1", "account_profile_id": "work"}
    )
    assert _selected(runtime, session) == LUMID


async def test_assistant_on_the_profile_takes_the_default(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    runtime.settings.assistant = AssistantConfig(
        backend="codex",
        transport="codex_app_server",
        account_profile_id="work",
    )
    await runtime._ensure_assistant_session()
    assert runtime.assistant_session_id is not None
    assistant = runtime.get_session(runtime.assistant_session_id)
    assert assistant.source == SessionSource.ASSISTANT
    assert UsageSelection.of(assistant) == LUMID


# ── the personal assistant ───────────────────────────────────────────────────


def _assistant_runtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *providers: _FakeProvider,
    profile: str | None,
    start: UsageSelection,
) -> SessionRuntime:
    """A runtime whose live assistant is on ``profile`` reading from ``start``."""
    runtime = _runtime(tmp_path, *providers)
    runtime.settings.assistant = AssistantConfig(backend="codex")
    _session(
        runtime.storage,
        "live",
        source=SessionSource.ASSISTANT,
        account_profile_id=profile,
        transport="codex_app_server",
        **start.as_fields(),
    )
    runtime.assistant_session_id = "live"

    async def retire(*_: Any) -> None:
        return None

    monkeypatch.setattr(runtime, "_retire_previous_assistant", retire)
    return runtime


def _assistant_source(runtime: SessionRuntime) -> UsageSelection:
    assert runtime.assistant_session_id != "live"
    assert runtime.assistant_session_id is not None
    return UsageSelection.of(runtime.get_session(runtime.assistant_session_id))


async def test_assistant_takes_the_default_of_the_profile_it_moves_to(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _assistant_runtime(tmp_path, monkeypatch, profile="home", start=PLUGIN)
    await runtime.reset_assistant(
        account_profile_id="work", account_profile_supplied=True
    )
    assert _assistant_source(runtime) == LUMID


@pytest.mark.parametrize("current", [PLUGIN, OTHER], ids=["agent", "provider"])
async def test_assistant_on_the_same_account_keeps_its_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, current: UsageSelection
) -> None:
    runtime = _assistant_runtime(tmp_path, monkeypatch, profile="work", start=current)
    await runtime.reset_assistant(transport="codex_app_server")
    assert _assistant_source(runtime) == current


@pytest.mark.parametrize(
    ("profile", "choice"),
    [("work", PLUGIN), ("home", OTHER)],
    ids=["agent-on-the-default-profile", "provider-on-another"],
)
async def test_assistant_replacement_takes_a_chosen_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    profile: str,
    choice: UsageSelection,
) -> None:
    runtime = _assistant_runtime(tmp_path, monkeypatch, profile="home", start=PLUGIN)
    await runtime.reset_assistant(
        account_profile_id=profile, account_profile_supplied=True, usage=choice
    )
    assert _assistant_source(runtime) == choice


@pytest.mark.parametrize(
    ("choice", "expected"),
    [(None, LUMID), (PLUGIN, PLUGIN), (OTHER, OTHER)],
    ids=["default", "agent", "provider"],
)
async def test_attached_thread_takes_the_default_or_the_choice(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    choice: UsageSelection | None,
    expected: UsageSelection,
) -> None:
    runtime = _assistant_runtime(tmp_path, monkeypatch, profile="home", start=PLUGIN)
    _fake_codex_import(runtime, monkeypatch)
    await runtime.attach_assistant(
        backend="codex", thread_id="t1", account_profile_id="work", usage=choice
    )
    assert _assistant_source(runtime) == expected


async def test_attaching_with_an_unavailable_choice_imports_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _assistant_runtime(tmp_path, monkeypatch, profile="home", start=PLUGIN)
    imported = _fake_codex_import(runtime, monkeypatch)
    with pytest.raises(HTTPException) as exc_info:
        await runtime.attach_assistant(
            backend="codex",
            thread_id="t1",
            account_profile_id="work",
            usage=LUMID._replace(account_key="gone"),
        )
    assert exc_info.value.status_code == 409
    assert imported == []
    assert runtime.assistant_session_id == "live"


async def test_provider_accounts_load_before_boot_launches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A due schedule or the assistant's launch reads the default at boot.
    order: list[str] = []

    class _Recording(_FakeProvider):
        def load_durable(self) -> None:
            order.append("load")

    runtime = _runtime(tmp_path, _Recording("lumid"))

    async def start_scheduler() -> None:
        order.append("scheduler")

    monkeypatch.setattr(runtime.scheduler, "start", start_scheduler)
    monkeypatch.setattr(
        runtime.assistant_boot, "start", lambda: order.append("assistant")
    )
    await runtime.start()
    try:
        assert order[:3] == ["load", "assistant", "scheduler"]
    finally:
        await runtime.stop()


# ── schedules resolve the default when they fire ─────────────────────────────


def _schedule_request(**fields: Any) -> ScheduleCreateRequest:
    return ScheduleCreateRequest(
        **{
            "backend": "codex",
            "cwd": "/tmp",
            "transport": "codex_app_server",
            "account_profile_id": "work",
            "delay_seconds": 3600,
            **fields,
        }
    )


async def _fire(runtime: SessionRuntime, schedule_id: str) -> UsageSelection:
    schedule = runtime.storage.get_schedule(schedule_id)
    assert schedule is not None
    session_id = await runtime.scheduler._launch_session(schedule)
    return UsageSelection.of(runtime.get_session(session_id))


async def test_schedule_fires_on_agent_when_the_provider_reports_nothing(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path)
    schedule = runtime.scheduler.create_schedule(_schedule_request())
    _set_accounts(runtime, _FakeProvider("lumid", empty=True))
    assert await _fire(runtime, schedule.id) == PLUGIN


async def test_schedule_takes_the_default_that_holds_when_it_fires(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path, _FakeProvider("lumid", empty=True))
    schedule = runtime.scheduler.create_schedule(_schedule_request())
    _set_accounts(runtime, _FakeProvider("lumid"))
    assert await _fire(runtime, schedule.id) == LUMID


@pytest.mark.parametrize("choice", [PLUGIN, OTHER], ids=["agent", "provider"])
async def test_schedule_keeps_an_explicit_choice(
    tmp_path: Path, choice: UsageSelection
) -> None:
    runtime = _runtime(tmp_path)
    schedule = runtime.scheduler.create_schedule(
        _schedule_request(**choice.as_fields())
    )
    assert await _fire(runtime, schedule.id) == choice


async def test_schedule_keeps_a_preset_provider(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    _seed_preset(runtime.storage, "p", **OTHER.as_fields())
    resolved, _ = resolve_schedule_create_request(
        runtime.storage,
        ScheduleLaunchRequest(
            backend="codex",
            cwd="/tmp",
            transport="codex_app_server",
            account_profile_id="work",
            preset_id="p",
            delay_seconds=3600,
        ),
    )
    schedule = runtime.scheduler.create_schedule(resolved)
    assert await _fire(runtime, schedule.id) == OTHER


@pytest.mark.parametrize(
    ("stored", "expected"),
    [(PLUGIN, LUMID), (OTHER, OTHER)],
    ids=["agent-row-is-not-a-choice", "provider-row-is"],
)
async def test_schedule_stored_before_the_flag(
    tmp_path: Path, stored: UsageSelection, expected: UsageSelection
) -> None:
    runtime = _runtime(tmp_path)
    schedule = runtime.scheduler.create_schedule(
        _schedule_request(**stored.as_fields())
    )
    runtime.storage.connection.execute(
        "UPDATE scheduled_sessions SET usage_limit_source_explicit = 0 WHERE id = ?",
        (schedule.id,),
    )
    assert await _fire(runtime, schedule.id) == expected


async def test_schedule_with_an_unavailable_choice_still_fails(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path)
    schedule = runtime.scheduler.create_schedule(_schedule_request(**LUMID.as_fields()))
    _set_accounts(runtime, _FakeProvider("lumid", empty=True))
    with pytest.raises(HTTPException) as exc_info:
        await _fire(runtime, schedule.id)
    assert exc_info.value.status_code == 409


# ── switching profiles ───────────────────────────────────────────────────────


def _switch_runtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *providers: _FakeProvider,
    start_profile: str | None,
    start: UsageSelection,
) -> SessionRuntime:
    target = tmp_path / "claude-target"
    _write_claude_thread(target)
    _write_claude_onboarding_complete(target)

    def profile(label: str, **extra: str) -> dict[str, Any]:
        return {
            "label": label,
            "config_dir": str(target),
            "transcript_policy": "require_existing",
            "expected_account_key": "claude:work@co",
            **extra,
        }

    config = Settings(
        data_dir=tmp_path / "data",
        plugin_configs={
            "claude_code": {
                "account_profiles": {
                    "work": profile("Work", usage_provider="lumid"),
                    "home": profile("Home"),
                }
            }
        },
        usage_providers=_PROVIDER_CONFIG,
    )
    runtime = SessionRuntime(config, Storage(config.database_path))
    _set_accounts(runtime, *providers)
    _tmux_session(
        runtime,
        backend="claude_code",
        transport="tmux",
        cwd="/repo/app",
        launch_env={"CLAUDE_CONFIG_DIR": str(tmp_path / "claude-current")},
        account_profile_id=start_profile,
        **start.as_fields(),
    )
    plugin = runtime.registry.plugin_for(runtime.get_session("s1"))

    async def terminate(*_a: Any, **_k: Any) -> None:
        return None

    async def restore(_self_rt: Any, session: SessionRecord) -> None:
        runtime.storage.update_session(session.id, status=SessionStatus.IDLE)

    async def probe(*_a: Any, **_k: Any) -> AccountProbeResult:
        return AccountProbeResult(account_key="claude:work@co", account_label="w")

    monkeypatch.setattr(plugin, "terminate_session", terminate)
    monkeypatch.setattr(plugin, "restore_session", restore)
    monkeypatch.setattr("waypoint.runtime.probe_account", probe)
    return runtime


async def _switch(runtime: SessionRuntime, **fields: Any) -> UsageSelection:
    updated = await runtime.update_launch_settings(
        "s1", LaunchSettingsUpdateRequest(restart=True, **fields)
    )
    return UsageSelection.of(updated)


_SILENT = (_FakeProvider("lumid", empty=True),)
_SEVERAL = (_TwoAccounts("lumid"),)


@pytest.mark.parametrize(
    ("providers", "start_profile", "start", "target", "chosen", "expected"),
    [
        pytest.param((), "home", PLUGIN, "work", None, LUMID, id="onto"),
        pytest.param((), "home", OTHER, "work", None, LUMID, id="onto-from-provider"),
        pytest.param((), None, PLUGIN, "work", None, LUMID, id="onto-from-no-profile"),
        pytest.param((), "home", PLUGIN, "work", PLUGIN, PLUGIN, id="onto-keep-agent"),
        pytest.param((), "home", PLUGIN, "work", OTHER, OTHER, id="onto-chosen"),
        pytest.param(_SILENT, "home", PLUGIN, "work", None, PLUGIN, id="onto-silent"),
        pytest.param((), "work", LUMID, "home", None, PLUGIN, id="leaving"),
        pytest.param((), "work", LUMID, None, None, PLUGIN, id="clearing"),
        pytest.param(_SILENT, "work", LUMID, "home", None, PLUGIN, id="leaving-silent"),
        pytest.param(_SEVERAL, "work", LUMID, "home", None, LUMID, id="leaving-picked"),
        pytest.param((), "work", OTHER, "home", None, OTHER, id="leaving-other"),
        pytest.param((), "work", PLUGIN, "home", None, PLUGIN, id="leaving-on-agent"),
    ],
)
async def test_profile_switch_rule(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    providers: tuple[_FakeProvider, ...],
    start_profile: str | None,
    start: UsageSelection,
    target: str | None,
    chosen: UsageSelection | None,
    expected: UsageSelection,
) -> None:
    runtime = _switch_runtime(
        tmp_path, monkeypatch, *providers, start_profile=start_profile, start=start
    )
    reading = SessionRateLimitUsage(
        origin=start.source,
        source="claude_code",
        updated_at=datetime.now(UTC),
    )
    runtime.storage.update_session("s1", rate_limit_usage=reading)

    assert (
        await _switch(
            runtime,
            account_profile_id=target,
            **(chosen.as_fields() if chosen else {}),
        )
        == expected
    )

    usage = runtime.get_session("s1").rate_limit_usage
    if expected == start:
        assert usage == reading
    elif expected.source == "usage_provider":
        assert usage is not None and usage.origin == "usage_provider"
    else:
        assert usage is None


async def test_a_source_chosen_while_the_switch_runs_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _switch_runtime(tmp_path, monkeypatch, start_profile="work", start=LUMID)

    async def probe(*_a: Any, **_k: Any) -> AccountProbeResult:
        await runtime.set_usage_limit_source(
            "s1", UsageLimitSourceUpdateRequest(**OTHER.as_fields())
        )
        return AccountProbeResult(account_key="claude:work@co", account_label="w")

    monkeypatch.setattr("waypoint.runtime.probe_account", probe)

    assert await _switch(runtime, account_profile_id="home") == OTHER


async def test_switch_never_publishes_the_session_as_exited(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _switch_runtime(tmp_path, monkeypatch, start_profile="home", start=PLUGIN)
    published: list[SessionStatus] = []
    monkeypatch.setattr(
        runtime,
        "_publish_session_state",
        lambda session_id: published.append(runtime.get_session(session_id).status),
    )

    await _switch(runtime, account_profile_id="work")

    assert published
    assert SessionStatus.EXITED not in published


async def test_switching_with_an_unavailable_choice_leaves_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _switch_runtime(tmp_path, monkeypatch, start_profile="home", start=PLUGIN)
    with pytest.raises(HTTPException) as exc_info:
        await _switch(
            runtime,
            account_profile_id="work",
            usage_limit_source="usage_provider",
            usage_provider_id="lumid",
            usage_provider_account_key="gone",
        )
    assert exc_info.value.status_code == 409
    assert runtime.get_session("s1").account_profile_id == "home"


# ── config mistakes are said ─────────────────────────────────────────────────


def _settings_with(provider: str, **extra: Any) -> Settings:
    return Settings(
        plugin_configs={
            "codex": {
                "account_profiles": {
                    "work": {
                        "label": "Work",
                        "config_dir": "~/w",
                        "usage_provider": provider,
                    }
                }
            }
        },
        **extra,
    )


async def test_unknown_provider_is_a_config_error() -> None:
    with pytest.raises(ValueError, match="'work'.*'lumdi'"):
        _settings_with("lumdi", usage_providers=_PROVIDER_CONFIG)


async def test_unknown_provider_in_a_target_override_is_a_config_error() -> None:
    target = {
        "id": "box",
        "name": "Box",
        "ssh_destination": "box",
        "plugin_configs": {
            "codex": {
                "account_profiles": {
                    "work": {
                        "label": "Work",
                        "config_dir": "~/w",
                        "usage_provider": "nope",
                    }
                }
            }
        },
    }
    with pytest.raises(ValueError, match="'work'.*'box'.*'nope'"):
        _settings_with("lumid", usage_providers=_PROVIDER_CONFIG, ssh_targets=[target])


@pytest.mark.parametrize(
    ("providers", "ok", "says"),
    [
        ((_FakeProvider("lumid"),), True, "new sessions"),
        ((_FakeProvider("lumid", empty=True),), True, "no account"),
        ((_TwoAccounts("lumid"),), False, "2 accounts"),
        ((), True, "disabled"),
    ],
    ids=["one", "none", "several", "disabled"],
)
async def test_doctor_says_why_the_default_does_not_apply(
    tmp_path: Path,
    providers: tuple[_FakeProvider, ...],
    ok: bool,
    says: str,
) -> None:
    runtime = _runtime(tmp_path, _FakeProvider("ocgo"), *providers)
    reports = {
        report.profile: report
        for report in await runtime.account_doctor(backend="codex")
    }
    check = next(c for c in reports["work"].checks if c.name == "usage_provider")
    assert check.ok is ok
    assert says in (check.detail or "")
    assert all(c.name != "usage_provider" for c in reports["home"].checks)


async def test_profile_metadata_names_the_provider(tmp_path: Path) -> None:
    config = Settings(
        data_dir=tmp_path,
        plugin_configs={"codex": _profiles(tmp_path)},
        usage_providers=_PROVIDER_CONFIG,
    )
    rows = {row["id"]: row for row in redacted_profile_metadata(config, "codex")}
    assert rows["work"]["usage_provider"] == "lumid"
    assert "usage_provider" not in rows["home"]
    assert set(rows["work"]) == {"id", "label", "config_dir_key", "usage_provider"}
