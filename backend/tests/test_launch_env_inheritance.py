"""Launch-env inheritance: values copied from a session at the API boundary."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from waypoint.api import create_app
from waypoint.launch_env_inheritance import (
    inherited_launch_env,
    overlay_inherited_env,
    protected_launch_env_keys,
)
from waypoint.schemas import (
    LaunchEnvInheritance,
    SessionCreateRequest,
    SessionRecord,
    SessionSource,
    SessionStatus,
)
from waypoint.settings import Settings

SECRET = "s3cr3t-value-7f3a"
OTHER_SECRET = "other-value-91bc"


def _codex_profiles() -> dict[str, object]:
    return {
        "codex": {
            "account_profiles": {
                "work": {
                    "label": "Work",
                    "config_dir": "/tmp/codex-work",
                    "transcript_policy": "require_existing",
                }
            }
        }
    }


def _build(tmp_path: Path) -> tuple[Any, str]:
    settings = Settings(data_dir=tmp_path / "data", plugin_configs=_codex_profiles())
    app = create_app(settings)
    token = app.state.context.tokens.issue().token
    return app, token


def _client(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    )


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _source(app: Any, **overrides: Any) -> SessionRecord:
    now = datetime.now(UTC)
    fields: dict[str, Any] = dict(
        id="src-1",
        backend="codex",
        transport="codex_app_server",
        source=SessionSource.MANAGED,
        title="source",
        cwd="/repo/app",
        status=SessionStatus.IDLE,
        created_at=now,
        updated_at=now,
        last_event_at=now,
        raw_log_path="/r",
        structured_log_path="/e",
        launch_env={"TOKEN": SECRET, "OTHER": OTHER_SECRET, "PLAIN": "plain"},
    )
    fields.update(overrides)
    record = SessionRecord(**fields)
    app.state.context.storage.create_session(record)
    return record


def _capture_create(app: Any) -> list[SessionCreateRequest]:
    """Replace the runtime's launch with a stub that records what it was given."""
    seen: list[SessionCreateRequest] = []

    async def fake_create_session(
        request: SessionCreateRequest, **_: object
    ) -> SessionRecord:
        seen.append(request)
        now = datetime.now(UTC)
        return SessionRecord(
            id="new-1",
            backend=request.backend,
            transport="codex_app_server",
            source=SessionSource.MANAGED,
            title="new",
            cwd=request.cwd,
            status=SessionStatus.IDLE,
            created_at=now,
            updated_at=now,
            last_event_at=now,
            raw_log_path="/r",
            structured_log_path="/e",
        )

    app.state.context.runtime.create_session = fake_create_session
    return seen


def _body(**extra: Any) -> dict[str, Any]:
    return {"backend": "codex", "cwd": "/tmp", **extra}


def _no_values(*payloads: str) -> None:
    for payload in payloads:
        assert SECRET not in payload
        assert OTHER_SECRET not in payload


# ── session launch ───────────────────────────────────────────────────────────


async def test_inherited_values_reach_the_launch(tmp_path: Path) -> None:
    app, token = _build(tmp_path)
    _source(app)
    seen = _capture_create(app)
    async with _client(app) as client:
        resp = await client.post(
            "/api/sessions",
            headers=_auth(token),
            json=_body(inherit_launch_env={"session_id": "src-1", "keys": ["TOKEN"]}),
        )
    assert resp.status_code == 200
    assert seen[0].launch_env == {"TOKEN": SECRET}
    assert "launch_env" in seen[0].model_fields_set
    _no_values(resp.text)


async def test_explicit_values_win_and_others_are_kept(tmp_path: Path) -> None:
    app, token = _build(tmp_path)
    _source(app)
    seen = _capture_create(app)
    async with _client(app) as client:
        resp = await client.post(
            "/api/sessions",
            headers=_auth(token),
            json=_body(
                launch_env={"TOKEN": "typed", "NEW": "n"},
                inherit_launch_env={"session_id": "src-1", "keys": ["TOKEN", "PLAIN"]},
            ),
        )
    assert resp.status_code == 200
    assert seen[0].launch_env == {"TOKEN": "typed", "PLAIN": "plain", "NEW": "n"}


async def test_inheriting_makes_the_environment_explicit(tmp_path: Path) -> None:
    app, token = _build(tmp_path)
    _source(app)
    seen = _capture_create(app)
    async with _client(app) as client:
        await client.post(
            "/api/sessions",
            headers=_auth(token),
            json=_body(inherit_launch_env={"session_id": "src-1", "keys": ["PLAIN"]}),
        )
    assert seen[0].launch_env == {"PLAIN": "plain"}
    assert "launch_env" in seen[0].model_fields_set


async def test_inheriting_no_key_leaves_the_default_environment_alone(
    tmp_path: Path,
) -> None:
    app, token = _build(tmp_path)
    _source(app)
    seen = _capture_create(app)
    async with _client(app) as client:
        await client.post(
            "/api/sessions",
            headers=_auth(token),
            json=_body(inherit_launch_env={"session_id": "src-1", "keys": []}),
        )
    assert "launch_env" not in seen[0].model_fields_set


