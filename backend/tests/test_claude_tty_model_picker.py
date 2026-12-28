"""Picking a model in Claude's ``/model`` selector for the session only, against
screens captured from Claude Code."""

from pathlib import Path

import pytest

from claude_tty_model_pane import (
    DOWN,
    ENTER,
    ESC,
    UP,
    FakePane,
    attach,
    screen,
)
from test_claude_model_fallback import make_runtime
from waypoint.backends.claude_tty import model_picker, pane_dialog
from waypoint.runtime import SessionRuntime


def _selector(*rows: str) -> str:
    body = "\n".join(f"    {index}. {row}" for index, row in enumerate(rows, 1))
    return (
        f"{'▔' * 80}\n  Select model\n  Your pick is the default.\n{body}\n"
        "  ↑/↓ to navigate · s to use this session only · enter to save · esc to cancel"
    )


def _picked_name(
    shown: str, model: str, version: tuple[int, ...] | None = None
) -> str | None:
    rows = pane_dialog.parse_model_rows(shown)
    assert rows is not None
    index = model_picker.find_row(rows, model_picker.model_target(model, version))
    return None if index is None else rows[index].name


@pytest.mark.parametrize(
    "fixture, model, row",
    [
        ("model_picker_default", "opus", "Opus"),
        ("model_picker_default", "opus[1m]", "Opus"),
        ("model_picker_default", "claude-opus-5-6", "Opus"),
        ("model_picker_default", "claude-opus-5-6[1m]", "Opus"),
        ("model_picker_default", "sonnet[1m]", "Sonnet"),
        ("model_picker_default", "haiku", "Haiku"),
        ("model_picker_default", "claude-opus-5-5", None),
        ("model_picker_default", "claude-sonnet-5-5", None),
        ("model_picker_running_version", "claude-opus-5-5", "Opus 5.5"),
        # The "Opus 5.5" row's description names Opus 5.6 too.
        ("model_picker_running_version", "opus", "Opus"),
        ("model_picker_running_version", "claude-opus-5-6", "Opus"),
        ("model_picker_after_switch_ansi", "opus", "Opus"),
        ("model_picker_after_switch_ansi", "claude-opus-5", "Opus 5"),
        # Claude names the family's row by version where the account is a subscription.
        ("model_picker_session", "opus", "Opus 5.6"),
        ("model_picker_session", "opus[1m]", "Opus 5.6"),
        ("model_picker_session", "fable", "Fable 5.2"),
    ],
)
def test_the_row_of_a_chosen_model_is_found(
    fixture: str, model: str, row: str | None
) -> None:
    assert _picked_name(screen(fixture), model) == row


def test_the_names_follow_the_cli_version() -> None:
    shown = screen("model_selector_2_1_345")

    assert _picked_name(shown, "opus", (2, 1, 345)) == "Opus 5.5"
    assert _picked_name(shown, "claude-opus-5-5", (2, 1, 345)) == "Opus 5.5"
    # A CLI taken for the latest names another Opus, so no row is taken.
    assert _picked_name(shown, "opus") is None


def test_the_row_naming_the_chosen_id_wins() -> None:
    shown = _selector(
        "Opus                   Opus 5.6 · For complex work",
        "My Opus                Custom model (claude-opus-5-6)",
    )

    assert _picked_name(shown, "claude-opus-5-6") == "My Opus"
    assert _picked_name(shown, "opus") == "Opus"
    assert _picked_name(shown, "my-gateway-model") is None


def test_a_wrapped_custom_row_is_still_found() -> None:
    shown = _selector("Sonnet 5.5   Custom model (claude-son").replace(
        "claude-son", "claude-son\n                 net-5-5)"
    )

    assert _picked_name(shown, "claude-sonnet-5-5") == "Sonnet 5.5"


def test_the_one_m_row_is_told_from_its_bare_one() -> None:
    shown = _selector(
        "Opus 4.6                 Previous version",
        "Opus 4.6 (1M context)    Previous version",
    )

    assert _picked_name(shown, "claude-opus-4-6") == "Opus 4.6"
    assert _picked_name(shown, "claude-opus-4-6[1m]") == "Opus 4.6 (1M context)"


@pytest.mark.parametrize(
    "row, model",
    [
        ("Default (recommended) ✔  Opus 5.6 · For complex work", "opus"),
        ("Default (recommended)    Custom model (claude-opus-5-6)", "claude-opus-5-6"),
    ],
    ids=["by-description", "naming-the-id"],
)
def test_the_default_row_is_never_the_chosen_model(row: str, model: str) -> None:
    assert _picked_name(_selector(row), model) is None


