"""Switching a claude_tty session back to its chosen model without restarting
Claude: the pick, what it refuses, and what the transcript then records."""

import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from claude_tty_model_pane import ENTER, ESC, FakePane, attach, screen
from claude_tty_transcripts import FedSource, jsonl
from test_claude_model_fallback import (
    make_runtime,
    make_session,
    picked,
    session_of,
    switched,
)
from waypoint.api import create_app
from waypoint.backends.base import InPlaceSwitchBack
from waypoint.backends.claude_tty import model_picker, pane_dialog
from waypoint.backends.claude_tty.plugin import ClaudeTtyPlugin
from waypoint.backends.claude_tty.tailer import TranscriptTailer
from waypoint.backends.claude_tty.transport import ClaudeTtyTransport
from waypoint.runtime import SessionRuntime
from waypoint.schemas import SessionStatus
from waypoint.settings import Settings
from waypoint.transports import RestartRequiredError


@pytest.fixture(autouse=True)
def _no_cli_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "waypoint.backends.claude_tty.plugin.detect_claude_cli_version",
        lambda *_args: None,
    )


def _plugin(runtime: SessionRuntime) -> ClaudeTtyPlugin:
    plugin = runtime.registry.get("claude_tty")
    assert isinstance(plugin, ClaudeTtyPlugin)
    return plugin


def _switched(
    tmp_path: Path, model: str = "opus", status: SessionStatus = SessionStatus.IDLE
) -> SessionRuntime:
    runtime = make_runtime(tmp_path, model=model)
    runtime.storage.update_session(
        "s1", status=status, fallback_model="claude-opus-5", resolved_model="opus"
    )
    return runtime


@pytest.fixture
def restart(monkeypatch: pytest.MonkeyPatch) -> Iterator[AsyncMock]:
    """The relaunch a model change takes, as a mock."""
    mock = AsyncMock(return_value=True)
    monkeypatch.setattr(ClaudeTtyPlugin, "_restart_with_args", mock)
    yield mock


_KEPT = "Kept model as `Sonnet 5`"


def _model_command(outcome: str = _KEPT) -> list[dict[str, Any]]:
    """What Claude records when ``/model`` ends without a pick."""
    return [
        {"type": "system", "subtype": "local_command", "content": content}
        for content in (
            "<command-name>/model</command-name>\n            "
            "<command-message>model</command-message>\n            "
            "<command-args></command-args>",
            f"<local-command-stdout>{outcome}</local-command-stdout>",
        )
    ]


def _notes(runtime: SessionRuntime) -> list[str]:
    return [event.text for event in runtime.storage.list_events("s1")]


async def _read(runtime: SessionRuntime, *records: dict[str, Any]) -> None:
    source = FedSource()
    tailer = TranscriptTailer(
        session_id="s1", source=source, runtime=runtime, plugin=MagicMock()
    )
    source.feed(jsonl(*records))
    await tailer._drain()


@pytest.mark.parametrize(
    "model, reported",
    [
        ("opus", "Opus 5.6"),
        ("opus[1m]", "Opus 5.6"),
        ("claude-opus-5-6", "Opus 5.6"),
        ("sonnet[1m]", "Sonnet 5.6"),
    ],
)
async def test_switching_back_keeps_the_chosen_model_id(
    model: str,
    reported: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    restart: AsyncMock,
) -> None:
    runtime = _switched(tmp_path, model)
    attach(monkeypatch, runtime, FakePane(reports=reported))

    session = await runtime.set_model("s1", model, allow_restart=False)
    assert (session.model, session.fallback_model) == (model, None)
    restart.assert_not_awaited()

    # The transcript then records the pick by Claude's name for it.
    await _read(runtime, picked(reported))

    session = session_of(runtime)
    assert (session.model, session.fallback_model) == (model, None)
    assert model_picker.STATE_KEY not in session.transport_state
    assert any(note.startswith("Switched back to ") for note in _notes(runtime))


