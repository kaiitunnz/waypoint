"""Usage-provider credentials stay out of agent sessions."""

import logging
import os
from pathlib import Path

import pytest

from opencode_stubs import FakeOpenCode, fake_opencode, server_env
from waypoint.backends.claude_code.adapter import ClaudeCliAdapter
from waypoint.backends.opencode.adapter import OpenCodeAdapter
from waypoint.launch_targets import SshLaunchTargetConfig
from waypoint.runtime import SessionRuntime
from waypoint.settings import Settings
from waypoint.storage import Storage
from waypoint.usage_providers.opencode_go import OpenCodeGoUsageProvider

_LUMID = "CANARY_LUMID"
_OCGO = "OPENCODE_API_KEY"
_DISABLED = "CANARY_DISABLED"
_UNRELATED = "CANARY_UNRELATED"
# Waypoint's own names, taken whatever is configured.
_OWN = ("WAYPOINT_PASSWORD", "WAYPOINT_TOKEN", "WAYPOINT_TELEGRAM_BOT_TOKEN")
_OWN_UNSET = [flag for name in _OWN for flag in ("-u", name)]


def _settings(tmp_path: Path) -> Settings:
    settings = Settings(
        data_dir=tmp_path / "data",
        usage_providers=[
            {"id": "lumid", "type": "lumid", "token_env": _LUMID},
            {"id": "ocgo-a", "type": "opencode_go", "token_env": _OCGO},
            {
                "id": "ocgo-b",
                "type": "opencode_go",
                "token_env": _OCGO,
                "label": "OpenCode Go B",
            },
            {
                "id": "off",
                "type": "opencode_go",
                "token_env": _DISABLED,
                "enabled": False,
            },
        ],
    )
    settings.ensure_dirs()
    return settings


def _configured_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> SessionRuntime:
    monkeypatch.setenv(_LUMID, "canary-lumid")
    monkeypatch.setenv(_OCGO, "canary-ocgo")
    monkeypatch.setenv(_DISABLED, "canary-disabled")
    monkeypatch.setenv(_UNRELATED, "kept")
    settings = _settings(tmp_path)
    return SessionRuntime(settings, Storage(settings.database_path))


@pytest.mark.asyncio
async def test_startup_takes_every_configured_key_out_of_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    runtime = _configured_runtime(tmp_path, monkeypatch)
    assert _LUMID not in os.environ
    assert _OCGO not in os.environ
    # A disabled entry's variable is taken too: turning it off must not hand the
    # key back to sessions.
    assert _DISABLED not in os.environ
    # A variable no entry names is left alone.
    assert os.environ[_UNRELATED] == "kept"

    secrets = runtime._credentials
    assert secrets.names == (*_OWN, _LUMID, _OCGO, _DISABLED)
    assert secrets.get(_LUMID) == "canary-lumid"
    assert secrets.get(_OCGO) == "canary-ocgo"
    assert secrets.get(_DISABLED) == "canary-disabled"
    # Two entries may name the same variable; both get its value.
    assert runtime.usage_providers is not None
    providers = runtime.usage_providers._providers
    ocgo = [p for p in providers if isinstance(p, OpenCodeGoUsageProvider)]
    assert [p.id for p in ocgo] == ["ocgo-a", "ocgo-b"]
    assert [p._read_token_env() for p in ocgo] == ["canary-ocgo", "canary-ocgo"]

    # The store has no repr showing values or names, and nothing was logged.
    assert "canary" not in repr(secrets)
    assert _OCGO not in repr(secrets)
    logs = "\n".join(record.getMessage() for record in caplog.records)
    for value in ("canary-lumid", "canary-ocgo", "canary-disabled"):
        assert value not in logs


def test_local_terminal_launch_unsets_keys_even_without_extra_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _configured_runtime(tmp_path, monkeypatch)
    command = runtime._command_for_backend("opencode", ["serve"], launch_env={})
    assert command[:13] == [
        "env",
        *_OWN_UNSET,
        "-u",
        _LUMID,
        "-u",
        _OCGO,
        "-u",
        _DISABLED,
    ]
    assert command[-1] == "serve"