def test_rows_keep_their_wrapped_description_and_highlight() -> None:
    rows = pane_dialog.parse_model_rows(screen("model_picker_after_switch_ansi"))

    assert rows is not None
    assert [row.name for row in rows][-2:] == ["Haiku", "Opus 5"]
    assert rows[4].description.endswith("over 100k)")
    assert [row.selected for row in rows] == [False] * 5 + [True]


async def _pick(
    runtime: SessionRuntime, model: str = "opus", idle: list[bool] | None = None
) -> tuple[bool, list[list[str]]]:
    pressed: list[list[str]] = []
    answers = iter(idle or [])

    async def on_press(names: list[str]) -> None:
        pressed.append(names)

    picked = await model_picker.pick_for_session(
        runtime.tmux,
        "%0",
        model_picker.model_target(model, None),
        still_idle=lambda: next(answers, True),
        on_press=on_press,
    )
    return picked, pressed


@pytest.mark.parametrize("confirms", [True, False], ids=["confirm", "no-confirm"])
async def test_a_pick_walks_to_the_row_and_confirms(
    confirms: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path)
    pane = attach(monkeypatch, runtime, FakePane(confirms=confirms))

    picked, pressed = await _pick(runtime)

    assert (picked, pressed) == (True, [["opus", "opus 5.6"]])
    expected = [b"/model ", ENTER, UP, UP, UP, UP, b"s"]
    assert pane.sent == [*expected, ENTER] if confirms else expected


async def test_a_pick_moves_down_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path)
    pane = attach(monkeypatch, runtime, FakePane(cursor=1, reports="Opus 5.5"))

    picked, _ = await _pick(runtime, "claude-opus-5-5")

    assert picked
    assert pane.sent == [b"/model ", ENTER, DOWN, DOWN, DOWN, DOWN, b"s", ENTER]


async def test_a_pick_walks_a_subscription_selector(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path)
    pane = attach(
        monkeypatch,
        runtime,
        FakePane(
            "model_picker_session",
            cursor=4,
            confirm=screen("model_switch_confirm"),
            reports="Fable 5.2",
        ),
    )

    picked, pressed = await _pick(runtime, "fable")

    # A subscription's row has no "name ·" description, so its whole text rides along.
    assert picked
    assert pressed[0][:2] == ["fable", "fable 5.2"]
    assert pane.sent == [b"/model ", ENTER, UP, UP, b"s", ENTER]


async def test_a_confirmation_that_would_go_back_is_not_entered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path)
    going_back = (
        screen("model_switch_confirm")
        .replace("\u276f 1.", "  1.")
        .replace("  2. No", "\u276f 2. No")
    )
    pane = attach(monkeypatch, runtime, FakePane(confirm=going_back))

    picked, _ = await _pick(runtime)

    assert not picked
    assert pane.sent[-1] == b"s"


async def test_enter_waits_for_the_box_to_show_the_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path)
    pane = attach(monkeypatch, runtime, FakePane(types=False))

    picked, _ = await _pick(runtime)

    assert not picked
    assert pane.sent == [b"/model "]


async def test_close_leaves_a_confirmation_and_its_selector(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path)
    pane = attach(monkeypatch, runtime, FakePane())
    pane.state = "confirm"

    closed = await model_picker.close(runtime.tmux, "%0")

    assert (closed, pane.state) == (True, "idle")
    assert pane.sent == [ESC, ESC]


@pytest.mark.parametrize(
    "stale, escapes", [(3, 1), (16, 4)], ids=["slow-redraw", "esc-lost"]
)
async def test_close_sends_an_unchanged_screen_one_esc_at_a_time(
    stale: int, escapes: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path)
    pane = attach(monkeypatch, runtime, FakePane())
    selector = screen("model_picker_default")
    shown = iter([selector] * stale)

    async def capture(_target: str, _start_line: int = -200) -> str:
        return next(shown, screen("ready"))

    async def send(_target: str, data: bytes) -> None:
        pane.sent.append(data)

    monkeypatch.setattr(runtime.tmux, "capture_snapshot", capture)
    monkeypatch.setattr(runtime.tmux, "send_bytes", send)

    await model_picker.close(runtime.tmux, "%0")

    assert pane.sent == [ESC] * escapes