@pytest.mark.parametrize(
    "marker",
    [
        {"names": ["opus 5.6"], "pressed": True},
        # The key that picks was never sent, so the report is not of this pick.
        {"names": ["sonnet 5.6"], "pressed": False},
    ],
    ids=["another-name", "not-pressed"],
)
async def test_a_pick_by_hand_still_becomes_the_chosen_model(
    marker: dict[str, Any], tmp_path: Path
) -> None:
    runtime = _switched(tmp_path, "opus[1m]")
    await runtime.update_session_fields(
        "s1",
        transport_state={
            **session_of(runtime).transport_state,
            model_picker.STATE_KEY: marker,
        },
    )

    await _read(runtime, picked("Sonnet 5.6"))

    session = session_of(runtime)
    assert (session.model, session.fallback_model) == ("sonnet", None)
    assert model_picker.STATE_KEY not in session.transport_state


async def test_another_switch_forgets_an_unreported_pick(tmp_path: Path) -> None:
    runtime = _switched(tmp_path)
    await runtime.update_session_fields(
        "s1",
        transport_state={
            **session_of(runtime).transport_state,
            model_picker.STATE_KEY: {"names": ["opus 5.6"], "pressed": True},
        },
    )

    await _read(runtime, switched())

    assert model_picker.STATE_KEY not in session_of(runtime).transport_state


async def test_a_stopped_session_switches_back_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restart: AsyncMock
) -> None:
    runtime = _switched(tmp_path, status=SessionStatus.INTERRUPTED)
    pane = attach(monkeypatch, runtime, FakePane())

    await runtime.set_model("s1", "opus", allow_restart=False)

    assert session_of(runtime).fallback_model is None
    assert b"s" in pane.sent
    restart.assert_not_awaited()


@pytest.mark.parametrize("blocked", ["running", "draft", "approval", "dialog"])
async def test_nothing_is_typed_into_a_session_that_cannot_take_it(
    blocked: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    restart: AsyncMock,
) -> None:
    status = SessionStatus.RUNNING if blocked == "running" else SessionStatus.IDLE
    runtime = _switched(tmp_path, status=status)
    idle = {"draft": "model_command_typed_ansi", "dialog": "model_switch_popup"}
    pane = attach(monkeypatch, runtime, FakePane(idle=idle.get(blocked, "ready")))
    if blocked == "approval":
        monkeypatch.setitem(_plugin(runtime)._pending_approvals, "s1", MagicMock())

    with pytest.raises(RestartRequiredError) as refused:
        await runtime.set_model("s1", "opus", allow_restart=False)

    assert not refused.value.attempted
    assert pane.sent == []
    assert session_of(runtime).fallback_model == "claude-opus-5"
    restart.assert_not_awaited()

    # Asked for, the change restarts.
    await runtime.set_model("s1", "opus")
    assert pane.sent == []
    restart.assert_awaited_once()


async def test_a_model_the_selector_lacks_closes_it_and_needs_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restart: AsyncMock
) -> None:
    runtime = _switched(tmp_path, "claude-sonnet-5-5")
    pane = attach(monkeypatch, runtime, FakePane("model_picker_default", cursor=0))

    with pytest.raises(RestartRequiredError) as refused:
        await runtime.set_model("s1", "claude-sonnet-5-5", allow_restart=False)

    assert refused.value.attempted
    assert pane.sent == [b"/model ", ENTER, ESC]
    # Claude's account of the closed selector is left out of the transcript.
    before = _notes(runtime)
    await _read(runtime, *_model_command())
    assert _notes(runtime) == before
    session = session_of(runtime)
    assert model_picker.STATE_KEY not in session.transport_state
    assert (session.model, session.fallback_model) == (
        "claude-sonnet-5-5",
        "claude-opus-5",
    )
    restart.assert_not_awaited()

    await runtime.set_model("s1", "claude-sonnet-5-5")
    restart.assert_awaited_once()


async def test_a_selector_closed_by_hand_is_still_noted(tmp_path: Path) -> None:
    runtime = _switched(tmp_path)

    await _read(runtime, *_model_command())

    assert _notes(runtime)[-1] == _KEPT


async def test_a_refused_pick_says_why_and_leaves_no_mark(tmp_path: Path) -> None:
    runtime = _switched(tmp_path)
    await runtime.update_session_fields(
        "s1",
        transport_state={
            **session_of(runtime).transport_state,
            model_picker.STATE_KEY: {"names": ["opus 5.6"], "pressed": True},
        },
    )

    await _read(runtime, *_model_command("Model switch was blocked by a hook"))

    assert _notes(runtime) == ["Model switch was blocked by a hook"]
    assert model_picker.STATE_KEY not in session_of(runtime).transport_state


