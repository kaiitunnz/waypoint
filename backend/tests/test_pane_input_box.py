"""What Codex and OpenCode read as their input box, and as submitted, on screens
captured from the real programs (Codex 0.100.0, 0.140.0 and 0.177-0.180, OpenCode
2.4.1)."""

import asyncio
from dataclasses import replace

import pytest

from pane_input_harness import FIXTURES, FakePane
from waypoint.backends.base import InputBox, PaneView
from waypoint.backends.codex.plugin import CodexPlugin
from waypoint.backends.opencode.plugin import OpenCodePlugin
from waypoint.backends.pane_text import cell_text, pane_cells
from waypoint.backends.tmux.adapter import TmuxAdapter

MESSAGE_BOXES = [
    "codex_empty",
    "codex_empty_0_140",
    "codex_empty_0_100",
    "codex_typed",
    "codex_two_lines",
    "codex_quoted_prompt",
    "codex_attachment",
    "codex_large_paste",
    "codex_tall_box",
    "codex_narrow",
    "codex_working",
    "codex_resumed",
    "codex_slash_menu",
    "codex_file_popup",
    "codex_prompt_in_the_message",
    "opencode_empty",
    "opencode_typed",
    "opencode_two_lines",
    "opencode_attachment",
    "opencode_tall_box",
    "opencode_narrow",
    "opencode_working",
    "opencode_resumed",
    "opencode_terminal_theme",
    "opencode_slash_menu",
    "opencode_file_popup",
    # The lucent-orng theme, whose background is transparent.
    "opencode_transparent_empty",
    "opencode_transparent_typed",
    "opencode_transparent_narrow",
    "opencode_transparent_sent",
]

SHELL_BOXES = [
    "codex_shell_mode",
    "opencode_shell_mode",
    "opencode_transparent_shell_mode",
]

NOT_A_BOX = [
    "codex_launching",
    "codex_approval_command",
    "codex_approval_command_0_100",
    "codex_approval_patch",
    "codex_approval_narrow",
    "codex_question",
    "codex_question_notes",
    "codex_question_notes_0_140",
    "codex_update_popup",
    "codex_trust_prompt",
    "codex_sign_in",
    "codex_model_picker",
    "codex_permissions_picker",
    "codex_resume_picker",
    "codex_review_picker",
    "codex_review_instructions",
    "codex_rename",
    "codex_rename_0_140",
    "opencode_permission_shell",
    "opencode_permission_always",
    "opencode_permission_write",
    "opencode_permission_narrow",
    "opencode_permission_subagent",
    "opencode_reject_reason",
    "opencode_question",
    "opencode_question_own_answer",
    "opencode_command_palette",
    "opencode_model_picker",
    "opencode_rename",
    # Dialogs drawn over the box in a short pane.
    "opencode_rename_over_box",
    "opencode_palette_over_box",
    "opencode_rename_at_the_bar",
    "opencode_transparent_rename_over_box",
    "opencode_launching",
    "opencode_transparent_permission",
    "opencode_transparent_question_own_answer",
    "opencode_transparent_reject_reason",
]


def view_of(name: str) -> PaneView:
    adapter = TmuxAdapter()
    adapter._run = FakePane(name).run  # type: ignore[method-assign]
    return asyncio.run(adapter.pane_view("%1"))


def plugin_for(name: str) -> CodexPlugin | OpenCodePlugin:
    return CodexPlugin() if name.startswith("codex") else OpenCodePlugin()


def read(name: str) -> InputBox | None:
    return plugin_for(name).pane_input_box(view_of(name))


@pytest.mark.parametrize("name", MESSAGE_BOXES)
def test_a_message_box_is_read(name: str) -> None:
    assert read(name) is InputBox.MESSAGE


@pytest.mark.parametrize("name", SHELL_BOXES)
def test_a_box_in_shell_mode_is_told_apart(name: str) -> None:
    assert read(name) is InputBox.SHELL


@pytest.mark.parametrize("name", NOT_A_BOX)
def test_anything_else_is_not_a_box(name: str) -> None:
    assert read(name) is None


