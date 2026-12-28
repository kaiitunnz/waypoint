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
    AccountProbeResult,
    AssistantAttachRequest,
    AssistantResetRequest,
    LaunchSettingsUpdateRequest,
    ProviderUsageSnapshot,
    ScheduleCreateRequest,
    ScheduleLaunchRequest,
    SessionCreateRequest,
    SessionLaunchRequest,
    SessionPresetRecord,
    SessionPresetSpec,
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

PLUGIN = UsageSelection("plugin", None, None)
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
    {"id": "lumid", "token_env": "PR743_TOKENS", "enabled": False},
    {"id": "ocgo", "token_env": "PR743_TOKENS", "enabled": False},
]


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
    installed = providers or (_FakeProvider("lumid"), _FakeProvider("ocgo"))
    runtime.usage_providers = UsageProviderService(
        list(installed), observer=runtime._project_provider_sessions
    )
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


def _selection_fields(selection: UsageSelection) -> dict[str, Any]:
    return {
        "usage_limit_source": selection.source,
        "usage_provider_id": selection.provider_id,
        "usage_provider_account_key": selection.account_key,
    }


def _preset(storage: Storage, preset_id: str, **spec: Any) -> None:
    now = datetime.now(UTC)
    storage.create_session_preset(
        SessionPresetRecord(
            id=preset_id,
            name=preset_id,
            spec=SessionPresetSpec(**spec),
            created_at=now,
            updated_at=now,
        )
    )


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
    assert await _launch(runtime, **_selection_fields(choice)) == choice


