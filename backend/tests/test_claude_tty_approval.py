"""Unit tests for claude_tty live approval wiring.

Uses captured pane fixtures and a fake runtime/tmux so no live TUI is needed.
Verifies:
  - stable dialog (>=2 ticks) emits exactly ONE APPROVAL_REQUEST
  - single-tick dialog emits nothing (debounce)
  - respond_to_approval('decline') sends only the No-option digit
  - respond_to_approval('approve') sends only '1'
  - respond_to_approval with no pending returns False
  - wrong approval_id returns False without clearing pending
  - auto-mode session never calls capture_snapshot
  - vanished dialog clears pending
"""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest

from claude_tty_transcripts import APPROVALS_2_1_345, NoTranscriptTree
from waypoint.backends.approvals import approval_request_id
from waypoint.backends.claude_tty import transport as transport_mod
from waypoint.backends.claude_tty.byte_source import (
    LocalTranscriptByteSource,
    TranscriptRead,
)
from waypoint.backends.claude_tty.dialog_watch import PendingTtyApproval
from waypoint.backends.claude_tty.pane_dialog import PaneScreen
from waypoint.backends.claude_tty.pending_calls import CallSource, PendingCall
from waypoint.backends.claude_tty.plugin import ClaudeTtyPlugin, _TailerRun
from waypoint.backends.claude_tty.tailer import TranscriptTailer
from waypoint.backends.claude_tty.transport import ClaudeTtyTransport
from waypoint.backends.tmux.adapter import TmuxError
from waypoint.schemas import (
    EventKind,
    EventRecord,
    SessionRecord,
    SessionSource,
    SessionStatus,
)

FIXTURES = Path(__file__).parent / "fixtures" / "claude_tty_pane"


def _load(name: str) -> str:
    return (FIXTURES / name).read_text()


@pytest.fixture(autouse=True)
def _fast_interrupt_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    # The interrupt verify-and-retry loop sleeps between pane captures; collapse
    # it to zero so the interrupt tests do not wait real seconds.
    monkeypatch.setattr(transport_mod, "_INTERRUPT_ESC_POLL_SECONDS", 0)


def _make_session(
    session_id: str = "sess-1",
    permission_mode: str | None = None,
    pane: str = "%0",
    status: SessionStatus = SessionStatus.RUNNING,
) -> SessionRecord:
    now = datetime.now(UTC)
    return SessionRecord(
        id=session_id,
        backend="claude_tty",
        source=SessionSource.MANAGED,
        transport="claude_tty",
        title="test",
        cwd="/tmp",
        status=status,
        created_at=now,
        updated_at=now,
        last_event_at=now,
        raw_log_path="/tmp/raw.log",
        structured_log_path="/tmp/structured.log",
        transport_state={
            "tmux_session": session_id,
            "tmux_window": "0",
            "tmux_pane": pane,
            "thread_id": "thread-1",
        },
        permission_mode=permission_mode,
    )


class _ScriptedSource(NoTranscriptTree):
    """Hands over queued reads, then reports nothing observed."""

    def __init__(self, chunks: list[bytes]) -> None:
        self._reads = [
            TranscriptRead(observed=True, data=chunk, size=len(chunk), identity=(1, 1))
            for chunk in chunks
        ]

    def read_from(
        self, offset: int, *, metadata_only: bool = False, force: bool = False
    ) -> TranscriptRead:
        if self._reads:
            return self._reads.pop(0)
        return TranscriptRead(observed=False)


class _Calls:
    """A call source holding one thread's pending calls: the main thread's, or a
    subagent's."""

    def __init__(self, *calls: PendingCall, agent: str | None = None) -> None:
        self.calls = list(calls)
        self.agent = agent

    def candidates(self, agent: str | None) -> list[PendingCall]:
        return list(self.calls) if agent == self.agent else []

    def is_resolved(self, call: PendingCall) -> bool:
        return call not in self.calls


def _make_tailer(
    plugin: ClaudeTtyPlugin,
    runtime: MagicMock,
    session_id: str = "sess-1",
    calls: CallSource | None = None,
) -> TranscriptTailer:
    return TranscriptTailer(
        session_id=session_id,
        source=LocalTranscriptByteSource("/nonexistent", "thread-1", None),
        runtime=runtime,
        plugin=plugin,
        calls=calls,
    )