async def test_a_confirmation_still_up_after_enter_is_not_entered_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path)
    pane = attach(monkeypatch, runtime, FakePane())
    lingering = iter([pane.confirm] * 2)

    async def capture(target: str, start_line: int = -200) -> str:
        if pane.state == "picked" and (shown := next(lingering, None)):
            return shown
        return await pane.capture(target, start_line)

    monkeypatch.setattr(runtime.tmux, "capture_snapshot", capture)

    picked, _ = await _pick(runtime)

    assert picked
    assert pane.sent.count(ENTER) == 2


async def test_close_closes_a_selector_cut_of_its_title(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path)
    pane = attach(monkeypatch, runtime, FakePane())
    short = "\n".join(screen("model_picker_default").splitlines()[3:])
    assert pane_dialog.classify(short) is pane_dialog.PaneScreen.EFFORT_POPUP
    shown = iter([short])

    async def capture(_target: str, _start_line: int = -200) -> str:
        return next(shown, screen("ready"))

    monkeypatch.setattr(runtime.tmux, "capture_snapshot", capture)

    assert await model_picker.close(runtime.tmux, "%0")
    assert pane.sent == [ESC]


def test_the_recovered_screen_reports_the_pick() -> None:
    shown = screen("model_picked_session_ansi")

    assert pane_dialog.shows_session_pick(shown, ["opus 5.6"])
    assert not pane_dialog.shows_session_pick(shown, ["sonnet 5.6"])
    assert not pane_dialog.shows_session_pick(screen("ready"), ["opus 5.6"])


def test_a_success_above_a_newer_model_command_is_not_this_picks() -> None:
    lines = screen("model_picked_session_ansi").split("\n")
    report = next(i for i, line in enumerate(lines) if "for this session only" in line)
    newer = [lines[report - 1], "  ⎿  Kept model as Opus 5"]
    shown = "\n".join(lines[: report + 1] + newer + lines[report + 1 :])

    assert not pane_dialog.shows_session_pick(shown, ["opus 5.6"])


def test_an_approval_quoting_the_confirmation_is_not_one() -> None:
    quoting = screen("approval_bash_2_1_345").replace(
        "mkdir /tmp/probe/repo/probe_subdir",
        "echo 'Switch model? enter to confirm'",
    )

    assert pane_dialog.classify(quoting) is pane_dialog.PaneScreen.APPROVAL
    assert not pane_dialog.shows_switch_confirm(quoting)
    assert pane_dialog.shows_switch_confirm(screen("model_switch_confirm"))


async def test_a_selector_that_never_opens_leaves_no_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path)
    pane = attach(monkeypatch, runtime, FakePane(opens=False))

    picked, _ = await _pick(runtime)
    closed = await model_picker.close(runtime.tmux, "%0")

    assert (picked, closed) == (False, False)
    assert pane.sent == [b"/model ", ENTER, b"\x15"]
    assert pane.state == "idle"


@pytest.mark.parametrize(
    "idle, keys",
    [([False], [b"/model "]), ([True, False], [b"/model ", ENTER, UP, UP, UP, UP])],
    ids=["before-enter", "before-s"],
)
async def test_a_turn_that_starts_stops_the_pick(
    idle: list[bool],
    keys: list[bytes],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = make_runtime(tmp_path)
    pane = attach(monkeypatch, runtime, FakePane())

    picked, pressed = await _pick(runtime, idle=idle)

    assert (picked, pressed) == (False, [])
    assert pane.sent == keys


async def test_a_selector_without_a_session_pick_is_not_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path)
    pane = attach(monkeypatch, runtime, FakePane())
    pane.selector = pane.selector.replace("s to use this session only · ", "")

    picked, pressed = await _pick(runtime)

    assert (picked, pressed) == (False, [])
    assert pane.sent == [b"/model ", ENTER]


async def test_close_catches_a_selector_that_draws_late(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path)
    pane = attach(monkeypatch, runtime, FakePane())
    reads = 0

    async def capture(_target: str, _start_line: int = -200) -> str:
        nonlocal reads
        reads += 1
        pane.state = "selector" if reads == 3 else pane.state
        return await pane.capture(_target)

    monkeypatch.setattr(runtime.tmux, "capture_snapshot", capture)

    await model_picker.close(runtime.tmux, "%0")

    assert pane.sent == [ESC]


async def test_close_sends_no_esc_over_a_running_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path)
    pane = attach(monkeypatch, runtime, FakePane(idle="model_turn_running_ansi"))

    await model_picker.close(runtime.tmux, "%0")

    assert pane.sent == []