async def test_preset_provider_beats_the_default(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    _preset(runtime.storage, "p", **_selection_fields(OTHER))
    resolved, _ = resolve_session_create_request(
        runtime.storage,
        SessionLaunchRequest(
            backend="codex", cwd="/tmp", account_profile_id="work", preset_id="p"
        ),
    )
    assert runtime._effective_usage_selection(resolved) == OTHER


async def test_preset_saved_with_agent_is_not_a_choice(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    _preset(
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
    _preset(runtime.storage, "p", **_selection_fields(OTHER))
    resolved, _ = resolve_session_create_request(
        runtime.storage,
        SessionLaunchRequest(
            backend="codex",
            cwd="/tmp",
            account_profile_id="work",
            preset_id="p",
            **_selection_fields(PLUGIN),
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
        **_selection_fields(inherited),
    )
    assert await _launch(runtime, spawner_session_id="parent") == inherited


async def test_child_on_another_account_takes_its_profile_default(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path)
    _session(runtime.storage, "parent", **_selection_fields(OTHER))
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


async def test_imported_thread_takes_the_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _runtime(tmp_path)
    plugin = runtime.registry.get("codex")

    async def fake_import(
        _rt: Any, request: CodexThreadImportRequest, **_: Any
    ) -> SessionRecord:
        return _session(runtime.storage, "imported", transport="codex_app_server")

    monkeypatch.setattr(plugin, "import_thread", fake_import)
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
        **_selection_fields(start),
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
    plugin = runtime.registry.get("codex")

    async def fake_import(
        _rt: Any, request: CodexThreadImportRequest, **_: Any
    ) -> SessionRecord:
        return _session(runtime.storage, "adopted", transport="codex_app_server")

    monkeypatch.setattr(plugin, "import_thread", fake_import)
    await runtime.attach_assistant(
        backend="codex", thread_id="t1", account_profile_id="work", usage=choice
    )
    assert _assistant_source(runtime) == expected


async def test_unavailable_assistant_source_names_its_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _assistant_runtime(
        tmp_path,
        monkeypatch,
        _FakeProvider("lumid", empty=True),
        profile="work",
        start=LUMID,
    )
    with pytest.raises(HTTPException) as exc_info:
        await runtime.reset_assistant()
    assert exc_info.value.status_code == 409
    detail = str(exc_info.value.detail)
    assert "the assistant" in detail and "the assistant's settings" in detail


async def test_assistant_requests_name_their_source() -> None:
    body = AssistantResetRequest(usage_limit_source="plugin")
    assert UsageSelection.requested(body) == PLUGIN
    assert UsageSelection.requested(AssistantResetRequest()) is None
    attach = AssistantAttachRequest(
        backend="codex", thread_id="t", **_selection_fields(OTHER)
    )
    assert UsageSelection.requested(attach) == OTHER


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


def _set_accounts(runtime: SessionRuntime, *providers: _FakeProvider) -> None:
    runtime.usage_providers = UsageProviderService(
        list(providers), observer=runtime._project_provider_sessions
    )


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
        _schedule_request(**_selection_fields(choice))
    )
    assert await _fire(runtime, schedule.id) == choice


async def test_schedule_keeps_a_preset_provider(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    _preset(runtime.storage, "p", **_selection_fields(OTHER))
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
        _schedule_request(**_selection_fields(stored))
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
    schedule = runtime.scheduler.create_schedule(
        _schedule_request(**_selection_fields(LUMID))
    )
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
    installed = providers or (_FakeProvider("lumid"), _FakeProvider("ocgo"))
    runtime.usage_providers = UsageProviderService(
        list(installed), observer=runtime._project_provider_sessions
    )
    _tmux_session(
        runtime,
        backend="claude_code",
        transport="tmux",
        cwd="/repo/app",
        launch_env={"CLAUDE_CONFIG_DIR": str(tmp_path / "claude-current")},
        account_profile_id=start_profile,
        **_selection_fields(start),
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


@pytest.mark.parametrize(
    ("start_profile", "start", "update", "expected"),
    [
        pytest.param("home", PLUGIN, "work", LUMID, id="onto-takes-default"),
        pytest.param("home", OTHER, "work", LUMID, id="onto-replaces-a-provider"),
        pytest.param(None, PLUGIN, "work", LUMID, id="onto-from-no-profile"),
        pytest.param("work", LUMID, "home", PLUGIN, id="leaving-the-default"),
        pytest.param("work", LUMID, None, PLUGIN, id="clearing-on-default"),
        pytest.param("work", OTHER, "home", OTHER, id="leaving-another-source"),
        pytest.param("work", PLUGIN, "home", PLUGIN, id="leaving-on-agent"),
    ],
)
async def test_profile_switch_rule(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    start_profile: str | None,
    start: UsageSelection,
    update: str | None,
    expected: UsageSelection,
) -> None:
    runtime = _switch_runtime(
        tmp_path, monkeypatch, start_profile=start_profile, start=start
    )
    assert await _switch(runtime, account_profile_id=update) == expected
    if expected != start and expected.source == "usage_provider":
        usage = runtime.get_session("s1").rate_limit_usage
        assert usage is not None and usage.origin == "usage_provider"


async def test_switching_onto_with_a_chosen_agent_keeps_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _switch_runtime(tmp_path, monkeypatch, start_profile="home", start=PLUGIN)
    chosen = await _switch(
        runtime, account_profile_id="work", usage_limit_source="plugin"
    )
    assert chosen == PLUGIN


async def test_switching_onto_with_a_chosen_provider_takes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _switch_runtime(tmp_path, monkeypatch, start_profile="home", start=PLUGIN)
    chosen = await _switch(
        runtime, account_profile_id="work", **_selection_fields(OTHER)
    )
    assert chosen == OTHER
    usage = runtime.get_session("s1").rate_limit_usage
    assert usage is not None and usage.origin == "usage_provider"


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


async def test_leaving_while_the_provider_reports_nothing_returns_to_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _switch_runtime(
        tmp_path,
        monkeypatch,
        _FakeProvider("lumid", empty=True),
        start_profile="work",
        start=LUMID,
    )
    assert await _switch(runtime, account_profile_id="home") == PLUGIN


async def test_leaving_keeps_an_account_picked_among_several(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _switch_runtime(
        tmp_path,
        monkeypatch,
        _TwoAccounts("lumid"),
        start_profile="work",
        start=LUMID,
    )
    assert await _switch(runtime, account_profile_id="home") == LUMID


async def test_switching_onto_while_the_provider_reports_nothing_keeps_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _switch_runtime(
        tmp_path,
        monkeypatch,
        _FakeProvider("lumid", empty=True),
        start_profile="home",
        start=PLUGIN,
    )
    assert await _switch(runtime, account_profile_id="work") == PLUGIN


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


async def test_disabled_provider_is_allowed() -> None:
    assert _settings_with("lumid", usage_providers=_PROVIDER_CONFIG)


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