@pytest.fixture
def plan_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The plan file ``plan_approval.txt`` names, under a scratch home."""
    monkeypatch.setenv("HOME", str(tmp_path))
    path = tmp_path / ".claude" / "plans" / "make-a-plan-to-linear-hennessy.md"
    path.parent.mkdir(parents=True)
    path.write_text("# Plan\n\nAdd hello.py")
    return path


def _make_runtime(session: SessionRecord, snapshot: str) -> MagicMock:
    tmux = MagicMock()
    tmux.capture_snapshot = AsyncMock(return_value=snapshot)
    tmux.send_input = AsyncMock()
    tmux.send_bytes = AsyncMock()
    runtime = MagicMock()
    runtime.storage.get_session.return_value = session
    runtime.tmux = tmux
    runtime._emit_adapter_event = AsyncMock()
    runtime._record_system_event = AsyncMock()
    runtime.update_session_fields = AsyncMock()
    runtime.storage.list_approval_events.return_value = []
    return runtime


# ── tailer: dialog detection ──────────────────────────────────────────────────


async def test_single_tick_emits_nothing() -> None:
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    runtime = _make_runtime(session, _load("approval_write.txt"))
    tailer = _make_tailer(plugin, runtime)

    await tailer.dialogs.poll()

    runtime._emit_adapter_event.assert_not_called()
    assert "sess-1" not in plugin._pending_approvals


async def test_stable_write_dialog_emits_approval_request() -> None:
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    runtime = _make_runtime(session, _load("approval_write.txt"))
    tailer = _make_tailer(plugin, runtime)

    await tailer.dialogs.poll()  # tick 1: debounce
    runtime._emit_adapter_event.assert_not_called()

    await tailer.dialogs.poll()  # tick 2: stable → emit
    runtime._emit_adapter_event.assert_called_once()

    call = runtime._emit_adapter_event.call_args
    assert call.args[1] is EventKind.APPROVAL_REQUEST
    meta = call.args[3]
    assert meta["tool_name"] == "Write"
    assert meta["tool_input"] == {"file_path": "probe_out.txt"}
    assert meta["method"] == "tty_permission"
    assert meta["status"] is SessionStatus.WAITING_INPUT
    assert "approval_id" in meta

    assert "sess-1" in plugin._pending_approvals
    pending = plugin._pending_approvals["sess-1"]
    assert pending.tool_name == "Write"
    assert pending.approve_number == 1
    assert pending.decline_number == 3


async def test_live_approval_ids_match_the_emitted_request() -> None:
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    runtime = _make_runtime(session, _load("approval_write.txt"))
    tailer = _make_tailer(plugin, runtime)

    await tailer.dialogs.poll()
    await tailer.dialogs.poll()

    call = runtime._emit_adapter_event.call_args
    request = EventRecord(
        session_id="sess-1",
        ts=datetime.now(UTC),
        kind=call.args[1],
        text=call.args[2],
        metadata=call.args[3],
        sequence=1,
    )
    transport = ClaudeTtyTransport(runtime, plugin)
    assert transport.pending_approval_ids(session) == (approval_request_id(request),)

    plugin._pending_approvals.clear()
    assert transport.pending_approval_ids(session) == ()


async def test_stable_plan_dialog_emits_exit_plan_approval(plan_file: Path) -> None:
    plugin = ClaudeTtyPlugin()
    session = _make_session(permission_mode="plan")
    runtime = _make_runtime(session, _load("plan_approval.txt"))
    call = PendingCall(
        "toolu_plan",
        "ExitPlanMode",
        {"planFilePath": str(plan_file)},
        home=str(plan_file.parents[2]),
    )
    tailer = _make_tailer(plugin, runtime, calls=_Calls(call))

    await tailer.dialogs.poll()  # tick 1: debounce
    runtime._emit_adapter_event.assert_not_called()

    await tailer.dialogs.poll()  # tick 2: stable → emit
    runtime._emit_adapter_event.assert_called_once()

    call = runtime._emit_adapter_event.call_args
    assert call.args[1] is EventKind.APPROVAL_REQUEST
    assert call.args[2] == "Approve plan and exit plan mode"
    meta = call.args[3]
    assert meta["tool_name"] == "ExitPlanMode"
    assert meta["tool_input"]["plan"] == "# Plan\n\nAdd hello.py"
    assert meta["tool_input"]["planFilePath"] == str(plan_file)
    assert meta["call_verified"] is True
    assert meta["tool_use_id"] == "toolu_plan"
    assert meta["interaction"]["body"] == "# Plan\n\nAdd hello.py"
    assert meta["method"] == "tty_permission"
    assert meta["status"] is SessionStatus.WAITING_INPUT

    pending = plugin._pending_approvals["sess-1"]
    assert pending.tool_name == "ExitPlanMode"
    # No recorded pre-plan mode (launched in plan) → manual option → default.
    assert pending.approve_number == 2  # "Yes, manually approve edits"
    assert pending.restore_mode == "default"
    assert pending.decline_number is None  # decline → Esc keeps plan mode
    assert pending.is_plan is True


async def test_cut_off_dialog_is_unverified() -> None:
    # The dialog's top is gone even from the deeper capture, so which call it
    # asks about, and whether a subagent's, can't be told.
    plugin = ClaudeTtyPlugin()
    runtime = _make_runtime(_make_session(), _load("overflow_bash.txt"))
    call = PendingCall("tu-1", "Bash", {"command": 'touch "$BASE/item_70.txt"'})
    tailer = _make_tailer(plugin, runtime, calls=_Calls(call))

    await tailer.dialogs.poll()
    await tailer.dialogs.poll()
    runtime._emit_adapter_event.assert_called_once()

    runtime.tmux.capture_snapshot.assert_any_call("%0", -2000)
    meta = runtime._emit_adapter_event.call_args.args[3]
    assert meta["tool_name"] == "Unknown"
    assert meta["tool_input"] == {"description": ""}
    assert meta["call_verified"] is False
    assert "tool_use_id" not in meta
    assert plugin._pending_approvals["sess-1"].approve_number == 1
    assert plugin._pending_approvals["sess-1"].decline_number == 3


async def test_unmatched_agent_dialog_has_no_summary() -> None:
    plugin = ClaudeTtyPlugin()
    runtime = _make_runtime(_make_session(), _load("approval_agent.txt"))
    tailer = _make_tailer(plugin, runtime)

    await tailer.dialogs.poll()
    await tailer.dialogs.poll()

    meta = runtime._emit_adapter_event.call_args.args[3]
    assert meta["tool_name"] == "Agent"
    assert "description" in meta["tool_input"]
    assert "summary" not in meta


_HINTED_COMMAND = (
    "grep -nE '^ {2,6}\"[a-z_]+\": ' telemetry_payload.json | awk -F: '$1>2000' "
    "| head -80"
)


@pytest.mark.parametrize("recorded", [False, True])
async def test_auto_hint_dialog_surfaces_command_not_tip(recorded: bool) -> None:
    plugin = ClaudeTtyPlugin()
    runtime = _make_runtime(_make_session(), _load("approval_bash_auto_hint.txt"))
    # An earlier tool can still be running when this dialog appears.
    calls = _Calls(
        PendingCall("tu-1", "Bash", {"command": "earlier running command"}),
        *(
            [
                PendingCall(
                    "tu-2",
                    "Bash",
                    {
                        "command": _HINTED_COMMAND,
                        "description": "List section keys in the payload beyond the"
                        " first page",
                        "timeout": 5000,
                    },
                )
            ]
            if recorded
            else []
        ),
    )
    tailer = _make_tailer(plugin, runtime, calls=calls)
    await tailer.dialogs.poll()
    await tailer.dialogs.poll()
    meta = runtime._emit_adapter_event.call_args.args[3]
    assert meta["tool_name"] == "Bash"
    assert meta["tool_input"]["command"] == _HINTED_COMMAND
    assert meta["call_verified"] is recorded
    assert meta.get("tool_use_id") == ("tu-2" if recorded else None)
    assert ("timeout" in meta["tool_input"]) is recorded
    assert meta.get("summary") == (
        "List section keys in the payload beyond the first page" if recorded else None
    )
    assert meta["interaction"]["body"] == f"Approve Bash command:\n{_HINTED_COMMAND}"


async def test_plan_dialog_restores_auto_mode_via_auto_option() -> None:
    plugin = ClaudeTtyPlugin()
    session = _make_session(permission_mode="plan")
    session.transport_state["pre_plan_mode"] = "auto"
    runtime = _make_runtime(session, _load("plan_approval.txt"))
    tailer = _make_tailer(plugin, runtime)

    await tailer.dialogs.poll()
    await tailer.dialogs.poll()

    pending = plugin._pending_approvals["sess-1"]
    assert pending.approve_number == 1  # "Yes, and use auto mode"
    assert pending.restore_mode == "auto"


async def test_plan_dialog_auto_pre_mode_without_auto_option_falls_back() -> None:
    # A subscription whose plan dialog omits the "auto mode" option: a pre-plan
    # auto session must fall back to manual → default, never widen.
    plugin = ClaudeTtyPlugin()
    session = _make_session(permission_mode="plan")
    session.transport_state["pre_plan_mode"] = "auto"
    screen = "\n".join(
        [
            "Claude is ready to execute. Would you like to proceed?",
            "  ❯ 1. Yes, manually approve edits",
            "    2. No, keep planning",
            "       shift+tab to approve with this feedback",
        ]
    )
    runtime = _make_runtime(session, screen)
    tailer = _make_tailer(plugin, runtime)

    await tailer.dialogs.poll()
    await tailer.dialogs.poll()

    pending = plugin._pending_approvals["sess-1"]
    assert pending.approve_number == 1  # the manual option (no auto option present)
    assert pending.restore_mode == "default"


async def test_plan_dialog_non_auto_pre_mode_falls_back_to_default() -> None:
    # acceptEdits has no plan-exit option, so it must not be approximated by the
    # broader "auto" option — fall back to manual → default (never widen).
    plugin = ClaudeTtyPlugin()
    session = _make_session(permission_mode="plan")
    session.transport_state["pre_plan_mode"] = "acceptEdits"
    runtime = _make_runtime(session, _load("plan_approval.txt"))
    tailer = _make_tailer(plugin, runtime)

    await tailer.dialogs.poll()
    await tailer.dialogs.poll()

    pending = plugin._pending_approvals["sess-1"]
    assert pending.approve_number == 2
    assert pending.restore_mode == "default"


async def test_plan_dialog_surfaces_card_even_without_a_readable_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A plan file that can't be read leaves the card unverified with no text.
    monkeypatch.setenv("HOME", str(tmp_path))
    plugin = ClaudeTtyPlugin()
    session = _make_session(permission_mode="plan")
    runtime = _make_runtime(session, _load("plan_approval.txt"))
    tailer = _make_tailer(plugin, runtime)

    await tailer.dialogs.poll()
    await tailer.dialogs.poll()

    runtime._emit_adapter_event.assert_called_once()
    meta = runtime._emit_adapter_event.call_args.args[3]
    assert meta["tool_name"] == "ExitPlanMode"
    assert meta["tool_input"]["plan"] == ""
    assert meta["call_verified"] is False
    assert meta["interaction"]["body"] is None
    # Falls back to the path named in the dialog footer.
    assert meta["tool_input"]["planFilePath"].endswith(
        "make-a-plan-to-linear-hennessy.md"
    )


async def test_stable_bash_dialog_emits_approval_request() -> None:
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    runtime = _make_runtime(session, _load("approval_bash.txt"))
    tailer = _make_tailer(plugin, runtime)

    await tailer.dialogs.poll()
    await tailer.dialogs.poll()

    runtime._emit_adapter_event.assert_called_once()
    meta = runtime._emit_adapter_event.call_args.args[3]
    assert meta["tool_name"] == "Bash"
    assert meta["tool_input"] == {"command": "mkdir /tmp/cc-tty-probe/probe_subdir"}


async def test_stable_dialog_emits_only_once() -> None:
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    runtime = _make_runtime(session, _load("approval_write.txt"))
    tailer = _make_tailer(plugin, runtime)

    for _ in range(5):
        await tailer.dialogs.poll()

    assert runtime._emit_adapter_event.call_count == 1


async def test_vanished_dialog_clears_pending() -> None:
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    write_screen = _load("approval_write.txt")
    ready_screen = _load("ready.txt")

    call_count: list[int] = [0]

    async def _side_effect(pane: str) -> str:
        call_count[0] += 1
        return write_screen if call_count[0] <= 3 else ready_screen

    runtime = _make_runtime(session, write_screen)
    runtime.tmux.capture_snapshot = AsyncMock(side_effect=_side_effect)
    tailer = _make_tailer(plugin, runtime)

    await tailer.dialogs.poll()  # tick 1
    await tailer.dialogs.poll()  # tick 2 → emit + pending
    assert "sess-1" in plugin._pending_approvals

    await tailer.dialogs.poll()  # tick 3: still same screen, already pending
    assert "sess-1" in plugin._pending_approvals

    approval_id = plugin._pending_approvals["sess-1"].approval_id
    await tailer.dialogs.poll()  # tick 4: dialog gone → clear
    assert "sess-1" not in plugin._pending_approvals
    runtime._record_system_event.assert_awaited_once_with(
        "sess-1",
        "Approval dialog closed in the terminal",
        metadata={"method": "approval.invalidated", "approval_id": approval_id},
    )


async def test_no_reemit_after_response_while_dialog_lingers() -> None:
    # After respond_to_approval clears pending, the dialog can still be on the
    # pane for up to one poll before it redraws. The tailer must NOT re-emit a
    # duplicate approval for that same dialog.
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    runtime = _make_runtime(session, _load("approval_write.txt"))
    tailer = _make_tailer(plugin, runtime)

    await tailer.dialogs.poll()  # tick 1: debounce
    await tailer.dialogs.poll()  # tick 2: emit + pending
    assert runtime._emit_adapter_event.call_count == 1

    # Simulate the transport answering the approval.
    del plugin._pending_approvals["sess-1"]

    await tailer.dialogs.poll()  # tick 3: same dialog still rendered
    assert runtime._emit_adapter_event.call_count == 1  # no duplicate
    assert "sess-1" not in plugin._pending_approvals


async def test_reemits_distinct_dialog_after_screen_clears() -> None:
    # Once the pane redraws away (dialog gone) the surfaced-signature guard
    # resets, so a genuinely new dialog later is surfaced again.
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    write_screen = _load("approval_write.txt")
    ready_screen = _load("ready.txt")
    screens = [write_screen, write_screen, ready_screen, write_screen, write_screen]
    idx = [0]

    async def _side_effect(pane: str) -> str:
        screen = screens[min(idx[0], len(screens) - 1)]
        idx[0] += 1
        return screen

    runtime = _make_runtime(session, write_screen)
    runtime.tmux.capture_snapshot = AsyncMock(side_effect=_side_effect)
    tailer = _make_tailer(plugin, runtime)

    await tailer.dialogs.poll()  # emit (debounce tick 1)
    await tailer.dialogs.poll()  # emit (tick 2) → 1
    del plugin._pending_approvals["sess-1"]  # responded
    await tailer.dialogs.poll()  # ready: screen cleared, guard resets
    await tailer.dialogs.poll()  # write again, debounce
    await tailer.dialogs.poll()  # write stable → re-emit → 2

    assert runtime._emit_adapter_event.call_count == 2


async def test_auto_mode_dialog_still_surfaced() -> None:
    # claude_tty's stored permission_mode is launch-fixed, but the TUI posture
    # can drift (shift+tab) into a prompting mode. Detection must not gate on
    # the stored mode: a dialog present on an "auto" session's pane is still
    # surfaced rather than silently missed (which would hang the session).
    for mode in ("auto", "bypassPermissions", "dontAsk"):
        plugin = ClaudeTtyPlugin()
        session = _make_session(permission_mode=mode)
        runtime = _make_runtime(session, _load("approval_write.txt"))
        tailer = _make_tailer(plugin, runtime)

        await tailer.dialogs.poll()  # tick 1: debounce
        await tailer.dialogs.poll()  # tick 2: stable → emit

        runtime.tmux.capture_snapshot.assert_called()
        runtime._emit_adapter_event.assert_called_once()
        assert session.id in plugin._pending_approvals


async def test_trust_prompt_is_accepted() -> None:
    # A fresh-cwd session opens at the workspace-trust prompt; the tailer must
    # accept it (bare Enter, once the selection holds) so the session, including
    # an autonomous one, does not hang, without emitting any approval.
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    runtime = _make_runtime(session, _load("trust_dialog.txt"))
    tailer = _make_tailer(plugin, runtime)

    await tailer.dialogs.poll()
    runtime.tmux.send_input.assert_not_called()
    await tailer.dialogs.poll()

    runtime.tmux.send_input.assert_called_once_with("%0", "", submit=True)
    runtime._emit_adapter_event.assert_not_called()
    assert "sess-1" not in plugin._pending_approvals


async def test_trust_prompt_selects_trust_option_before_accepting() -> None:
    # Claude Code 2.1.331 preselects "No, exit"; Enter there would end the
    # session, so the tailer moves the highlight down and presses nothing else.
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    runtime = _make_runtime(session, _load("trust_dialog_2_1_331.txt"))
    tailer = _make_tailer(plugin, runtime)

    await tailer.dialogs.poll()

    runtime.tmux.send_bytes.assert_called_once_with("%0", b"\x1b[B")
    runtime.tmux.send_input.assert_not_called()


async def test_trust_prompt_arrow_waits_for_redraw() -> None:
    # The options wrap, so a second Down on a pane that hasn't redrawn yet would
    # land back on "No, exit". Re-send only once a dropped burst times out.
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    runtime = _make_runtime(session, _load("trust_dialog_2_1_331.txt"))
    tailer = _make_tailer(plugin, runtime)

    for _ in range(6):
        await tailer.dialogs.poll()
    assert runtime.tmux.send_bytes.await_count == 1

    await tailer.dialogs.poll()
    assert runtime.tmux.send_bytes.await_count == 2
    runtime.tmux.send_input.assert_not_called()


async def test_trust_prompt_accepts_once_trust_option_is_selected() -> None:
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    runtime = _make_runtime(session, _load("trust_dialog_2_1_331_trust_selected.txt"))
    tailer = _make_tailer(plugin, runtime)

    await tailer.dialogs.poll()
    runtime.tmux.send_input.assert_not_called()
    await tailer.dialogs.poll()

    runtime.tmux.send_bytes.assert_not_called()
    runtime.tmux.send_input.assert_called_once_with("%0", "", submit=True)


async def test_trust_selection_debounce_restarts_after_prompt_leaves() -> None:
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    selected = _load("trust_dialog_2_1_331_trust_selected.txt")
    runtime = _make_runtime(session, selected)
    tailer = _make_tailer(plugin, runtime)

    await tailer.dialogs.poll()
    runtime.tmux.capture_snapshot.return_value = _load("ready.txt")
    await tailer.dialogs.poll()
    runtime.tmux.capture_snapshot.return_value = selected
    await tailer.dialogs.poll()

    runtime.tmux.send_input.assert_not_called()


async def test_non_approval_screen_does_not_emit() -> None:
    for fixture in (
        "ready.txt",
        "trust_dialog.txt",
        "model_selector.txt",
        "model_selector_2_1_345.txt",
    ):
        plugin = ClaudeTtyPlugin()
        session = _make_session()
        runtime = _make_runtime(session, _load(fixture))
        tailer = _make_tailer(plugin, runtime)

        await tailer.dialogs.poll()
        await tailer.dialogs.poll()

        runtime._emit_adapter_event.assert_not_called()


# ── tailer: AskUserQuestion dialog ───────────────────────────────────────────


async def test_question_dialog_dismissed_when_stable() -> None:
    # The popup withholds its questions from the transcript until resolved, so
    # the tailer Escs it (which flushes the record) and arms the normalizer to
    # surface it. No approval is emitted for it.
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    runtime = _make_runtime(session, _load("question_dialog.txt"))
    tailer = _make_tailer(plugin, runtime)

    await tailer.dialogs.poll()  # tick 1: debounce
    runtime.tmux.send_bytes.assert_not_called()

    await tailer.dialogs.poll()  # tick 2: stable → Esc
    runtime.tmux.send_bytes.assert_called_once_with("%0", b"\x1b")
    assert tailer.dialogs._dismissed_screen is PaneScreen.QUESTION
    runtime._emit_adapter_event.assert_not_called()


async def test_question_dialog_dismissed_only_once() -> None:
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    runtime = _make_runtime(session, _load("question_dialog.txt"))
    tailer = _make_tailer(plugin, runtime)

    for _ in range(5):
        await tailer.dialogs.poll()

    runtime.tmux.send_bytes.assert_called_once()


@pytest.mark.parametrize(
    "fixture",
    [
        "question_multi.txt",
        "question_form_multi_first.txt",
        "question_form_single_first.txt",
        "question_form_submit.txt",
        "question_yes_no.txt",
        "question_single_2_1_345.txt",
        "question_single_narrow_2_1_345.txt",
        "question_multi_2_1_345.txt",
        "question_form_single_first_2_1_345.txt",
        "question_form_multi_tab_2_1_345.txt",
    ],
)
async def test_question_popup_is_dismissed_once_and_never_an_approval(
    fixture: str,
) -> None:
    # Esc once so Claude writes the questions to the transcript; never an
    # approval, whose Approve would press 1 and answer for the person.
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    runtime = _make_runtime(session, _load(fixture))
    tailer = _make_tailer(plugin, runtime)

    for _ in range(4):
        await tailer.dialogs.poll()

    runtime.tmux.send_bytes.assert_called_once_with("%0", b"\x1b")
    assert tailer.dialogs._dismissed_screen is PaneScreen.QUESTION
    runtime._emit_adapter_event.assert_not_called()
    assert "sess-1" not in plugin._pending_approvals


@pytest.mark.parametrize(
    "fixture",
    [
        "question_multi_confirm_row.txt",
        "question_multi_free_text.txt",
        "question_single_free_text.txt",
        "question_single_free_text_2_1_345.txt",
        "question_multi_confirm_row_2_1_345.txt",
    ],
)
async def test_question_the_person_is_driving_is_left_alone(fixture: str) -> None:
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    runtime = _make_runtime(session, _load(fixture))
    tailer = _make_tailer(plugin, runtime)

    for _ in range(4):
        await tailer.dialogs.poll()

    runtime.tmux.send_bytes.assert_not_called()
    runtime._emit_adapter_event.assert_not_called()


# ── tailer: auto-mode teaching popup ─────────────────────────────────────────


async def test_auto_mode_teaching_dismissed_when_stable() -> None:
    # The first-run consent modal blocks message injection until dismissed. The
    # tailer cancels it with a single Esc after the debounce — no consent to any
    # environment scan, and nothing is surfaced as an approval or question.
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    runtime = _make_runtime(session, _load("auto_mode_teaching.txt"))
    tailer = _make_tailer(plugin, runtime)

    await tailer.dialogs.poll()  # tick 1: debounce
    runtime.tmux.send_bytes.assert_not_called()

    await tailer.dialogs.poll()  # tick 2: stable → Esc
    runtime.tmux.send_bytes.assert_called_once_with("%0", b"\x1b")
    assert tailer.dialogs._dismissed_screen is PaneScreen.AUTO_MODE_TEACHING
    runtime._emit_adapter_event.assert_not_called()
    assert "sess-1" not in plugin._pending_approvals


@pytest.mark.parametrize(
    "fixture", ["auto_mode_teaching.txt", "auto_mode_teaching_toggle_2_1_345.txt"]
)
async def test_auto_mode_teaching_dismissed_only_once_per_appearance(
    fixture: str,
) -> None:
    # An unchanged capture after the Esc must not draw a second key: the
    # per-appearance latch holds until the popup leaves the pane.
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    runtime = _make_runtime(session, _load(fixture))
    tailer = _make_tailer(plugin, runtime)

    for _ in range(5):
        await tailer.dialogs.poll()

    runtime.tmux.send_bytes.assert_called_once_with("%0", b"\x1b")
    runtime._emit_adapter_event.assert_not_called()


async def test_auto_mode_teaching_reesc_after_screen_clears() -> None:
    # Once the pane redraws away, the latch resets, so a genuinely later
    # appearance is cancelled once again.
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    modal = _load("auto_mode_teaching.txt")
    ready = _load("ready.txt")
    screens = [modal, modal, ready, modal, modal]
    idx = [0]

    async def _side_effect(pane: str) -> str:
        screen = screens[min(idx[0], len(screens) - 1)]
        idx[0] += 1
        return screen

    runtime = _make_runtime(session, modal)
    runtime.tmux.capture_snapshot = AsyncMock(side_effect=_side_effect)
    tailer = _make_tailer(plugin, runtime)

    await tailer.dialogs.poll()  # modal debounce
    await tailer.dialogs.poll()  # modal stable → Esc (1)
    await tailer.dialogs.poll()  # ready: latch resets
    assert tailer.dialogs._dismissed_screen is None
    await tailer.dialogs.poll()  # modal debounce again
    await tailer.dialogs.poll()  # modal stable → Esc (2)

    assert runtime.tmux.send_bytes.call_count == 2
    runtime._emit_adapter_event.assert_not_called()


async def test_esc_fires_per_kind_on_direct_popup_swap() -> None:
    # The reason the latch keys on the screen kind (not a single bool): one
    # popup replacing another with no intervening non-dialog screen must still
    # be cancelled once per kind. A question dismissed, then immediately an
    # auto-mode modal, gets its own Esc — a bool latch would suppress it.
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    question = _load("question_dialog.txt")
    modal = _load("auto_mode_teaching.txt")
    screens = [question, question, modal, modal]
    idx = [0]

    async def _side_effect(pane: str) -> str:
        screen = screens[min(idx[0], len(screens) - 1)]
        idx[0] += 1
        return screen

    runtime = _make_runtime(session, question)
    runtime.tmux.capture_snapshot = AsyncMock(side_effect=_side_effect)
    tailer = _make_tailer(plugin, runtime)

    await tailer.dialogs.poll()  # question debounce
    await tailer.dialogs.poll()  # question stable → Esc (1)
    assert tailer.dialogs._dismissed_screen is PaneScreen.QUESTION
    await tailer.dialogs.poll()  # auto-mode debounce (sig changed, count resets)
    await tailer.dialogs.poll()  # auto-mode stable → Esc (2)
    assert tailer.dialogs._dismissed_screen is PaneScreen.AUTO_MODE_TEACHING

    assert runtime.tmux.send_bytes.call_count == 2
    for call in runtime.tmux.send_bytes.call_args_list:
        assert call.args == ("%0", b"\x1b")
    runtime._emit_adapter_event.assert_not_called()


async def test_question_drain_stays_answerable_after_rejection() -> None:
    # A dismissed question drains as an answerable WAITING_INPUT card: its "user
    # rejected" result is swallowed so the transcript keeps it open.
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    runtime = _make_runtime(session, _load("ready.txt"))
    tailer = _make_tailer(plugin, runtime)

    tool_use = {
        "type": "assistant",
        "message": {
            "id": "m1",
            "stop_reason": "tool_use",
            "content": [
                {
                    "type": "tool_use",
                    "id": "auq1",
                    "name": "AskUserQuestion",
                    "input": {"questions": [{"question": "Q", "options": []}]},
                }
            ],
        },
    }
    rejection = {
        "type": "user",
        "toolUseResult": "User rejected tool use",
        "message": {
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "auq1",
                    "content": "The tool use was rejected",
                    "is_error": True,
                }
            ]
        },
    }
    tailer._source = _ScriptedSource(
        [(json.dumps(tool_use) + "\n" + json.dumps(rejection) + "\n").encode()]
    )

    await tailer._drain()

    # The question surfaced as WAITING_INPUT and its rejection was swallowed, so
    # no tool_result event reached the store for it.
    kinds = [call.args[1] for call in runtime._emit_adapter_event.call_args_list]
    statuses = [call.args[4] for call in runtime._emit_adapter_event.call_args_list]
    assert EventKind.TOOL_CALL in kinds
    assert EventKind.TOOL_RESULT not in kinds
    assert SessionStatus.WAITING_INPUT in statuses
    # The dismissal reports the turn's end; the runtime settles it.
    runtime.update_session_fields.assert_awaited_once_with(
        session.id, status=SessionStatus.IDLE
    )


async def test_interrupt_retries_esc_until_dialog_clears() -> None:
    # A lone Esc can fail to dismiss the permission dialog. The transport must
    # confirm the pane left the dialog and re-send Esc until it does.
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    approval = _load("approval_write.txt")
    ready = _load("ready.txt")

    transport, tmux = _make_transport(plugin)
    tmux.capture_snapshot = AsyncMock(side_effect=[approval, approval, ready])

    await transport.interrupt(session)

    # Initial Esc + one per lingering-dialog capture (two) = three.
    assert tmux.send_bytes.call_count == 3
    for call in tmux.send_bytes.call_args_list:
        assert call.args == ("%0", b"\x1b")


async def test_interrupt_esc_retries_are_bounded() -> None:
    # A dialog that never clears must not loop forever: Esc is re-sent at most
    # once per bounded retry.
    plugin = ClaudeTtyPlugin()
    session = _make_session()

    transport, tmux = _make_transport(plugin)
    tmux.capture_snapshot = AsyncMock(return_value=_load("approval_write.txt"))

    await transport.interrupt(session)

    assert tmux.send_bytes.call_count == 1 + transport_mod._INTERRUPT_ESC_RETRIES


async def test_interrupt_without_dialog_sends_single_esc() -> None:
    plugin = ClaudeTtyPlugin()
    session = _make_session()

    transport, tmux = _make_transport(plugin)  # capture → ready

    await transport.interrupt(session)

    tmux.send_bytes.assert_called_once_with("%0", b"\x1b")


async def test_interrupt_invalidates_surfaced_approval_card() -> None:
    # The chat approval card is dequeued only by a resolution note, so interrupt
    # must emit an approval.invalidated note carrying the surfaced approval_id.
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    plugin._pending_approvals["sess-1"] = _pending(approval_id="aid-42")

    transport, _ = _make_transport(plugin)
    await transport.interrupt(session)

    assert "sess-1" not in plugin._pending_approvals
    record = cast(AsyncMock, transport._runtime._record_system_event)
    record.assert_awaited_once()
    _, kwargs = record.call_args
    assert kwargs["metadata"]["method"] == "approval.invalidated"
    assert kwargs["metadata"]["approval_id"] == "aid-42"


async def test_interrupt_without_pending_approval_emits_no_note() -> None:
    plugin = ClaudeTtyPlugin()
    session = _make_session()

    transport, _ = _make_transport(plugin)
    await transport.interrupt(session)

    cast(AsyncMock, transport._runtime._record_system_event).assert_not_called()


async def test_interrupt_verify_swallows_capture_error() -> None:
    # A pane that vanishes mid-interrupt (capture raises) must not propagate.
    plugin = ClaudeTtyPlugin()
    session = _make_session()

    transport, tmux = _make_transport(plugin)
    tmux.capture_snapshot = AsyncMock(side_effect=TmuxError("pane dead"))

    await transport.interrupt(session)

    tmux.send_bytes.assert_called_once_with("%0", b"\x1b")


# ── plugin: reconnect resume must not replay the transcript ──────────────────


async def _run_exited_reconnect(
    resumes: bool, plugin: ClaudeTtyPlugin | None = None
) -> bool:
    """Run restore_session on an EXITED session and report the tailer's
    start_at_end. resumes=True → an existing thread is reattached."""
    plugin = plugin or ClaudeTtyPlugin()
    session = _make_session(status=SessionStatus.EXITED)

    target = MagicMock(session="s", window="0", pane="%9", pane_pid=123)
    runtime = MagicMock()
    runtime.tmux.kill_session = AsyncMock()
    runtime.tmux.start_managed_session = AsyncMock(return_value=target)
    runtime.tmux.pipe_output = AsyncMock()
    runtime.tmux.resize_window = AsyncMock()
    runtime._find_launch_target.return_value = None
    runtime._command_for_backend.return_value = ["claude", "--resume", "thread-1"]
    runtime._record_system_event = AsyncMock()
    runtime.storage.update_session = MagicMock()
    runtime.get_session.return_value = session

    plugin._conversation_exists = AsyncMock(return_value=resumes)  # type: ignore[method-assign]
    plugin._spawn_rate_limit_watcher = MagicMock()  # type: ignore[method-assign]

    captured: dict[str, bool] = {}

    def _fake_start_tailer(
        runtime: object,
        session_id: str,
        thread_id: str,
        cwd: str,
        *,
        start_at_end: bool = False,
        config_dir: str | None = None,
        launch_target: object = None,
        after: object = None,
        copy: Any = None,
    ) -> None:
        captured["start_at_end"] = start_at_end

    plugin._start_tailer = _fake_start_tailer  # type: ignore[method-assign]

    await plugin.restore_session(runtime, session)
    return captured["start_at_end"]


async def test_reconnect_forgets_what_the_old_panes_input_held() -> None:
    plugin = ClaudeTtyPlugin()
    plugin.unsubmitted[_make_session().id] = "a message"

    await _run_exited_reconnect(resumes=True, plugin=plugin)

    assert plugin.unsubmitted == {}


async def test_reconnect_resume_tails_from_end_not_replay() -> None:
    # Resuming an existing thread reopens its populated transcript (already in
    # the event DB); the tailer must start at the end so it is not replayed.
    assert await _run_exited_reconnect(resumes=True) is True


async def test_reconnect_new_thread_tails_from_start() -> None:
    # A fresh thread starts an empty transcript, so reading from 0 is correct.
    assert await _run_exited_reconnect(resumes=False) is False


async def test_exited_reconnect_clears_resolved_model() -> None:
    # Respawn clears resolved_model; badge dims until the next reply.
    plugin = ClaudeTtyPlugin()
    session = _make_session(status=SessionStatus.EXITED)

    target = MagicMock(session="s", window="0", pane="%9", pane_pid=123)
    runtime = MagicMock()
    runtime.tmux.kill_session = AsyncMock()
    runtime.tmux.start_managed_session = AsyncMock(return_value=target)
    runtime.tmux.pipe_output = AsyncMock()
    runtime.tmux.resize_window = AsyncMock()
    runtime._find_launch_target.return_value = None
    runtime._command_for_backend.return_value = ["claude", "--resume", "thread-1"]
    runtime._record_system_event = AsyncMock()
    runtime.storage.update_session = MagicMock()
    runtime.get_session.return_value = session

    plugin._conversation_exists = AsyncMock(return_value=True)  # type: ignore[method-assign]
    plugin._spawn_rate_limit_watcher = MagicMock()  # type: ignore[method-assign]
    plugin._start_tailer = MagicMock()  # type: ignore[method-assign]

    await plugin.restore_session(runtime, session)

    assert runtime.storage.update_session.call_args.kwargs["resolved_model"] is None


# ── transport: respond_to_approval ───────────────────────────────────────────


def _pending(
    approval_id: str = "aid-1",
    tool_name: str = "Write",
    approve_number: int = 1,
    decline_number: int | None = 3,
) -> PendingTtyApproval:
    return PendingTtyApproval(
        approval_id=approval_id,
        tool_name=tool_name,
        approve_number=approve_number,
        decline_number=decline_number,
        signature="pane:dialog",
        identity="dialog",
    )


def _register_tailer(plugin: ClaudeTtyPlugin, session_id: str = "sess-1") -> MagicMock:
    """A tailer that finds the pane still showing the dialog."""
    tailer = MagicMock()
    tailer.dialogs.reply_refusal = AsyncMock(return_value=None)
    plugin._tailers[session_id] = _TailerRun(tailer, MagicMock())
    return tailer


def _make_transport(plugin: ClaudeTtyPlugin) -> tuple[ClaudeTtyTransport, MagicMock]:
    tmux = MagicMock()
    tmux.send_input = AsyncMock()
    tmux.send_bytes = AsyncMock()
    # After the interrupt Esc, the transport confirms the pane left the dialog;
    # default to a non-dialog snapshot so the verify loop returns without retry.
    tmux.capture_snapshot = AsyncMock(return_value=_load("ready.txt"))
    runtime = MagicMock()
    runtime.tmux = tmux
    runtime._record_system_event = AsyncMock()
    transport = ClaudeTtyTransport(runtime, plugin)
    _register_tailer(plugin)
    return transport, tmux


async def test_ready_for_input_reads_the_composer(
    caplog: pytest.LogCaptureFixture,
) -> None:
    transport, tmux = _make_transport(ClaudeTtyPlugin())
    session = _make_session()
    composer = "\n".join(["─" * 40, "❯ ", "─" * 40])
    tmux.capture_snapshot = AsyncMock(
        side_effect=["booting", composer, TmuxError("no pane"), TmuxError("no pane")]
    )

    results = [await transport.ready_for_input(session) for _ in range(4)]

    assert results == [False, True, False, False]
    assert caplog.text.count("no pane") == 1


async def test_respond_approve_sends_only_digit_1() -> None:
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    plugin._pending_approvals["sess-1"] = _pending(approve_number=1)

    transport, tmux = _make_transport(plugin)
    result = await transport.respond_to_approval(session, "approve", None)

    assert result is True
    tmux.send_input.assert_called_once_with("%0", "1", submit=False)
    assert "sess-1" not in plugin._pending_approvals


async def test_respond_accept_sends_approve_digit_not_decline() -> None:
    # The frontend ApprovalCard sends decision="accept" for the primary approve;
    # it must drive the Yes digit, not fall through to the decline branch.
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    plugin._pending_approvals["sess-1"] = _pending(approve_number=1, decline_number=3)

    transport, tmux = _make_transport(plugin)
    result = await transport.respond_to_approval(session, "accept", None)

    assert result is True
    tmux.send_input.assert_called_once_with("%0", "1", submit=False)
    assert "sess-1" not in plugin._pending_approvals


async def test_respond_decline_sends_only_the_no_digit() -> None:
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    plugin._pending_approvals["sess-1"] = _pending(decline_number=3)

    transport, tmux = _make_transport(plugin)
    result = await transport.respond_to_approval(session, "decline", None)

    assert result is True
    tmux.send_input.assert_called_once_with("%0", "3", submit=False)
    assert "sess-1" not in plugin._pending_approvals


async def test_respond_decline_no_option_sends_esc() -> None:
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    plugin._pending_approvals["sess-1"] = _pending(decline_number=None)

    transport, tmux = _make_transport(plugin)
    result = await transport.respond_to_approval(session, "decline", None)

    assert result is True
    tmux.send_input.assert_not_called()
    tmux.send_bytes.assert_called_once_with("%0", b"\x1b")
    assert "sess-1" not in plugin._pending_approvals


def _make_plan_transport(
    plugin: ClaudeTtyPlugin,
) -> tuple[ClaudeTtyTransport, MagicMock]:
    runtime = MagicMock()
    runtime.tmux = MagicMock()
    runtime.tmux.send_input = AsyncMock()
    runtime.tmux.send_bytes = AsyncMock()
    runtime.update_session_fields = AsyncMock()
    _register_tailer(plugin)
    return ClaudeTtyTransport(runtime, plugin), runtime


async def test_respond_approve_plan_presses_manual_digit_and_exits_plan_mode() -> None:
    plugin = ClaudeTtyPlugin()
    session = _make_session(permission_mode="plan")
    pending = _pending(tool_name="ExitPlanMode", approve_number=2, decline_number=None)
    pending.is_plan = True
    pending.restore_mode = "default"
    plugin._pending_approvals["sess-1"] = pending

    transport, runtime = _make_plan_transport(plugin)
    result = await transport.respond_to_approval(session, "approve", None)

    assert result is True
    runtime.tmux.send_input.assert_called_once_with("%0", "2", submit=False)
    runtime.update_session_fields.assert_awaited_once_with(
        "sess-1", permission_mode="default"
    )


async def test_respond_approve_plan_restores_auto_mode() -> None:
    plugin = ClaudeTtyPlugin()
    session = _make_session(permission_mode="plan")
    pending = _pending(tool_name="ExitPlanMode", approve_number=1, decline_number=None)
    pending.is_plan = True
    pending.restore_mode = "auto"
    plugin._pending_approvals["sess-1"] = pending

    transport, runtime = _make_plan_transport(plugin)
    result = await transport.respond_to_approval(session, "approve", None)

    assert result is True
    runtime.tmux.send_input.assert_called_once_with("%0", "1", submit=False)
    runtime.update_session_fields.assert_awaited_once_with(
        "sess-1", permission_mode="auto"
    )


async def test_respond_decline_plan_sends_esc_and_keeps_plan_mode() -> None:
    plugin = ClaudeTtyPlugin()
    session = _make_session(permission_mode="plan")
    pending = _pending(tool_name="ExitPlanMode", approve_number=2, decline_number=None)
    pending.is_plan = True
    plugin._pending_approvals["sess-1"] = pending

    transport, runtime = _make_plan_transport(plugin)
    result = await transport.respond_to_approval(session, "decline", None)

    assert result is True
    runtime.tmux.send_bytes.assert_called_once_with("%0", b"\x1b")
    runtime.tmux.send_input.assert_not_called()
    runtime.update_session_fields.assert_not_awaited()


async def test_respond_no_pending_returns_false() -> None:
    plugin = ClaudeTtyPlugin()
    session = _make_session()

    transport, tmux = _make_transport(plugin)
    result = await transport.respond_to_approval(session, "approve", None)

    assert result is False
    tmux.send_input.assert_not_called()


async def test_respond_wrong_approval_id_returns_false() -> None:
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    plugin._pending_approvals["sess-1"] = _pending(approval_id="correct-id")

    transport, _ = _make_transport(plugin)
    result = await transport.respond_to_approval(
        session, "approve", None, approval_id="wrong-id"
    )

    assert result is False
    assert "sess-1" in plugin._pending_approvals  # not cleared


async def test_interrupt_clears_pending_approval_and_sends_esc() -> None:
    # Esc declines an open dialog; dropping the pending entry up front closes
    # the window where a racing approve would fire a digit at the ready prompt.
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    plugin._pending_approvals["sess-1"] = _pending()

    transport, tmux = _make_transport(plugin)
    await transport.interrupt(session)

    assert "sess-1" not in plugin._pending_approvals
    tmux.send_bytes.assert_called_once_with("%0", b"\x1b")
    assert not transport.has_pending_approval(session)


async def test_respond_correct_approval_id_resolves() -> None:
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    plugin._pending_approvals["sess-1"] = _pending(approval_id="correct-id")

    transport, tmux = _make_transport(plugin)
    result = await transport.respond_to_approval(
        session, "approve", None, approval_id="correct-id"
    )

    assert result is True
    tmux.send_input.assert_called_once()
    assert "sess-1" not in plugin._pending_approvals


def test_has_pending_approval_reflects_plugin_state() -> None:
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    transport, _ = _make_transport(plugin)

    assert not transport.has_pending_approval(session)

    plugin._pending_approvals["sess-1"] = _pending()
    assert transport.has_pending_approval(session)

    del plugin._pending_approvals["sess-1"]
    assert not transport.has_pending_approval(session)


# ── approval card lifecycle across tailers ────────────────────────────────────


def _open_card(approval_id: str, signature: str | None) -> MagicMock:
    event = MagicMock()
    event.kind = EventKind.APPROVAL_REQUEST
    event.metadata = {"approval_id": approval_id, "dialog_signature": signature}
    return event


async def _surface(tailer: TranscriptTailer) -> None:
    await tailer.dialogs.poll()
    await tailer.dialogs.poll()


async def test_restarted_tailer_adopts_the_open_plan_card(plan_file: Path) -> None:
    plugin = ClaudeTtyPlugin()
    session = _make_session(permission_mode="plan")
    runtime = _make_runtime(session, _load("plan_approval.txt"))
    first = _make_tailer(plugin, runtime)
    await _surface(first)
    card = runtime._emit_adapter_event.call_args.args[3]

    runtime._emit_adapter_event.reset_mock()
    runtime.storage.list_approval_events.return_value = [
        _open_card(card["approval_id"], card["dialog_signature"]),
        _open_card("older", None),
    ]
    restarted = _make_tailer(ClaudeTtyPlugin(), runtime)
    restarted._plugin._pending_approvals.clear()
    restarted.dialogs.adopt_open_cards()
    await _surface(restarted)

    runtime._emit_adapter_event.assert_not_called()
    pending = restarted._plugin._pending_approvals["sess-1"]
    assert pending.approval_id == card["approval_id"]
    assert pending.is_plan
    # Nothing recorded the adoption, so the pending-asks feed is told directly.
    runtime.asks.mark_dirty.assert_called_once_with("sess-1")
    runtime._record_system_event.assert_awaited_once_with(
        "sess-1",
        "Pending approval expired",
        metadata={"method": "approval.invalidated", "approval_id": "older"},
    )


async def test_restarted_tailer_expires_cards_without_a_dialog() -> None:
    plugin = ClaudeTtyPlugin()
    runtime = _make_runtime(_make_session(), _load("ready.txt"))
    runtime.storage.list_approval_events.return_value = [_open_card("a1", "sig")]
    tailer = _make_tailer(plugin, runtime)

    tailer.dialogs.adopt_open_cards()
    await tailer.dialogs.poll()

    runtime._record_system_event.assert_awaited_once_with(
        "sess-1",
        "Pending approval expired",
        metadata={"method": "approval.invalidated", "approval_id": "a1"},
    )


async def test_replacement_dialog_closes_the_previous_card() -> None:
    plugin = ClaudeTtyPlugin()
    runtime = _make_runtime(_make_session(), _load("approval_write.txt"))
    tailer = _make_tailer(plugin, runtime)
    await _surface(tailer)
    first_id = plugin._pending_approvals["sess-1"].approval_id

    runtime.tmux.capture_snapshot = AsyncMock(return_value=_load("approval_bash.txt"))
    await _surface(tailer)

    runtime._record_system_event.assert_awaited_once_with(
        "sess-1",
        "Approval dialog closed in the terminal",
        metadata={"method": "approval.invalidated", "approval_id": first_id},
    )
    assert plugin._pending_approvals["sess-1"].approval_id != first_id


async def test_tailer_exit_closes_the_pending_card() -> None:
    plugin = ClaudeTtyPlugin()
    session = _make_session(status=SessionStatus.EXITED)
    runtime = _make_runtime(session, _load("ready.txt"))
    tailer = _make_tailer(plugin, runtime)
    tailer._source = _ScriptedSource([])
    runtime.storage.list_approval_events.return_value = [_open_card("a1", "sig")]

    await tailer.run()

    runtime._record_system_event.assert_awaited_once_with(
        "sess-1",
        "Pending approval expired",
        metadata={"method": "approval.invalidated", "approval_id": "a1"},
    )


async def test_failed_keystroke_keeps_the_approval_pending() -> None:
    plugin = ClaudeTtyPlugin()
    plugin._pending_approvals["sess-1"] = _pending()
    transport, tmux = _make_transport(plugin)
    tmux.send_input.side_effect = TmuxError("pane gone")

    with pytest.raises(TmuxError):
        await transport.respond_to_approval(_make_session(), "approve", None)

    assert "sess-1" in plugin._pending_approvals
    assert not plugin._pending_approvals["sess-1"].replying


async def test_terminate_closes_the_pending_card() -> None:
    plugin = ClaudeTtyPlugin()
    plugin._pending_approvals["sess-1"] = _pending()
    runtime = MagicMock()
    runtime._record_system_event = AsyncMock()
    plugin._tmux = MagicMock()
    plugin._tmux.terminate_session = AsyncMock()

    await plugin.terminate_session(runtime, _make_session())

    runtime._record_system_event.assert_awaited_once()
    assert runtime._record_system_event.call_args.args[1] == (
        "Pending approval cleared by terminate"
    )
    assert "sess-1" not in plugin._pending_approvals


@pytest.mark.parametrize(
    ("screen", "pending", "expected"),
    [
        ("ready.txt", False, False),
        ("ready.txt", True, True),
        ("plan_approval.txt", False, True),
        ("question_dialog.txt", False, True),
        ("question_multi.txt", False, True),
        ("question_multi_free_text.txt", False, True),
    ],
)
async def test_input_blocked_by_pending_approval_or_dialog(
    screen: str, pending: bool, expected: bool
) -> None:
    plugin = ClaudeTtyPlugin()
    if pending:
        plugin._pending_approvals["sess-1"] = _pending()
    transport, tmux = _make_transport(plugin)
    tmux.capture_snapshot = AsyncMock(return_value=_load(screen))
    cast(MagicMock, transport._runtime).registry.get.return_value = plugin

    assert await transport.input_blocked(_make_session()) is expected


# ── Claude Code 2.1.345 ──────────────────────────────────────────────────────


async def _surface_2_1_345(
    fixture: str, calls: CallSource | None = None
) -> tuple[ClaudeTtyPlugin, MagicMock, TranscriptTailer]:
    plugin = ClaudeTtyPlugin()
    runtime = _make_runtime(_make_session(), _load(fixture))
    tailer = _make_tailer(plugin, runtime, calls=calls)
    await tailer.dialogs.poll()  # tick 1: debounce
    await tailer.dialogs.poll()  # tick 2: stable
    return plugin, runtime, tailer


@pytest.mark.parametrize("fixture, tool, _target, decline", APPROVALS_2_1_345)
async def test_approval_2_1_345_raises_a_card(
    fixture: str, tool: str, _target: str | None, decline: int
) -> None:
    plugin, runtime, _ = await _surface_2_1_345(fixture)

    runtime._emit_adapter_event.assert_called_once()
    call = runtime._emit_adapter_event.call_args
    assert call.args[1] is EventKind.APPROVAL_REQUEST
    assert call.args[3]["tool_name"] == tool
    pending = plugin._pending_approvals["sess-1"]
    assert (pending.approve_number, pending.decline_number) == (1, decline)
    runtime.tmux.send_bytes.assert_not_called()
    runtime.tmux.send_input.assert_not_called()


@pytest.mark.parametrize("fixture, _tool, _target, decline", APPROVALS_2_1_345)
@pytest.mark.parametrize("decision", ["approve", "decline"])
async def test_approval_2_1_345_replies_press_only_yes_or_no(
    fixture: str, _tool: str, _target: str | None, decline: int, decision: str
) -> None:
    # Neither reply lands on "Yes, and always allow", "Yes, and don't ask again"
    # or "Yes, and switch to auto mode".
    plugin, _, _ = await _surface_2_1_345(fixture)
    pending = plugin._pending_approvals["sess-1"]
    assert pending.dialog is not None
    rows = {option.number: option.label for option in pending.dialog.options}
    transport, tmux = _make_transport(plugin)

    assert await transport.respond_to_approval(_make_session(), decision, None)

    pressed = 1 if decision == "approve" else decline
    tmux.send_input.assert_called_once_with("%0", str(pressed), submit=False)
    tmux.send_bytes.assert_not_called()
    assert (
        (rows[pressed] == "Yes")
        if decision == "approve"
        else (rows[pressed].startswith("No"))
    )


async def test_approve_always_decision_presses_only_yes() -> None:
    plugin, _, _ = await _surface_2_1_345("approval_bash_2_1_345.txt")
    transport, tmux = _make_transport(plugin)

    assert await transport.respond_to_approval(_make_session(), "acceptAlways", None)

    tmux.send_input.assert_called_once_with("%0", "1", submit=False)


async def test_bash_approval_2_1_345_names_its_call() -> None:
    call = PendingCall(
        "tu-bash",
        "Bash",
        {
            "command": "mkdir /tmp/probe/repo/probe_subdir",
            "description": "Create probe_subdir directory in work folder",
        },
        cwd="/tmp/probe/repo",
    )
    plugin, runtime, _ = await _surface_2_1_345(
        "approval_bash_2_1_345.txt", calls=_Calls(call)
    )

    meta = runtime._emit_adapter_event.call_args.args[3]
    assert meta["call_verified"] is True
    assert meta["tool_use_id"] == "tu-bash"
    assert meta["summary"] == "Create probe_subdir directory in work folder"
    assert plugin._pending_approvals["sess-1"].signature == "call:tu-bash"


async def test_fetch_approval_2_1_345_names_its_subagent_call() -> None:
    call = PendingCall(
        "tu-fetch",
        "WebFetch",
        {
            "url": "https://example.org/",
            "prompt": "What is the exact text of the HTML <title> element of this "
            "page? Reply with only the title string.",
        },
    )
    _, runtime, _ = await _surface_2_1_345(
        "approval_fetch_subagent_2_1_345.txt", calls=_Calls(call, agent="web-fetch")
    )

    meta = runtime._emit_adapter_event.call_args.args[3]
    assert meta["call_verified"] is True
    assert meta["tool_use_id"] == "tu-fetch"
    assert meta["subagent"] == "web-fetch"


async def test_trust_prompt_2_1_345_selects_the_trust_option() -> None:
    # "No, exit" is first and highlighted; Enter there would end the session.
    plugin = ClaudeTtyPlugin()
    runtime = _make_runtime(_make_session(), _load("trust_dialog_2_1_345.txt"))
    tailer = _make_tailer(plugin, runtime)

    await tailer.dialogs.poll()

    runtime.tmux.send_bytes.assert_called_once_with("%0", b"\x1b[B")
    runtime.tmux.send_input.assert_not_called()
    runtime._emit_adapter_event.assert_not_called()


def _plan_call(tmp_path: Path, slug: str) -> PendingCall:
    plan = tmp_path / ".claude" / "plans" / f"{slug}.md"
    plan.parent.mkdir(parents=True)
    plan.write_text("# Plan\n\nAdd hello.txt")
    return PendingCall(
        "toolu_plan", "ExitPlanMode", {"planFilePath": str(plan)}, home=str(tmp_path)
    )


@pytest.mark.parametrize(
    "fixture, slug",
    [
        (
            "plan_approval_2_1_345.txt",
            "write-a-tiny-plan-jolly-lampson-of-00000000-0000-4000-8000-000000000000",
        ),
        (
            "plan_approval_middle_elided_2_1_345.txt",
            "make-a-very-short-humble-fern-of-00000000-0000-4000-8000-000000000000",
        ),
        (
            "plan_approval_tilde_elided_2_1_345.txt",
            "make-a-very-short-misty-pike-of-00000000-0000-4000-8000-000000000000",
        ),
    ],
)
async def test_plan_approval_2_1_345_reads_a_path_the_footer_cut_short(
    tmp_path: Path, fixture: str, slug: str
) -> None:
    call = _plan_call(tmp_path, slug)
    plugin, runtime, tailer = await _surface_2_1_345(fixture, calls=_Calls(call))

    meta = runtime._emit_adapter_event.call_args.args[3]
    assert meta["tool_input"] == {
        "plan": "# Plan\n\nAdd hello.txt",
        "planFilePath": call.input["planFilePath"],
    }
    assert meta["call_verified"] is True
    pending = plugin._pending_approvals["sess-1"]
    assert (pending.approve_number, pending.decline_number) == (2, None)
    assert pending.restore_mode == "default"
    assert await tailer.dialogs.reply_refusal(pending) is None


async def test_plan_approval_2_1_345_without_a_named_path_has_no_text() -> None:
    plugin, runtime, tailer = await _surface_2_1_345("plan_approval_2_1_345.txt")

    meta = runtime._emit_adapter_event.call_args.args[3]
    assert meta["tool_input"] == {"plan": ""}
    assert meta["call_verified"] is False
    pending = plugin._pending_approvals["sess-1"]
    assert await tailer.dialogs.reply_refusal(pending) is None


async def test_no_reemit_for_a_cut_short_plan_path_once_its_call_resolves(
    tmp_path: Path,
) -> None:
    # The call has its result and leaves the source, but its dialog lingers: the
    # path it named is remembered, so the dialog is no new request.
    slug = "make-a-very-short-misty-pike-of-00000000-0000-4000-8000-000000000000"
    calls = _Calls(_plan_call(tmp_path, slug))
    plugin, runtime, tailer = await _surface_2_1_345(
        "plan_approval_tilde_elided_2_1_345.txt", calls=calls
    )
    del plugin._pending_approvals["sess-1"]
    calls.calls.clear()

    for _ in range(3):
        await tailer.dialogs.poll()

    assert runtime._emit_adapter_event.call_count == 1


async def test_a_cut_short_plan_path_is_forgotten_when_its_dialog_closes(
    tmp_path: Path,
) -> None:
    slug = "make-a-very-short-misty-pike-of-00000000-0000-4000-8000-000000000000"
    calls = _Calls(_plan_call(tmp_path, slug))
    _, runtime, tailer = await _surface_2_1_345(
        "plan_approval_tilde_elided_2_1_345.txt", calls=calls
    )
    shown = runtime.tmux.capture_snapshot.return_value
    calls.calls.clear()

    runtime.tmux.capture_snapshot.return_value = _load("ready.txt")
    await tailer.dialogs.poll()
    runtime.tmux.capture_snapshot.return_value = shown
    await tailer.dialogs.poll()
    await tailer.dialogs.poll()

    meta = runtime._emit_adapter_event.call_args.args[3]
    assert meta["tool_input"] == {"plan": ""}
    assert meta["call_verified"] is False


async def test_a_cut_short_plan_path_is_resolved_again_for_another_plan(
    tmp_path: Path,
) -> None:
    first = _plan_call(
        tmp_path / "first",
        "make-a-very-short-misty-pike-of-00000000-0000-4000-8000-000000000000",
    )
    second = _plan_call(
        tmp_path / "second",
        "make-a-very-short-humble-fern-of-00000000-0000-4000-8000-000000000000",
    )
    Path(second.input["planFilePath"]).write_text("# Second plan")
    _, runtime, tailer = await _surface_2_1_345(
        "plan_approval_tilde_elided_2_1_345.txt", calls=_Calls(first, second)
    )

    # Another plan's dialog replaces it, with no moment without a dialog between.
    runtime.tmux.capture_snapshot.return_value = _load(
        "plan_approval_middle_elided_2_1_345.txt"
    )
    await tailer.dialogs.poll()
    await tailer.dialogs.poll()

    meta = runtime._emit_adapter_event.call_args.args[3]
    assert meta["tool_input"]["plan"] == "# Second plan"
    assert meta["tool_input"]["planFilePath"] == second.input["planFilePath"]


async def test_a_cut_short_plan_path_is_forgotten_when_its_reply_is_refused(
    tmp_path: Path,
) -> None:
    slug = "make-a-very-short-misty-pike-of-00000000-0000-4000-8000-000000000000"
    calls = _Calls(_plan_call(tmp_path, slug))
    plugin, runtime, tailer = await _surface_2_1_345(
        "plan_approval_tilde_elided_2_1_345.txt", calls=calls
    )
    calls.calls.clear()
    plugin._tailers["sess-1"] = _TailerRun(tailer, MagicMock())

    await plugin.refuse_reply(runtime, "sess-1", "refused")
    await tailer.dialogs.poll()
    await tailer.dialogs.poll()

    meta = runtime._emit_adapter_event.call_args.args[3]
    assert meta["tool_input"] == {"plan": ""}
    assert meta["call_verified"] is False


async def test_safeguards_popup_is_not_dismissed_and_notes_once() -> None:
    # Esc on this popup cancels the turn and saves no choice, so the watcher
    # sends no key and records one note per appearance for the human to answer
    # in the Terminal view.
    plugin = ClaudeTtyPlugin()
    session = _make_session()
    modal = _load("safeguard_flag_popup.txt")
    ready = _load("ready.txt")
    snapshots = [modal, modal, modal, ready, modal]
    runtime = _make_runtime(session, modal)
    runtime.tmux.capture_snapshot = AsyncMock(side_effect=snapshots)
    tailer = _make_tailer(plugin, runtime)

    for _ in range(len(snapshots)):
        await tailer.dialogs.poll()

    runtime.tmux.send_bytes.assert_not_called()
    runtime.tmux.send_input.assert_not_called()
    assert runtime._record_system_event.await_count == 2
    assert "Terminal view" in runtime._record_system_event.call_args.args[1]
    runtime._emit_adapter_event.assert_not_called()