async def test_a_selector_that_never_opens_leaves_no_mark(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restart: AsyncMock
) -> None:
    runtime = _switched(tmp_path)
    pane = attach(monkeypatch, runtime, FakePane(opens=False))

    with pytest.raises(RestartRequiredError) as refused:
        await runtime.set_model("s1", "opus", allow_restart=False)

    # Claude records nothing, so no later record would clear the mark.
    assert refused.value.attempted
    assert ESC not in pane.sent
    assert model_picker.STATE_KEY not in session_of(runtime).transport_state


async def test_two_switch_backs_pick_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restart: AsyncMock
) -> None:
    runtime = _switched(tmp_path)
    pane = attach(monkeypatch, runtime, FakePane())

    await asyncio.gather(
        runtime.set_model("s1", "opus", allow_restart=False),
        runtime.set_model("s1", "opus", allow_restart=False),
    )

    assert pane.sent.count(b"/model ") == 1
    assert sum(note.startswith("Switched back") for note in _notes(runtime)) == 1
    restart.assert_not_awaited()


async def test_another_model_needs_a_restart_without_a_pick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restart: AsyncMock
) -> None:
    runtime = _switched(tmp_path)
    pane = attach(monkeypatch, runtime, FakePane())

    with pytest.raises(RestartRequiredError):
        await runtime.set_model("s1", "sonnet", allow_restart=False)

    assert pane.sent == []
    restart.assert_not_awaited()


@pytest.mark.parametrize("pressed", [True, False], ids=["picked", "left-open"])
async def test_boot_finishes_a_pick_the_last_backend_did_not(
    pressed: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _switched(tmp_path, "opus[1m]")
    await runtime.update_session_fields(
        "s1",
        transport_state={
            **session_of(runtime).transport_state,
            model_picker.STATE_KEY: {"names": ["opus 5.6"], "pressed": pressed},
        },
    )
    pane = attach(
        monkeypatch,
        runtime,
        FakePane(idle="model_picked_session_ansi" if pressed else "ready"),
    )
    if not pressed:
        pane.state = "selector"

    transport = runtime.transport_for(session_of(runtime))
    assert isinstance(transport, ClaudeTtyTransport)
    await transport.close_interrupted_pick("s1")

    session = session_of(runtime)
    assert model_picker.STATE_KEY not in session.transport_state
    assert session.model == "opus[1m]"
    if pressed:
        assert pane.sent == []
        assert session.fallback_model is None
        assert _notes(runtime)[-1] == "Switched back to Opus 5.6"
    else:
        assert pane.sent == [ESC]
        assert session.fallback_model == "claude-opus-5"


async def test_the_model_route_refuses_a_restart_when_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restart: AsyncMock
) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    app = create_app(settings)
    context = app.state.context
    context.runtime.storage.create_session(
        make_session(context.settings, "claude_tty").model_copy(
            update={"fallback_model": "claude-opus-5"}
        )
    )
    headers = {"Authorization": f"Bearer {context.tokens.issue().token}"}
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        refused = await client.post(
            "/api/sessions/s1/model",
            headers=headers,
            json={"model": "opus", "allow_restart": False},
        )
        # An app that asked first sends no flag, and is restarted.
        allowed = await client.post(
            "/api/sessions/s1/model", headers=headers, json={"model": "opus"}
        )

    assert (refused.status_code, refused.json()) == (
        409,
        {"detail": "restart-required"},
    )
    assert allowed.status_code == 200
    restart.assert_awaited_once()


def test_only_a_transport_that_can_switch_back_says_so(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)

    flagged = {
        plugin.id
        for plugin in runtime.registry.all()
        if plugin.capabilities.supports_switch_back_in_place
    }
    implementers = {
        plugin.id
        for plugin in runtime.registry.all()
        if isinstance(plugin, InPlaceSwitchBack)
    }

    assert flagged == implementers == {"claude_tty"}


def test_the_recovered_screen_reports_the_pick() -> None:
    shown = screen("model_picked_session_ansi")

    assert pane_dialog.shows_session_pick(shown, ["opus 5.6"])
    assert not pane_dialog.shows_session_pick(shown, ["sonnet 5.6"])
    assert not pane_dialog.shows_session_pick(screen("ready"), ["opus 5.6"])