async def test_a_source_whose_agent_is_gone_does_not_break_the_request(
    tmp_path: Path,
) -> None:
    app, token = _build(tmp_path)
    _source(app)
    app.state.context.runtime.registry.has_backend = lambda _backend: False
    seen = _capture_create(app)
    async with _client(app) as client:
        resp = await client.post(
            "/api/sessions",
            headers=_auth(token),
            json=_body(inherit_launch_env={"session_id": "src-1", "keys": ["PLAIN"]}),
        )
    assert resp.status_code == 200
    assert seen[0].launch_env == {"PLAIN": "plain"}


async def test_preset_env_sits_between_inherited_and_explicit(tmp_path: Path) -> None:
    app, token = _build(tmp_path)
    _source(app)
    seen = _capture_create(app)
    async with _client(app) as client:
        preset = await client.post(
            "/api/session-presets",
            headers=_auth(token),
            json={
                "name": "p",
                "spec": {"backend": "codex", "launch_env": {"PLAIN": "from-preset"}},
            },
        )
        preset_id = preset.json()["preset"]["id"]
        await client.post(
            "/api/sessions",
            headers=_auth(token),
            json={
                "cwd": "/tmp",
                "preset_id": preset_id,
                "inherit_launch_env": {
                    "session_id": "src-1",
                    "keys": ["PLAIN", "OTHER"],
                },
            },
        )
    assert seen[0].launch_env == {"PLAIN": "from-preset", "OTHER": OTHER_SECRET}


async def test_the_field_never_reaches_the_runtime(tmp_path: Path) -> None:
    app, token = _build(tmp_path)
    _source(app)
    seen = _capture_create(app)
    async with _client(app) as client:
        await client.post(
            "/api/sessions",
            headers=_auth(token),
            json=_body(inherit_launch_env={"session_id": "src-1", "keys": ["PLAIN"]}),
        )
    assert "inherit_launch_env" not in type(seen[0]).model_fields


# ── schedule ─────────────────────────────────────────────────────────────────


async def test_inherited_values_reach_the_schedule_privately(tmp_path: Path) -> None:
    app, token = _build(tmp_path)
    _source(app)
    async with _client(app) as client:
        resp = await client.post(
            "/api/schedules",
            headers=_auth(token),
            json=_body(
                delay_seconds=60,
                launch_env={"PLAIN": "typed"},
                inherit_launch_env={"session_id": "src-1", "keys": ["TOKEN", "PLAIN"]},
            ),
        )
        listing = await client.get("/api/schedules", headers=_auth(token))
    assert resp.status_code == 200
    schedule_id = resp.json()["schedule"]["id"]
    stored = app.state.context.storage.get_schedule(schedule_id)
    assert stored is not None
    assert stored.launch_env == {"TOKEN": SECRET, "PLAIN": "typed"}
    _no_values(resp.text, listing.text)


async def test_a_schedule_copies_the_values_when_created(tmp_path: Path) -> None:
    app, token = _build(tmp_path)
    _source(app)
    async with _client(app) as client:
        resp = await client.post(
            "/api/schedules",
            headers=_auth(token),
            json=_body(
                delay_seconds=60,
                inherit_launch_env={"session_id": "src-1", "keys": ["TOKEN"]},
            ),
        )
    app.state.context.storage.update_session("src-1", launch_env={"TOKEN": "changed"})
    stored = app.state.context.storage.get_schedule(resp.json()["schedule"]["id"])
    assert stored is not None
    assert stored.launch_env == {"TOKEN": SECRET}


# ── refusals ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("path", ["/api/sessions", "/api/schedules"])
async def test_unknown_source_is_404(tmp_path: Path, path: str) -> None:
    app, token = _build(tmp_path)
    _capture_create(app)
    async with _client(app) as client:
        resp = await client.post(
            path,
            headers=_auth(token),
            json=_body(
                delay_seconds=60,
                inherit_launch_env={"session_id": "nope", "keys": ["TOKEN"]},
            ),
        )
    assert resp.status_code == 404
    assert "nope" in resp.json()["detail"]


@pytest.mark.parametrize("path", ["/api/sessions", "/api/schedules"])
async def test_the_assistant_session_is_refused(tmp_path: Path, path: str) -> None:
    app, token = _build(tmp_path)
    _source(app, id="assistant-1", source=SessionSource.ASSISTANT)
    _capture_create(app)
    async with _client(app) as client:
        resp = await client.post(
            path,
            headers=_auth(token),
            json=_body(
                delay_seconds=60,
                inherit_launch_env={"session_id": "assistant-1", "keys": ["TOKEN"]},
            ),
        )
    assert resp.status_code == 400
    _no_values(resp.text)


