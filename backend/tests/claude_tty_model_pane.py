"""What the model-pick and switch-back tests share: a pane that answers the keys
of a ``/model`` pick with captured screens, and readers of the session."""

import re
from pathlib import Path
from typing import Any

import pytest

from claude_tty_transcripts import FedSource, jsonl
from waypoint.backends.claude_tty import model_picker
from waypoint.backends.claude_tty.plugin import ClaudeTtyPlugin
from waypoint.backends.claude_tty.tailer import TranscriptTailer
from waypoint.runtime import SessionRuntime

FIXTURES = Path(__file__).parent / "fixtures" / "claude_tty_pane"
UP, DOWN, ESC, ENTER = b"\x1b[A", b"\x1b[B", b"\x1b", b"\r"
_ROW_RE = re.compile(r"^(\s*)(?:❯ |  )(\d+\.)", re.M)


def screen(name: str) -> str:
    return (FIXTURES / f"{name}.txt").read_text()


def select(shown: str, row: int) -> str:
    """``shown`` with the cursor on its ``row``-th numbered row."""
    return _ROW_RE.sub(
        lambda match: match[1]
        + ("❯ " if int(match[2][:-1]) == row + 1 else "  ")
        + match[2],
        shown,
    )


class FakePane:
    """Claude's input box, ``/model`` selector and switch confirmation, as far as
    the keys of a pick move them."""

    def __init__(
        self,
        selector: str = "model_picker_running_version",
        *,
        # The row the selector opens on.
        cursor: int = 5,
        confirms: bool = True,
        opens: bool = True,
        idle: str = "ready",
        # The model name Claude reports for the pick.
        reports: str = "Opus 5.6",
        # The confirmation's screen.
        confirm: str | None = None,
        # Whether the input box shows what is typed into it.
        types: bool = True,
    ) -> None:
        self.selector = screen(selector)
        self.cursor = cursor
        self.confirms = confirms
        self.opens = opens
        self.reports = reports
        self.confirm = confirm or screen("model_switch_confirm_ansi")
        self.types = types
        self.state = "idle"
        self.idle = screen(idle)
        self.sent: list[bytes] = []

    async def capture(self, _target: str, _start_line: int = -200) -> str:
        match self.state:
            case "typed":
                return screen("model_command_typed_ansi")
            case "selector":
                return select(self.selector, self.cursor)
            case "confirm":
                return self.confirm
            case "picked":
                # The name is styled apart from the words around it.
                return screen("model_picked_session_ansi").replace(
                    "Opus 5.6", self.reports
                )
            case _:
                return self.idle

    async def send(self, _target: str, data: bytes) -> None:
        self.sent.append(data)
        match self.state, data:
            case "idle", b"/model " if self.types:
                self.state = "typed"
            case "typed", b"\r" if self.opens:
                self.state = "selector"
            case "typed", b"\x15":
                self.state = "idle"
            case "selector", b"s":
                self.state = "confirm" if self.confirms else "picked"
            case "selector", b"\x1b":
                self.state = "idle"
            case "selector", _:
                self.cursor += data.count(DOWN) - data.count(UP)
            case "confirm", b"\r":
                self.state = "picked"
            case "confirm", b"\x1b":
                self.state = "selector"


def attach(
    monkeypatch: pytest.MonkeyPatch, runtime: SessionRuntime, pane: FakePane
) -> FakePane:
    """Have ``runtime``'s tmux show ``pane``, with no waits between reads."""
    monkeypatch.setattr(runtime.tmux, "capture_snapshot", pane.capture)
    monkeypatch.setattr(runtime.tmux, "send_bytes", pane.send)
    monkeypatch.setattr(model_picker, "POLL_SECONDS", 0)
    return pane


def plugin_of(runtime: SessionRuntime) -> ClaudeTtyPlugin:
    plugin = runtime.registry.get("claude_tty")
    assert isinstance(plugin, ClaudeTtyPlugin)
    return plugin


def notes_of(runtime: SessionRuntime) -> list[str]:
    return [event.text for event in runtime.storage.list_events("s1")]


async def read_records(runtime: SessionRuntime, *records: dict[str, Any]) -> None:
    """Have a tailer of the session read ``records``."""
    source = FedSource()
    tailer = TranscriptTailer(
        session_id="s1", source=source, runtime=runtime, plugin=plugin_of(runtime)
    )
    source.feed(jsonl(*records))
    await tailer._drain()
