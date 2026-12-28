"""Switching a claude_tty session back to its chosen model without restarting
Claude: the pick, what it refuses, and what the transcript then records."""

import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import HTTPException

from claude_tty_model_pane import (
    ENTER,
    ESC,
    FakePane,
    attach,
    notes_of,
    plugin_of,
    read_records,
)
from test_claude_model_fallback import (
    Transcript,
    make_runtime,
    make_session,
    picked,
    reply,
    session_of,
    switched,
)
from waypoint.api import create_app
from waypoint.backends.base import InPlaceSwitchBack, SwitchBackOutcome
from waypoint.backends.claude_tty import model_picker
from waypoint.backends.claude_tty.plugin import ClaudeTtyPlugin
from waypoint.backends.claude_tty.transport import ClaudeTtyTransport
from waypoint.backends.tmux.adapter import TmuxError
from waypoint.runtime import SessionRuntime
from waypoint.schemas import SessionRecord, SessionStatus
from waypoint.settings import Settings
from waypoint.transports import RestartRequiredError
from waypoint.transports.base import RESTART_REQUIRED_DETAIL


@pytest.fixture(autouse=True)
def _no_cli_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "waypoint.backends.claude_tty.plugin.detect_claude_cli_version",
        lambda *_args: None,
    )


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


async def _mark_pick(
    runtime: SessionRuntime, names: tuple[str, ...] = ("opus 5.6",)
) -> None:
    """Leave the marker of a pick of Waypoint's on the session; without
    ``names``, as before the key that picks."""
    await model_picker.store_marker(
        runtime, "s1", model_picker.PickMarker(names=list(names))
    )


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
    await read_records(runtime, picked(reported))

    session = session_of(runtime)
    assert (session.model, session.fallback_model) == (model, None)
    assert model_picker.STATE_KEY not in session.transport_state
    assert any(note.startswith("Switched back to ") for note in notes_of(runtime))


@pytest.mark.parametrize(
    "names", [("opus 5.6",), ()], ids=["another-name", "not-pressed"]
)
async def test_a_pick_by_hand_still_becomes_the_chosen_model(
    names: tuple[str, ...], tmp_path: Path
) -> None:
    runtime = _switched(tmp_path, "opus[1m]")
    await _mark_pick(runtime, names)

    await read_records(runtime, picked("Sonnet 5.6"))

    session = session_of(runtime)
    assert (session.model, session.fallback_model) == ("sonnet", None)
    assert model_picker.STATE_KEY not in session.transport_state


async def test_another_switch_forgets_an_unreported_pick(tmp_path: Path) -> None:
    runtime = _switched(tmp_path)
    await _mark_pick(runtime)

    await read_records(runtime, switched())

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


@pytest.mark.parametrize(
    "blocked", ["running", "turn", "draft", "approval", "dialog", "unreadable"]
)
async def test_nothing_is_typed_into_a_session_that_cannot_take_it(
    blocked: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    restart: AsyncMock,
) -> None:
    status = SessionStatus.RUNNING if blocked == "running" else SessionStatus.IDLE
    runtime = _switched(tmp_path, status=status)
    idle = {
        "draft": "model_command_typed_ansi",
        "dialog": "model_switch_popup",
        # A turn the stored status has not caught up with.
        "turn": "model_turn_running_ansi",
    }
    pane = attach(monkeypatch, runtime, FakePane(idle=idle.get(blocked, "ready")))
    if blocked == "approval":
        monkeypatch.setitem(plugin_of(runtime)._pending_approvals, "s1", MagicMock())
    if blocked == "unreadable":
        monkeypatch.setattr(
            runtime.tmux, "capture_snapshot", AsyncMock(side_effect=TmuxError("gone"))
        )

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
    before = notes_of(runtime)
    await read_records(runtime, *_model_command())
    assert notes_of(runtime) == before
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

    await read_records(runtime, *_model_command())

    assert notes_of(runtime)[-1] == _KEPT