async def test_a_key_the_source_lacks_is_refused(tmp_path: Path) -> None:
    app, token = _build(tmp_path)
    _source(app)
    _capture_create(app)
    async with _client(app) as client:
        resp = await client.post(
            "/api/sessions",
            headers=_auth(token),
            json=_body(inherit_launch_env={"session_id": "src-1", "keys": ["MISSING"]}),
        )
    assert resp.status_code == 400
    assert "MISSING" in resp.json()["detail"]
    _no_values(resp.text)


async def test_the_runtime_owned_key_is_refused(tmp_path: Path) -> None:
    app, token = _build(tmp_path)
    _source(app, launch_env={"WAYPOINT_SESSION_ID": SECRET, "PLAIN": "p"})
    _capture_create(app)
    async with _client(app) as client:
        resp = await client.post(
            "/api/sessions",
            headers=_auth(token),
            json=_body(
                inherit_launch_env={
                    "session_id": "src-1",
                    "keys": ["WAYPOINT_SESSION_ID"],
                }
            ),
        )
    assert resp.status_code == 400
    _no_values(resp.text)


async def test_the_old_accounts_config_dir_key_does_not_carry_over(
    tmp_path: Path,
) -> None:
    app, token = _build(tmp_path)
    _source(
        app,
        account_profile_id="work",
        launch_env={"CODEX_HOME": "/tmp/codex-work", "PLAIN": SECRET},
    )
    seen = _capture_create(app)
    async with _client(app) as client:
        refused = await client.post(
            "/api/sessions",
            headers=_auth(token),
            json=_body(
                inherit_launch_env={"session_id": "src-1", "keys": ["CODEX_HOME"]}
            ),
        )
        # The form lists every key but the profile-owned one; a launch on Default
        # (no account) therefore ends without the old account's directory.
        launched = await client.post(
            "/api/sessions",
            headers=_auth(token),
            json=_body(inherit_launch_env={"session_id": "src-1", "keys": ["PLAIN"]}),
        )
    assert refused.status_code == 400
    assert launched.status_code == 200
    assert seen[0].launch_env == {"PLAIN": SECRET}
    assert seen[0].account_profile_id is None


async def test_a_raw_config_dir_key_without_a_profile_can_be_inherited(
    tmp_path: Path,
) -> None:
    app, token = _build(tmp_path)
    _source(app, launch_env={"CODEX_HOME": "/home/me/.codex-alt"})
    seen = _capture_create(app)
    async with _client(app) as client:
        resp = await client.post(
            "/api/sessions",
            headers=_auth(token),
            json=_body(
                inherit_launch_env={"session_id": "src-1", "keys": ["CODEX_HOME"]}
            ),
        )
    assert resp.status_code == 200
    assert seen[0].launch_env == {"CODEX_HOME": "/home/me/.codex-alt"}


async def test_no_response_or_error_holds_a_value(tmp_path: Path) -> None:
    app, token = _build(tmp_path)
    _source(app)
    _capture_create(app)
    bodies = [
        {"session_id": "src-1", "keys": ["TOKEN", "OTHER"]},
        {"session_id": "src-1", "keys": ["TOKEN", "MISSING"]},
        {"session_id": "src-1", "keys": ["WAYPOINT_SESSION_ID"]},
        {"session_id": "gone", "keys": ["TOKEN"]},
    ]
    async with _client(app) as client:
        for inherit in bodies:
            resp = await client.post(
                "/api/sessions",
                headers=_auth(token),
                json=_body(inherit_launch_env=inherit),
            )
            _no_values(resp.text, json.dumps(dict(resp.headers)))
        settings = await client.get(
            "/api/sessions/src-1/launch-settings", headers=_auth(token)
        )
        listing = await client.get("/api/sessions", headers=_auth(token))
    assert settings.status_code == 200
    _no_values(settings.text, listing.text)


# ── units ────────────────────────────────────────────────────────────────────


def test_protected_keys_follow_the_selected_profile() -> None:
    assert protected_launch_env_keys("CODEX_HOME", None) == ["WAYPOINT_SESSION_ID"]
    assert protected_launch_env_keys(None, "work") == ["WAYPOINT_SESSION_ID"]
    assert protected_launch_env_keys("CODEX_HOME", "work") == [
        "WAYPOINT_SESSION_ID",
        "CODEX_HOME",
    ]


def test_overlay_leaves_a_request_without_inheritance_alone() -> None:
    merged: dict[str, object] = {"cwd": "/tmp"}
    assert overlay_inherited_env(merged, None) == merged


def test_duplicate_keys_collapse(tmp_path: Path) -> None:
    app, _ = _build(tmp_path)
    _source(app)
    context = app.state.context
    env = inherited_launch_env(
        context.storage,
        context.runtime.registry,
        LaunchEnvInheritance(session_id="src-1", keys=["PLAIN", "PLAIN"]),
    )
    assert env == {"PLAIN": "plain"}
