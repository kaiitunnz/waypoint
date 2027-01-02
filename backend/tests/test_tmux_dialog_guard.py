"""Nothing is typed into a Codex or OpenCode terminal outside its input box,
where an approval takes Enter, and for Codex single letters, as an answer."""

import asyncio
from pathlib import Path

import pytest

from pane_input_harness import FakePane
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
from waypoint.transports import InputBlockedError, InputNotSubmittedError, Leftover

AGENTS = {
    "codex": ("codex_empty", "codex_approval_command"),
    "opencode": ("opencode_empty", "opencode_permission_shell"),
}


@pytest.fixture(autouse=True)
def quick_looks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tmux_transport, "_BOX_POLL_SECONDS", 0, raising=False)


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
    pane = FakePane(AGENTS[backend][1])
    runtime = terminal(tmp_path, monkeypatch, pane, backend)

    with pytest.raises(InputBlockedError):
        asyncio.run(runtime.approve("s1", request_))

    assert pane.keys == []
    assert recorded(runtime) == []


@pytest.mark.parametrize("backend", AGENTS)
def test_a_message_types_nothing_into_an_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    pane = FakePane(AGENTS[backend][1])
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
    pane = FakePane(AGENTS[backend][0])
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
    looks = 0

    async def launching(*args: str) -> str:
        nonlocal looks
        looks += 1
        if looks == 12:
            pane.start = FakePane("codex_empty").start
        return await pane.run(*args)

    runtime = terminal(tmp_path, monkeypatch, pane)
    monkeypatch.setattr(runtime.tmux, "_run", launching)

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
