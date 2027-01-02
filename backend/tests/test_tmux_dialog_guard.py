"""Nothing is typed into a Codex or OpenCode terminal outside its input box,
where an approval takes Enter, and for Codex single letters, as an answer."""

import asyncio
from pathlib import Path
from typing import NamedTuple

import pytest

from pane_input_harness import FakePane, screen
from test_held import make_runtime, make_session
from waypoint.backends.tmux import transport as tmux_transport
from waypoint.runtime import SessionRuntime
from waypoint.schemas import (
    HeldMessageOrigin,
    HeldReason,
    SessionApprovalRequest,
    SessionInputRequest,
    SessionStatus,
)
from waypoint.transports import (
    InputBlockedError,
    InputNotSubmittedError,
    InputOccupiedError,
    Leftover,
    TransportAdapter,
)


class Screens(NamedTuple):
    box: str
    approval: str


AGENTS = {
    "codex": Screens("codex_empty", "codex_approval_command"),
    "opencode": Screens("opencode_empty", "opencode_permission_shell"),
}


@pytest.fixture(autouse=True)
def quick_looks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tmux_transport, "_BOX_POLL_SECONDS", 0)


def terminal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pane: FakePane,
    backend: str = "codex",
) -> SessionRuntime:
    runtime = make_runtime(tmp_path)
    session = make_session(runtime.settings, "s1").model_copy(
        update={
            "backend": backend,
            "transport": "tmux",
            "transport_state": {"tmux_pane": "%9"},
            "status": SessionStatus.WAITING_INPUT,
        }
    )
    runtime.storage.create_session(session)
    monkeypatch.setattr(runtime.tmux, "_run", pane.run)
    return runtime


def send(runtime: SessionRuntime, text: str = "Sounds good, thanks.") -> None:
    asyncio.run(runtime.handle_input("s1", SessionInputRequest(text=text)))


def recorded(runtime: SessionRuntime) -> list[str]:
    return [event.text for event in runtime.storage.list_events("s1")]


def transport_of(runtime: SessionRuntime) -> TransportAdapter:
    return runtime.transport_for(runtime.get_session("s1"))


def send_past_the_guard(runtime: SessionRuntime, text: str = "hi") -> None:
    """Send as a message does that waited for the pane after the runtime's guard."""
    session = runtime.get_session("s1")
    asyncio.run(transport_of(runtime).send_input(session, text))


@pytest.mark.parametrize(
    ("backend", "request_"),
    [
        # OpenCode ignored the typed "n" and took the Enter as "Allow once".
        ("opencode", SessionApprovalRequest(decision="reject")),
        # Codex read the "p" as "yes, and don't ask again".
        (
            "codex",
            SessionApprovalRequest(decision="reject", text="please do not run this"),
        ),
        ("codex", SessionApprovalRequest(decision="reject")),
        ("codex", SessionApprovalRequest(decision="approve")),
    ],
    ids=["opencode-reject", "codex-reject-with-text", "codex-reject", "codex-approve"],
)
def test_an_approval_decision_types_nothing_into_the_approval(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    backend: str,
    request_: SessionApprovalRequest,
) -> None:
    pane = FakePane(AGENTS[backend].approval)
    runtime = terminal(tmp_path, monkeypatch, pane, backend)

    with pytest.raises(InputBlockedError):
        asyncio.run(runtime.approve("s1", request_))

    assert pane.keys == []
    assert recorded(runtime) == []


@pytest.mark.parametrize("backend", AGENTS)
def test_a_message_types_nothing_into_an_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    pane = FakePane(AGENTS[backend].approval)
    runtime = terminal(tmp_path, monkeypatch, pane, backend)

    with pytest.raises(InputBlockedError):
        send(runtime)

    assert pane.keys == []
    assert recorded(runtime) == []