async def test_a_refused_pick_says_why_and_leaves_no_mark(tmp_path: Path) -> None:
    runtime = _switched(tmp_path)
    await _mark_pick(runtime)

    await read_records(runtime, *_model_command("Model switch was blocked by a hook"))

    assert notes_of(runtime) == ["Model switch was blocked by a hook"]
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
    assert sum(note.startswith("Switched back") for note in notes_of(runtime)) == 1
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
    await _mark_pick(runtime, ("opus 5.6",) if pressed else ())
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
        assert notes_of(runtime)[-1] == "Switched back to Opus 5.6"
    else:
        assert pane.sent == [ESC]
        assert session.fallback_model == "claude-opus-5"


@pytest.mark.parametrize(
    "names, fallback",
    # A report on screen is not of a pick whose key was never sent, and a session
    # no longer switched has nothing to note.
    [((), "claude-opus-5"), (("opus 5.6",), None)],
    ids=["not-pressed", "already-back"],
)
async def test_boot_records_nothing_for_a_report_that_is_not_news(
    names: tuple[str, ...],
    fallback: str | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _switched(tmp_path)
    runtime.storage.update_session("s1", fallback_model=fallback)
    await _mark_pick(runtime, names)
    pane = attach(monkeypatch, runtime, FakePane(idle="model_picked_session_ansi"))
    transport = runtime.transport_for(session_of(runtime))
    assert isinstance(transport, ClaudeTtyTransport)

    await transport.close_interrupted_pick("s1")

    assert pane.sent == []
    assert notes_of(runtime) == []
    session = session_of(runtime)
    assert session.fallback_model == fallback
    assert model_picker.STATE_KEY not in session.transport_state


async def test_a_pick_for_a_model_no_longer_chosen_types_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _switched(tmp_path)
    pane = attach(monkeypatch, runtime, FakePane())
    transport = runtime.transport_for(session_of(runtime))
    assert isinstance(transport, ClaudeTtyTransport)
    asked = session_of(runtime)
    runtime.storage.update_session("s1", model="sonnet")

    outcome = await transport.switch_back_in_place(asked)

    assert outcome is SwitchBackOutcome.NOT_READY
    assert pane.sent == []


async def test_a_pane_lost_during_a_pick_needs_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restart: AsyncMock
) -> None:
    runtime = _switched(tmp_path)
    attach(monkeypatch, runtime, FakePane())
    monkeypatch.setattr(
        runtime.tmux, "send_bytes", AsyncMock(side_effect=TmuxError("gone"))
    )

    with pytest.raises(RestartRequiredError) as refused:
        await runtime.set_model("s1", "opus", allow_restart=False)

    assert refused.value.attempted
    assert session_of(runtime).fallback_model == "claude-opus-5"
    restart.assert_not_awaited()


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

    offered = set()
    for plugin in runtime.registry.all():
        transport = runtime._transports[plugin.transport_id]
        assert plugin.capabilities.supports_switch_back_in_place == isinstance(
            transport, InPlaceSwitchBack
        ), plugin.id
        if plugin.capabilities.supports_switch_back_in_place:
            offered.add(plugin.id)

    assert offered == {"claude_tty"}


async def test_a_switch_back_allowed_to_restart_still_picks_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restart: AsyncMock
) -> None:
    runtime = _switched(tmp_path)
    pane = attach(monkeypatch, runtime, FakePane())

    # As `--restart`, an app after a yes, or an older app sends it.
    await runtime.set_model("s1", "opus")

    assert b"s" in pane.sent
    assert session_of(runtime).fallback_model is None
    restart.assert_not_awaited()


async def test_a_send_waits_out_a_pick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restart: AsyncMock
) -> None:
    runtime = _switched(tmp_path)
    pane = attach(monkeypatch, runtime, FakePane())
    transport = runtime.transport_for(session_of(runtime))
    asked: list[asyncio.Task[bool]] = []

    async def send(target: str, data: bytes) -> None:
        await pane.send(target, data)
        if pane.state == "selector" and not asked:
            asked.append(
                asyncio.create_task(transport.input_blocked(session_of(runtime)))
            )

    monkeypatch.setattr(runtime.tmux, "send_bytes", send)

    await runtime.set_model("s1", "opus", allow_restart=False)

    # The selector on screen during the pick is Waypoint's own.
    assert await asked[0] is False