def test_an_explicit_launch_env_value_still_reaches_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _configured_runtime(tmp_path, monkeypatch)
    command = runtime._command_for_backend(
        "opencode",
        ["serve"],
        launch_env={_OCGO: "human-set"},
    )
    assert command[0] == "env"
    assert command[1:11] == [*_OWN_UNSET, "-u", _LUMID, "-u", _DISABLED]
    assert _OCGO not in command
    assert f"{_OCGO}=human-set" in command
    # The explicit assignment comes after the -u flags and wins.
    assert command[-3] == f"{_OCGO}=human-set"


def test_local_terminal_launch_unsets_a_configured_key_the_backend_lacks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CANARY_ABSENT", raising=False)
    settings = Settings(
        data_dir=tmp_path / "data",
        usage_providers=[
            {
                "id": "ocgo-absent",
                "type": "opencode_go",
                "token_env": "CANARY_ABSENT",
            }
        ],
    )
    settings.ensure_dirs()
    runtime = SessionRuntime(settings, Storage(settings.database_path))
    command = runtime._command_for_backend("opencode", ["serve"], launch_env={})
    assert command[:9] == ["env", *_OWN_UNSET, "-u", "CANARY_ABSENT"]
    assert command[-1] == "serve"


def test_remote_launch_sends_only_the_sessions_own_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _configured_runtime(tmp_path, monkeypatch)
    target = SshLaunchTargetConfig(
        id="box", name="Box", ssh_destination="me@example.com", ssh_args=[]
    )
    command = runtime._command_for_backend(
        "opencode", ["serve"], launch_target=target, cwd="/tmp", launch_env={}
    )
    joined = " ".join(command)
    for name in (_LUMID, _OCGO, _DISABLED):
        assert name not in joined
    explicit = runtime._command_for_backend(
        "opencode",
        ["serve"],
        launch_target=target,
        cwd="/tmp",
        launch_env={_OCGO: "human-set"},
    )
    assert f"{_OCGO}=human-set" in " ".join(explicit)


def test_probe_and_discovery_env_do_not_carry_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _configured_runtime(tmp_path, monkeypatch)
    env = runtime.account_lookup_env("claude_code", {})
    for name in (_LUMID, _OCGO, _DISABLED):
        assert name not in env
    assert env[_UNRELATED] == "kept"
    # An explicit launch value is still honoured.
    explicit = runtime.account_lookup_env("claude_code", {_OCGO: "human-set"})
    assert explicit[_OCGO] == "human-set"


@pytest.mark.asyncio
async def test_discovery_env_does_not_carry_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _configured_runtime(tmp_path, monkeypatch)
    env = await runtime.discovery_env("codex", None, None)
    for name in (_LUMID, _OCGO, _DISABLED):
        assert name not in env


@pytest.mark.asyncio
async def test_claude_structured_launch_env_does_not_carry_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configured_runtime(tmp_path, monkeypatch)

    async def emit(*_args: object, **_kwargs: object) -> None:
        return None

    adapter = ClaudeCliAdapter(emit, binary="/usr/bin/claude")
    spec = adapter._build_local_launch_spec(
        "sess", str(tmp_path), "claude-uuid", resume=False, cli_mode="default"
    )
    assert spec.env is not None
    for name in (_LUMID, _OCGO, _DISABLED):
        assert name not in spec.env
    assert spec.env[_UNRELATED] == "kept"
    explicit = adapter._build_local_launch_spec(
        "sess",
        str(tmp_path),
        "claude-uuid",
        resume=False,
        cli_mode="default",
        launch_env={_OCGO: "human-set"},
    )
    assert explicit.env is not None
    assert explicit.env[_OCGO] == "human-set"


@pytest.mark.asyncio
async def test_opencode_server_does_not_receive_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configured_runtime(tmp_path, monkeypatch)

    async def emit(*_args: object, **_kwargs: object) -> None:
        return None

    workdir = tmp_path / "oc"
    workdir.mkdir()
    async with FakeOpenCode().serving() as url:
        port = int(url.rsplit(":", 1)[1])
        binary, seen = fake_opencode(workdir, port)
        adapter = OpenCodeAdapter(
            emit_event=emit,
            binary=binary,
            workdir=str(workdir),
        )
        await adapter.start()
        try:
            assert seen.exists()
            env = server_env(seen)
            assert "OPENCODE_SERVER_PASSWORD" in env
            assert _OCGO not in env
            assert "canary-ocgo" not in seen.read_text()
        finally:
            await adapter.shutdown()