@pytest.mark.parametrize("name", MESSAGE_BOXES + SHELL_BOXES)
def test_a_hidden_cursor_is_in_no_box(name: str) -> None:
    view = replace(view_of(name), cursor_visible=False)
    assert plugin_for(name).pane_input_box(view) is None


@pytest.mark.parametrize("name", ["opencode_typed", "opencode_transparent_typed"])
def test_a_typed_bar_does_not_hide_the_box(name: str) -> None:
    view = view_of(name)
    rows = tuple(row.replace("half a message", "half ┃ message") for row in view.rows)
    assert rows != view.rows
    assert OpenCodePlugin().pane_input_box(replace(view, rows=rows)) is InputBox.MESSAGE


@pytest.mark.parametrize(
    ("name", "old", "new"),
    [
        # A blank under the bar edges a box only in the bar's colour,
        (
            "opencode_transparent_typed",
            "43m \x1b",
            "43m\x1b[38;2;238;238;238m \x1b",
        ),
        # and only around a cursor that nothing is filled behind.
        (
            "opencode_transparent_typed",
            "half a message",
            "half a message\x1b[48;2;42;26;21m \x1b[49m",
        ),
        # A question's notes field has a bold prompt of its own and a dim echo
        # above it. Either is enough.
        ("codex_question_notes", "\x1b[1;2m› ", "\x1b[1m› "),
        ("codex_question_notes", "\x1b[1m›\x1b[0m why", "› why"),
    ],
    ids=["edge-colour", "filled-cursor", "bold-prompt", "dim-echo"],
)
def test_a_screen_with_one_mark_changed_is_not_a_box(
    name: str, old: str, new: str
) -> None:
    view = view_of(name)
    rows = tuple(row.replace(old, new) for row in view.rows)
    assert rows != view.rows
    assert plugin_for(name).pane_input_box(replace(view, rows=rows)) is None


@pytest.mark.parametrize(
    ("name", "sent", "submitted"),
    [
        ("codex_typed", "half a message", False),
        ("codex_empty", "half a message", True),
        ("codex_prompt_in_the_message", "first line\n› x", False),
        ("codex_large_paste", "a message long enough to be folded", False),
        # Words the footer under an emptied composer holds.
        ("codex_empty", "default", True),
        ("codex_empty_0_140", "default", True),
        ("codex_empty_0_100", "shortcuts", True),
        # Rows under the first, on a box that fills the screen to its rule.
        ("codex_tall_box", "line 36\nline 37\nline 38", False),
        ("opencode_typed", "half a message", False),
        ("opencode_tall_box", "a message long enough to be folded", False),
        ("opencode_transparent_typed", "half a message", False),
        ("opencode_transparent_sent", "hello there", True),
    ],
)
def test_whether_a_message_has_left_the_box(
    name: str, sent: str, submitted: bool
) -> None:
    pane_text = FakePane(name).start.partition("\n")[2]
    assert plugin_for(name).confirm_pane_submit(pane_text, sent) is submitted


def test_every_captured_screen_is_listed() -> None:
    listed = {*MESSAGE_BOXES, *SHELL_BOXES, *NOT_A_BOX}
    assert {path.stem for path in FIXTURES.glob("*.txt")} == listed


def test_cells_count_terminal_columns_and_carry_attributes_over_rows() -> None:
    first, second = pane_cells(
        ["\x1b[1;48;5;236m字e\u0301", "a\x1b[22m\x1b[49mb\x1b]8;;x\x1b\\c"]
    )
    [colours] = pane_cells(["\x1b[38;2;1;2;3;41ma\x1b[93;107mb\x1b[39;49mc"])
    assert cell_text(first) == "字e"
    assert len(first) == 3
    assert all(cell.bold and cell.background == (5, 236) for cell in first)
    assert second[0].bold and second[0].background == (5, 236)
    assert not second[1].bold and second[1].background == ()
    assert cell_text(second) == "abc"
    assert [(cell.foreground, cell.background) for cell in colours] == [
        ((2, 1, 2, 3), (5, 1)),
        ((5, 11), (5, 15)),
        ((), ()),
    ]