async def test_a_report_that_comes_late_keeps_the_chosen_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restart: AsyncMock
) -> None:
    runtime = _switched(tmp_path, "opus[1m]")
    attach(monkeypatch, runtime, FakePane(reports="nothing yet"))
    with pytest.raises(RestartRequiredError):
        await runtime.set_model("s1", "opus[1m]", allow_restart=False)

    await read_records(runtime, picked("Opus 5.6"))

    session = session_of(runtime)
    assert (session.model, session.fallback_model) == ("opus[1m]", None)


async def test_the_reply_after_a_switch_back_announces_no_model_change(
    tmp_path: Path,
) -> None:
    runtime = _switched(tmp_path, "opus[1m]")
    transcript = Transcript(runtime, plugin_of(runtime))
    await transcript.read(reply("claude-opus-5", "m1"))
    await _mark_pick(runtime)

    await transcript.read(picked("Opus 5.6"), reply("claude-opus-5-6", "m2"))

    assert not any("Model changed" in note for note in notes_of(runtime))


async def test_a_report_that_lands_while_the_pick_fails_refuses_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restart: AsyncMock
) -> None:
    runtime = _switched(tmp_path, "opus[1m]")

    async def fails_late(_session: SessionRecord) -> SwitchBackOutcome:
        runtime.storage.update_session("s1", fallback_model=None)
        return SwitchBackOutcome.FAILED

    transport = runtime.transport_for(session_of(runtime))
    monkeypatch.setattr(transport, "switch_back_in_place", fails_late)

    await runtime.set_model("s1", "opus[1m]", allow_restart=False)

    # The change sees the session as it now is, so nothing is left to switch.
    assert restart.await_args is not None
    assert restart.await_args.args[1].fallback_model is None


async def test_a_session_terminated_while_the_pick_runs_is_not_relaunched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restart: AsyncMock
) -> None:
    runtime = _switched(tmp_path)
    lock = runtime._session_lock("s1")

    def marked_exited() -> None:
        runtime.storage.update_session("s1", status=SessionStatus.EXITED)
        lock.release()

    async def terminated(_session: SessionRecord) -> SwitchBackOutcome:
        # Terminate has ended the pane and still holds the session's lock.
        await lock.acquire()
        asyncio.get_running_loop().call_soon(marked_exited)
        return SwitchBackOutcome.FAILED

    transport = runtime.transport_for(session_of(runtime))
    monkeypatch.setattr(transport, "switch_back_in_place", terminated)

    with pytest.raises(HTTPException) as refused:
        await runtime.set_model("s1", "opus")

    assert refused.value.status_code == 409
    assert refused.value.detail != RESTART_REQUIRED_DETAIL
    restart.assert_not_awaited()


async def test_an_exited_session_is_switched_back_by_relaunching_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restart: AsyncMock
) -> None:
    runtime = _switched(tmp_path, status=SessionStatus.EXITED)
    pane = attach(monkeypatch, runtime, FakePane())

    await runtime.set_model("s1", "opus")

    assert pane.sent == []
    restart.assert_awaited_once()


async def test_restoring_a_live_session_finishes_an_interrupted_pick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _switched(tmp_path)
    await _mark_pick(runtime, ())
    pane = attach(monkeypatch, runtime, FakePane())
    pane.state = "selector"
    plugin = plugin_of(runtime)
    monkeypatch.setattr(plugin, "_start_tailer", MagicMock())
    monkeypatch.setattr(plugin, "_spawn_rate_limit_watcher", MagicMock())
    monkeypatch.setattr(plugin, "_restore_copy", AsyncMock(return_value=None))

    await plugin.restore_session(runtime, session_of(runtime))

    assert pane.sent == [ESC]
    assert model_picker.STATE_KEY not in session_of(runtime).transport_state