def test_an_agents_message_waits_in_the_queue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pane = FakePane("codex_approval_command")
    runtime = terminal(tmp_path, monkeypatch, pane)

    async def deliver() -> None:
        await runtime.held.deliver(
            "s1", SessionInputRequest(text="hi"), HeldMessageOrigin.AGENT
        )
        await runtime.held.stop()

    asyncio.run(deliver())

    assert pane.keys == []
    [held] = runtime.storage.list_held_messages("s1")
    assert held.hold_reason is HeldReason.DIALOG


@pytest.mark.parametrize("backend", AGENTS)
def test_a_message_goes_into_the_input_box(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    pane = FakePane(AGENTS[backend].box)
    runtime = terminal(tmp_path, monkeypatch, pane, backend)

    send(runtime)

    assert pane.keys == [
        ("send-keys", "-t", "%9", "-l", "--", "Sounds good, thanks."),
        ("send-keys", "-t", "%9", "Enter"),
    ]


@pytest.mark.parametrize("backend", AGENTS)
def test_no_enter_goes_into_an_approval_that_opened_while_typing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    box, approval = AGENTS[backend]
    pane = FakePane(box, typed=approval)
    runtime = terminal(tmp_path, monkeypatch, pane, backend)

    with pytest.raises(InputNotSubmittedError) as refused:
        send(runtime)

    assert refused.value.leftover is Leftover.LEFT
    assert pane.enters == 0
    assert "a dialog opened first" in recorded(runtime)[-1]


def test_the_enter_is_not_repeated_into_an_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The first Enter opens an approval, and the text still reads as unsent.
    pane = FakePane("codex_typed", entered="codex_approval_command")
    runtime = terminal(tmp_path, monkeypatch, pane)

    send(runtime, "1. Yes, proceed")

    assert pane.enters == 1


def test_a_launching_agent_is_waited_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pane = FakePane("codex_launching")
    pane.redraws = {12: "codex_empty"}
    runtime = terminal(tmp_path, monkeypatch, pane)

    send(runtime, "hi")

    assert pane.enters == 1


def test_nothing_is_typed_where_no_box_ever_appears(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pane = FakePane("codex_launching")
    runtime = terminal(tmp_path, monkeypatch, pane)

    with pytest.raises(InputBlockedError):
        send(runtime)

    assert pane.keys == []


def test_a_message_does_not_go_into_a_box_in_shell_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pane = FakePane("codex_shell_mode")
    runtime = terminal(tmp_path, monkeypatch, pane)

    with pytest.raises(InputBlockedError):
        send(runtime)

    assert pane.keys == []
    assert recorded(runtime) == []


def test_no_enter_goes_into_shell_mode_for_a_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pane = FakePane("codex_empty", typed="codex_shell_mode")
    runtime = terminal(tmp_path, monkeypatch, pane)

    with pytest.raises(InputNotSubmittedError):
        send(runtime, "ls -la")

    assert pane.enters == 0


def test_a_command_of_the_humans_is_submitted_from_shell_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Typing its ``!`` is what turns the box to shell mode.
    pane = FakePane("codex_empty", typed="codex_shell_mode", entered="codex_empty")
    runtime = terminal(tmp_path, monkeypatch, pane)

    send(runtime, "!ls -la")

    assert pane.enters == 1


def test_resume_presses_no_enter_into_an_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pane = FakePane("codex_approval_command")
    runtime = terminal(tmp_path, monkeypatch, pane)

    with pytest.raises(InputBlockedError):
        asyncio.run(runtime.resume("s1"))

    assert pane.keys == []


@pytest.mark.parametrize("backend", AGENTS)
def test_the_transport_looks_before_it_types(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    pane = FakePane(AGENTS[backend].approval)
    runtime = terminal(tmp_path, monkeypatch, pane, backend)

    with pytest.raises(InputBlockedError):
        send_past_the_guard(runtime)

    assert pane.keys == []


@pytest.mark.parametrize("backend", AGENTS)
def test_resume_looks_again_before_its_enter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    pane = FakePane(AGENTS[backend].box)
    # The approval opens after the runtime's guard has looked.
    pane.redraws = {2: AGENTS[backend].approval}
    runtime = terminal(tmp_path, monkeypatch, pane, backend)

    with pytest.raises(InputBlockedError):
        asyncio.run(runtime.resume("s1"))

    assert pane.keys == []


@pytest.mark.parametrize(
    ("backend", "name", "looks"),
    [
        ("codex", "codex_approval_command", tmux_transport._DIALOG_LOOKS),
        ("codex", "codex_launching", tmux_transport._LAUNCH_LOOKS),
        # One line, with the cursor hidden.
        ("opencode", "opencode_launching", tmux_transport._LAUNCH_LOOKS),
        # A dialog's field shows the cursor, as a launching screen may.
        (
            "opencode",
            "opencode_question_own_answer",
            tmux_transport._LAUNCH_LOOKS,
        ),
    ],
    ids=["dialog", "blank", "one-line", "cursor-shown"],
)
def test_how_long_a_pane_without_a_box_is_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    backend: str,
    name: str,
    looks: int,
) -> None:
    pane = FakePane(name)
    runtime = terminal(tmp_path, monkeypatch, pane, backend)

    with pytest.raises(InputBlockedError):
        send_past_the_guard(runtime)

    assert pane.looks == looks
    assert pane.keys == []


def test_only_dialog_looks_in_a_row_make_a_dialog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pane = FakePane("codex_approval_command")
    pane.redraws = {4: "codex_launching", 5: "codex_approval_command", 8: "codex_empty"}
    runtime = terminal(tmp_path, monkeypatch, pane)

    send_past_the_guard(runtime)

    assert pane.enters == 1


@pytest.mark.parametrize(
    ("name", "blocked", "ready"),
    [
        ("codex_empty", False, True),
        ("codex_launching", False, False),
        ("codex_approval_command", True, False),
    ],
)
def test_what_the_queue_is_told_of_a_pane(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    blocked: bool,
    ready: bool,
) -> None:
    pane = FakePane(name)
    runtime = terminal(tmp_path, monkeypatch, pane)
    transport = transport_of(runtime)
    session = runtime.get_session("s1")

    assert asyncio.run(transport.input_blocked(session)) is blocked
    assert asyncio.run(transport.ready_for_input(session)) is ready
    if not blocked:
        # Neither waits for a pane that is still launching.
        assert pane.looks == 2


def strand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[SessionRuntime, FakePane]:
    """A send whose Enter a dialog stood in the way of, the dialog since closed
    and the text still in the box."""
    pane = FakePane("codex_empty", typed="codex_approval_command")
    runtime = terminal(tmp_path, monkeypatch, pane)
    with pytest.raises(InputNotSubmittedError):
        send(runtime, "half a message")
    pane.start, pane.typed = screen("codex_typed"), None
    pane.keys.clear()
    return runtime, pane


def test_text_left_in_the_box_is_not_added_to(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, pane = strand(tmp_path, monkeypatch)

    with pytest.raises(InputOccupiedError):
        send(runtime, "another message")
    with pytest.raises(InputNotSubmittedError) as again:
        send(runtime, "half a message")

    assert again.value.leftover is Leftover.ALREADY_THERE
    assert pane.keys == []


def test_the_queue_waits_until_the_text_has_left_the_box(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, pane = strand(tmp_path, monkeypatch)
    transport = transport_of(runtime)
    session = runtime.get_session("s1")

    def holds() -> bool:
        return asyncio.run(transport.holds_unsubmitted_input(session))

    assert holds()
    # Under a dialog there is no telling.
    pane.start = screen("codex_approval_command")
    assert holds()
    pane.start = screen("codex_empty")
    assert not holds()

    send(runtime, "another message")

    assert pane.enters == 1
