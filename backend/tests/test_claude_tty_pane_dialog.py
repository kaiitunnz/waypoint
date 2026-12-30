"""Offline validation of claude_tty pane-dialog detection against captured
fixtures (Claude Code 2.1.177 to 2.1.354). Proves detection/parsing before any live
keystroke wiring.
"""

import re
from collections.abc import Callable
from pathlib import Path

import pytest

from claude_tty_transcripts import APPROVALS_2_1_345
from waypoint.backends.claude_tty.pane_dialog import (
    ApprovalDialog,
    ComposerInput,
    PaneScreen,
    classify,
    columns,
    composer_drawn,
    composer_holds_input,
    composer_input,
    composer_is_empty,
    composer_ready,
    parse_approval,
    parse_model_selector,
    parse_plan_dialog,
    shows_blocking_dialog,
    shows_no_request,
    trust_option_offset,
)
from waypoint.backends.pane_text import strip_ansi

FIXTURES = Path(__file__).parent / "fixtures" / "claude_tty_pane"
_RULE = "─" * 40
_DASHED = "╌" * 40


def _yes_and_no(dialog: ApprovalDialog) -> tuple[int, int]:
    """The numbers of a dialog's first option, a "Yes", and its last, a "No"."""
    first, *_, last = dialog.options
    assert first.label.startswith("Yes") and last.label.startswith("No")
    return first.number, last.number


def _load(name: str) -> str:
    return (FIXTURES / name).read_text()


# AskUserQuestion popups captured from Claude Code 2.1.339 with a raw `claude` in
# a private tmux server. A multiple-choice tab ends in "Space to toggle", the
# others in "Enter to select".
_QUESTION_LAYOUTS = [
    "question_multi.txt",
    "question_multi_ansi.txt",
    "question_multi_toggled.txt",
    "question_multi_narrow.txt",
    "question_multi_wide.txt",
    "question_form_multi_first.txt",
    "question_form_multi_first_single_tab.txt",
    "question_form_single_first.txt",
    "question_form_single_first_multi_tab.txt",
    "question_form_submit.txt",
    "question_single_2_1_339.txt",
    "question_single_2_1_345.txt",
    "question_single_narrow_2_1_345.txt",
    "question_multi_2_1_345.txt",
    "question_form_single_first_2_1_345.txt",
    "question_form_multi_tab_2_1_345.txt",
    "question_yes_no.txt",
    "question_yes_no_multi.txt",
]
# The cursor on the confirm row or in the free-text row: the footer carries
# neither "Space to toggle" nor "Enter to select", and the person is driving the
# popup.
_HUMAN_DRIVEN_QUESTION_STATES = [
    "question_multi_confirm_row.txt",
    "question_multi_free_text.txt",
    "question_single_free_text.txt",
    "question_single_free_text_2_1_345.txt",
    "question_multi_confirm_row_2_1_345.txt",
]
# Popups other than questions, captured from Claude Code 2.1.345. Its plan footer
# draws a path too long for the pane cut short at the start, in the middle, or
# after the tilde.
_POPUPS_2_1_345 = [
    *((name, PaneScreen.APPROVAL) for name, *_ in APPROVALS_2_1_345),
    ("plan_approval_2_1_345.txt", PaneScreen.PLAN),
    ("plan_approval_middle_elided_2_1_345.txt", PaneScreen.PLAN),
    ("plan_approval_tilde_elided_2_1_345.txt", PaneScreen.PLAN),
    ("trust_dialog_2_1_345.txt", PaneScreen.TRUST),
    ("trust_dialog_narrow_2_1_345.txt", PaneScreen.TRUST),
    ("model_selector_2_1_345.txt", PaneScreen.MODEL_SELECTOR),
    ("model_selector_narrow_2_1_345.txt", PaneScreen.MODEL_SELECTOR),
    ("effort_popup_2_1_345.txt", PaneScreen.EFFORT_POPUP),
    ("effort_popup_narrow_2_1_345.txt", PaneScreen.EFFORT_POPUP),
    ("auto_mode_teaching_toggle_2_1_345.txt", PaneScreen.AUTO_MODE_TEACHING),
    ("auto_mode_teaching_usage_2_1_345.txt", PaneScreen.AUTO_MODE_TEACHING),
    ("auto_mode_teaching_continue_2_1_345.txt", PaneScreen.AUTO_MODE_TEACHING),
]


@pytest.mark.parametrize(
    "fixture, expected",
    [
        ("approval_write.txt", PaneScreen.APPROVAL),
        ("approval_bash.txt", PaneScreen.APPROVAL),
        ("plan_approval.txt", PaneScreen.PLAN),
        ("question_dialog.txt", PaneScreen.QUESTION),
        ("question_dialog_single.txt", PaneScreen.QUESTION),
        ("question_dialog_notes.txt", PaneScreen.QUESTION),
        ("question_with_one_queued.txt", PaneScreen.QUESTION),
        ("question_with_two_queued.txt", PaneScreen.QUESTION),
        *((name, PaneScreen.QUESTION) for name in _QUESTION_LAYOUTS),
        *((name, PaneScreen.OTHER) for name in _HUMAN_DRIVEN_QUESTION_STATES),
        ("approval_with_queued.txt", PaneScreen.APPROVAL),
        ("overflow_bash.txt", PaneScreen.APPROVAL),
        ("trust_dialog.txt", PaneScreen.TRUST),
        ("trust_dialog_2_1_331.txt", PaneScreen.TRUST),
        ("trust_dialog_2_1_331_trust_selected.txt", PaneScreen.TRUST),
        ("model_selector.txt", PaneScreen.MODEL_SELECTOR),
        ("effort_popup.txt", PaneScreen.EFFORT_POPUP),
        ("auto_mode_teaching.txt", PaneScreen.AUTO_MODE_TEACHING),
        *_POPUPS_2_1_345,
        ("ready.txt", PaneScreen.OTHER),
        ("slash_menu.txt", PaneScreen.OTHER),
        ("composer_quotes_dialog.txt", PaneScreen.OTHER),
    ],
)
def test_classify(fixture: str, expected: PaneScreen) -> None:
    assert classify(_load(fixture)) is expected


@pytest.mark.parametrize(
    "fixture, blocks",
    [
        ("approval_write.txt", True),
        ("approval_bash.txt", True),
        ("plan_approval.txt", True),
        ("question_dialog.txt", True),
        ("question_with_one_queued.txt", True),
        ("question_with_two_queued.txt", True),
        *((name, True) for name in _HUMAN_DRIVEN_QUESTION_STATES),
        ("approval_with_queued.txt", True),
        ("overflow_bash.txt", True),
        ("trust_dialog.txt", True),
        ("trust_dialog_2_1_331.txt", True),
        ("trust_dialog_2_1_331_trust_selected.txt", True),
        ("model_selector.txt", True),
        ("effort_popup.txt", True),
        ("auto_mode_teaching.txt", True),
        *((name, True) for name, _ in _POPUPS_2_1_345),
        ("ready.txt", False),
        ("slash_menu.txt", False),
        ("composer_quotes_dialog.txt", False),
    ],
)
def test_shows_blocking_dialog(fixture: str, blocks: bool) -> None:
    # The composer glyph ❯ also marks a dialog's selected option, so the tmux
    # transport must treat any non-composer screen as blocking and refuse to
    # paste/Enter into it (which would auto-select — e.g. approve a tool).
    assert shows_blocking_dialog(_load(fixture)) is blocks


def test_question_footers_across_variants_classify() -> None:
    # These popups key on "Enter to select" and "Esc to cancel"; the navigation
    # hint and "Type something" vary, so neither is a marker.
    single = _load("question_dialog_single.txt")
    multi = _load("question_dialog.txt")
    notes = _load("question_dialog_notes.txt")
    assert "↑/↓ to navigate" in single
    assert "Tab/Arrow keys to navigate" in multi
    assert "n to add notes" in notes and "Type something" not in notes
    assert classify(single) is PaneScreen.QUESTION
    assert classify(multi) is PaneScreen.QUESTION
    assert classify(notes) is PaneScreen.QUESTION


def test_question_dialog_not_mistaken_for_approval() -> None:
    # The AskUserQuestion popup carries options and a navigation footer but is
    # not a permission prompt; parse_approval must reject it so the tailer Escs
    # it rather than firing an approve/decline digit at it.
    assert parse_approval(_load("question_dialog.txt")) is None


def test_yes_no_question_is_not_an_approval() -> None:
    # The popup's footer starts with ↑ but is no scroll hint, so the options under
    # "Do you want to …?" are no footer-less approval.
    screen = _load("question_yes_no.txt")
    assert "Do you want to proceed" in screen
    assert classify(screen) is PaneScreen.QUESTION
    assert parse_approval(screen) is None
    # Its free-text row shows what the person typed, which may start with "No".
    typed = (
        _lowercased_hints(screen)
        .replace("enter to select", "enter to submit · ctrl+g to edit in Vim")
        .replace("3. Type something else", "3. no, not now")
    )
    assert classify(typed) is PaneScreen.OTHER
    footerless = "\n".join(
        [
            "─" * 60,
            "  Ask · Go",
            "  Do you want to proceed with the deploy?",
            "  ❯ 1. Yes",
            "    2. No",
            "    3. Type something else",
        ]
    )
    assert classify(footerless) is PaneScreen.OTHER


@pytest.mark.parametrize(
    "footer",
    ["enter to confirm · esc to cancel", "Enter to confirm", "esc to cancel"],
)
def test_a_startup_prompt_asking_do_you_want_is_no_approval(footer: str) -> None:
    # Approving it would switch the account's billing, and a card would show the
    # key.
    screen = "\n".join(
        [
            _RULE,
            " Detected a custom API key in your environment",
            "",
            " ANTHROPIC_API_KEY: sk-ant-...abcd",
            "",
            " Do you want to use this API key?",
            "",
            "   1. Yes",
            " ❯ 2. No (recommended)",
            "",
            f" {footer}",
        ]
    )
    assert classify(screen) is PaneScreen.OTHER
    assert parse_approval(screen) is None
    assert shows_blocking_dialog(screen) is True


def test_a_narrow_question_popup_with_typed_text_is_no_approval() -> None:
    # A pane too narrow for the footer leaves "esc to cancel", and the free-text row
    # holds what the person typed.
    screen = "\n".join(
        [
            "─" * 28,
            "  Ask · Go",
            "  Do you want to deploy?",
            "    1. Yes",
            "       Ship it",
            "    2. No",
            "       Hold off",
            "  ❯ 3. no, wait for CI",
            "  esc to cancel",
        ]
    )
    assert classify(screen) is PaneScreen.OTHER
    assert parse_approval(screen) is None


@pytest.mark.parametrize(
    "footer, expected",
    [
        ("enter to confirm · esc to cancel", PaneScreen.APPROVAL),
        ("ESC TO CANCEL · Enter to confirm", PaneScreen.APPROVAL),
        ("enter to confirm · ctrl+x r to report unw…", PaneScreen.APPROVAL),
        ("tab to am… · esc to cancel", PaneScreen.APPROVAL),
        ("enter to confirm · s to use this session only", PaneScreen.OTHER),
        ("enter to confirm · esc to cancel ·", PaneScreen.OTHER),
        ("enter to confirm · ctrl+g to edit in Vim", PaneScreen.OTHER),
        ("enter to confirm · ctrl+g to edi…", PaneScreen.OTHER),
        ("enter to confirm · …", PaneScreen.OTHER),
        ("enter to select · esc to cancel", PaneScreen.QUESTION),
        ("↑/↓ to navigate · enter to select · esc to cancel", PaneScreen.QUESTION),
    ],
)
def test_a_ruled_approval_reads_only_permission_hints_on_its_footer(
    footer: str, expected: PaneScreen
) -> None:
    lines = _load("approval_fetch_subagent_2_1_345.txt").splitlines()
    assert lines[-1].strip() == "enter to confirm · esc to cancel"
    screen = "\n".join([*lines[:-1], f" {footer}"])
    assert classify(screen) is expected


def test_dashed_rules_around_the_call_are_what_set_an_approval_apart() -> None:
    lines = _load("approval_fetch_subagent_2_1_345.txt").splitlines()
    without = "\n".join(line for line in lines if not line.startswith("╌"))
    assert classify("\n".join(lines)) is PaneScreen.APPROVAL
    assert classify(without) is PaneScreen.OTHER


@pytest.mark.parametrize(
    "old, new",
    [
        ("3. No, and tell Claude what to do differently", "3. Type something else"),
        ("❯ 1. Yes", "  1. Yes"),
        ("Yes", "Maybe"),
    ],
)
def test_a_ruled_block_is_no_approval_without_its_yes_and_no_rows(
    old: str, new: str
) -> None:
    screen = _load("approval_fetch_subagent_2_1_345.txt")
    assert old in screen
    assert classify(screen.replace(old, new)) is PaneScreen.OTHER


@pytest.mark.parametrize(
    "fixture, queued",
    [
        ("approval_fetch_subagent.txt", ["❯ 1. fix the bug"]),
        ("approval_fetch_subagent_2_1_345.txt", ["❯ 1. fix the bug", "❯ 2. and more"]),
        (
            "approval_with_queued.txt",
            ["❯ 1. fix the bug that is long enough", "       to wrap over two rows"],
        ),
    ],
)
def test_a_numbered_queued_message_below_a_ruled_approval_is_no_option(
    fixture: str, queued: list[str]
) -> None:
    screen = _load(fixture)
    if "QMSG" in screen:
        screen = "\n".join(line for line in screen.splitlines() if "QMSG" not in line)
    screen = "\n".join([screen.rstrip("\n"), "", *[f"  {row}" for row in queued], ""])
    assert classify(screen) is PaneScreen.APPROVAL
    assert (dialog := parse_approval(screen)) is not None
    assert [option.number for option in dialog.options] == [1, 2, 3]
    assert dialog.options[-1].label.startswith("No")


def test_question_footer_with_other_arrows_is_no_scroll_hint() -> None:
    screen = _load("question_yes_no.txt").replace("↑/↓ to navigate", "↑↓ to navigate")
    assert "↑↓ to navigate" in screen
    assert classify(screen) is PaneScreen.QUESTION


def test_scrolled_fetch_dialog_is_still_a_footerless_approval() -> None:
    # A scrolled dialog ends its options with a "↑ …" line.
    screen = "\n".join(
        [
            _RULE,
            " Fetch",
            _DASHED,
            "   https://example.com",
            _DASHED,
            "",
            " Do you want to allow Claude to fetch this content?",
            " ❯ 1. Yes",
            "   2. No, and tell Claude what to do differently (esc)",
            "   ↑ 2 more",
        ]
    )
    assert classify(screen) is PaneScreen.APPROVAL


def _quote(*rows: str) -> list[str]:
    return ["● quoted in the transcript:", *rows]


@pytest.mark.parametrize(
    "screen",
    [
        pytest.param(
            "\n".join(
                [
                    _RULE,
                    "  Pick plugins",
                    "  ❯ [ ] plugin-a",
                    "    [✔] plugin-b",
                    "  ↑/↓ to navigate · Space to toggle · Esc to cancel",
                ]
            ),
            id="footer-and-unnumbered-rows",
        ),
        pytest.param(
            "\n".join(
                [
                    _RULE,
                    "  Ask · X",
                    "  ❯ 1. [ ] A",
                    "    2. [ ] B",
                    "  ↑/↓ to navigate · Esc to cancel",
                ]
            ),
            id="rows-only",
        ),
        pytest.param(
            "\n".join(
                [
                    *_quote("  1. [ ] write the fix"),
                    _RULE,
                    "  Pick plugins",
                    "  ❯ 1. plugin-a",
                    "    2. plugin-b",
                    "  ↑/↓ to navigate · Space to toggle · Esc to cancel",
                ]
            ),
            id="numbered-rows-quoted-above-the-popup",
        ),
        pytest.param(
            "\n".join(
                [
                    *_quote(
                        "  1. [ ] write the fix",
                        "  ↑/↓ to navigate · Space to toggle · Esc to cancel",
                    ),
                    _RULE,
                    "❯ ",
                    _RULE,
                    "  ⏵⏵ auto mode on (shift+tab to cycle)",
                ]
            ),
            id="quoted-above-the-composer",
        ),
        pytest.param(
            "\n".join(
                [
                    "❯ show me the popup text",
                    *_quote(
                        "  1. [ ] write the fix",
                        "  ↑/↓ to navigate · Space to toggle · Esc to cancel",
                    ),
                    _RULE,
                    "  ⏵⏵ auto mode on (shift+tab to cycle)",
                ]
            ),
            id="quoted-above-the-last-rule",
        ),
    ],
)
def test_toggle_footer_needs_the_live_popup(screen: str) -> None:
    assert classify(screen) is PaneScreen.OTHER


def test_multiple_choice_tab_with_its_top_rule_off_screen_classifies() -> None:
    lines = _load("question_multi.txt").splitlines()
    top = next(i for i, line in enumerate(lines) if line.startswith("─"))
    assert classify("\n".join(lines[top + 1 :])) is PaneScreen.QUESTION


def test_approval_and_plan_keep_precedence_over_a_question_footer() -> None:
    extra = "\n  1. [ ] box\n  ↑/↓ to navigate · Space to toggle · Esc to cancel\n"
    # In the dialog's body, as in a command that prints them.
    approval = _load("approval_bash.txt").replace(
        " Do you want to proceed?", f"{extra} Do you want to proceed?"
    )
    plan = _load("plan_approval.txt").replace(
        "Would you like to proceed", f"{extra}Would you like to proceed"
    )
    assert extra in approval and extra in plan
    assert classify(approval) is PaneScreen.APPROVAL
    assert classify(plan) is PaneScreen.PLAN


def test_question_with_queued_message_below_the_toggle_footer() -> None:
    screen = (
        _load("question_multi.txt").rstrip("\n")
        + "\n\n  ❯ QMSG queued during the turn\n"
    )
    assert classify(screen) is PaneScreen.QUESTION
    assert shows_blocking_dialog(screen) is True


_AUTO_MODE_TITLE = "Teach auto mode about your environment?"
_AUTO_MODE_FOOTER = "←/→ to change usage · Enter to continue · Esc to cancel"


def test_auto_mode_teaching_requires_both_anchors() -> None:
    # The consent modal is cancelled with Esc, so it must be anchored exactly:
    # either anchor alone stays OTHER, and only title + complete footer together
    # classify. The footer shares "Esc to cancel" with several dialogs, so it
    # cannot stand alone.
    assert classify(f"│ {_AUTO_MODE_TITLE} │") is PaneScreen.OTHER
    assert classify(f"  {_AUTO_MODE_FOOTER}") is PaneScreen.OTHER
    assert classify(f"{_AUTO_MODE_TITLE}\n{_AUTO_MODE_FOOTER}") is (
        PaneScreen.AUTO_MODE_TEACHING
    )


def test_auto_mode_teaching_not_merged_with_effort_popup() -> None:
    # The effort popup shares the arrow/Enter/Esc affordance but reads
    # "to adjust"/"confirm"; the two screens have different Esc semantics and
    # must not collapse into one classification.
    assert classify(_load("effort_popup.txt")) is PaneScreen.EFFORT_POPUP
    assert classify(_load("auto_mode_teaching.txt")) is PaneScreen.AUTO_MODE_TEACHING


def test_auto_mode_teaching_quoted_in_transcript_is_other() -> None:
    # Both anchors quoted in settled transcript above a live composer must stay
    # OTHER: active-region scoping is the false-positive guard.
    bar = "─" * 80
    screen = "\n".join(
        [
            "  I hit this popup earlier:",
            f"  {_AUTO_MODE_TITLE}",
            f"  {_AUTO_MODE_FOOTER}",
            "",
            "✻ Cogitated for 2m 20s",
            "",
            bar,
            "❯ implement the fix with a captured fixture and tests",
            bar,
            "  ⏵⏵ auto mode on (shift+tab to cycle) · ← for agents",
        ]
    )
    assert classify(screen) is PaneScreen.OTHER


def test_parse_write_approval() -> None:
    dialog = parse_approval(_load("approval_write.txt"))
    assert dialog is not None
    assert dialog.tool_name == "Write"
    assert dialog.target == "probe_out.txt"
    assert dialog.question == "Do you want to create probe_out.txt?"
    assert [(o.number, o.label) for o in dialog.options] == [
        (1, "Yes"),
        (2, "Yes, allow all edits during this session (shift+tab)"),
        (3, "No"),
    ]
    assert _yes_and_no(dialog) == (1, 3)
    assert dialog.options[0].selected is True


def test_parse_bash_approval() -> None:
    dialog = parse_approval(_load("approval_bash.txt"))
    assert dialog is not None
    assert dialog.tool_name == "Bash"
    assert dialog.target == "mkdir /tmp/cc-tty-probe/probe_subdir"
    assert dialog.question == "Do you want to proceed?"
    assert _yes_and_no(dialog) == (1, 3)
    # The conditional always-allow option must not be mistaken for approve/decline.
    assert dialog.options[1].label.startswith("Yes, and always allow")


@pytest.mark.parametrize("wrapped_hint", [False, True])
def test_parse_bash_command_below_auto_mode_hint(wrapped_hint: bool) -> None:
    screen = _load("approval_bash_auto_hint.txt")
    if wrapped_hint:
        screen = screen.replace('— choose "switch', '—\n choose "switch')
    dialog = parse_approval(screen)
    assert dialog is not None
    assert dialog.tool_name == "Bash"
    assert dialog.target == (
        "grep -nE '^ {2,6}\"[a-z_]+\": ' telemetry_payload.json | awk -F: '$1>2000' | head -80"
    )
    assert _yes_and_no(dialog) == (1, 3)


def test_parse_bash_command_preserves_multiline_indentation() -> None:
    screen = _load("approval_bash_auto_hint.txt")
    command_line = next(line for line in screen.splitlines() if line.startswith("│"))
    screen = screen.replace(
        command_line, "│ python - <<'PY'\n│ if True:\n│     print('ok')\n│ PY"
    )
    dialog = parse_approval(screen)
    assert dialog is not None
    assert dialog.target == "python - <<'PY'\nif True:\n    print('ok')\nPY"


@pytest.mark.parametrize("boxed", [False, True])
def test_parse_bash_hint_without_command_has_no_target(boxed: bool) -> None:
    screen = _load("approval_bash_auto_hint.txt")
    command_line = next(line for line in screen.splitlines() if line.startswith("│"))
    screen = screen.replace(command_line, "")
    if not boxed:
        screen = "\n".join(
            line for line in screen.splitlines() if not line.startswith("╌")
        )
    dialog = parse_approval(screen)
    assert dialog is not None
    assert dialog.tool_name == "Bash"
    assert dialog.target is None


def test_legacy_command_mentioning_auto_mode_tip_is_preserved() -> None:
    command = 'echo "Tip: auto mode handles these prompts for you"'
    screen = _load("approval_bash.txt").replace(
        "mkdir /tmp/cc-tty-probe/probe_subdir", command
    )
    dialog = parse_approval(screen)
    assert dialog is not None
    assert dialog.target == command


def test_diff_preview_numbers_are_not_options() -> None:
    # The Write dialog renders a numbered diff line ("  1 waypoint-probe") that
    # must not be parsed as a fourth option.
    dialog = parse_approval(_load("approval_write.txt"))
    assert dialog is not None
    assert [o.number for o in dialog.options] == [1, 2, 3]


def test_parse_approval_returns_none_for_non_approval() -> None:
    assert parse_approval(_load("ready.txt")) is None
    assert parse_approval(_load("trust_dialog.txt")) is None
    assert parse_approval(_load("model_selector.txt")) is None
    # The plan dialog is its own screen, not a tool-permission prompt.
    assert parse_approval(_load("plan_approval.txt")) is None


def test_parse_plan_dialog() -> None:
    dialog = parse_plan_dialog(_load("plan_approval.txt"))
    assert dialog is not None
    assert [(o.number, o.label) for o in dialog.options] == [
        (1, "Yes, and use auto mode"),
        (2, "Yes, manually approve edits"),
        (3, "No, refine with Ultraplan on Claude Code on the web"),
        (4, "Tell Claude what to change"),
    ]
    # Options are selected by label, not position: manual exits to default,
    # auto exits to the "auto" permission mode.
    assert dialog.manual_option is not None and dialog.manual_option.number == 2
    assert dialog.auto_option is not None and dialog.auto_option.number == 1
    assert dialog.plan_path == "~/.claude/plans/make-a-plan-to-linear-hennessy.md"


def test_plan_dialog_options_selected_by_label_not_position() -> None:
    # A plan whose subscription omits the "auto mode" option: manual must still
    # resolve (by label, here at position 1) and auto must be absent.
    screen = "\n".join(
        [
            "Claude is ready to execute. Would you like to proceed?",
            "  ❯ 1. Yes, manually approve edits",
            "    2. No, keep planning",
            "       shift+tab to approve with this feedback",
        ]
    )
    dialog = parse_plan_dialog(screen)
    assert dialog is not None
    assert dialog.auto_option is None
    assert dialog.manual_option is not None and dialog.manual_option.number == 1


def test_manual_option_never_falls_back_to_auto_option() -> None:
    # No option says "manual" but an auto option exists: manual_option must skip
    # it and pick the other "Yes", so a default-target approval can't press
    # "use auto mode" and silently widen permissions.
    screen = "\n".join(
        [
            "Claude is ready to execute. Would you like to proceed?",
            "  ❯ 1. Yes, and use auto mode",
            "    2. Yes, proceed",
            "       shift+tab to approve with this feedback",
        ]
    )
    dialog = parse_plan_dialog(screen)
    assert dialog is not None
    assert dialog.auto_option is not None and dialog.auto_option.number == 1
    assert dialog.manual_option is not None and dialog.manual_option.number == 2


def test_parse_plan_dialog_returns_none_off_screen() -> None:
    assert parse_plan_dialog(_load("approval_write.txt")) is None
    assert parse_plan_dialog(_load("ready.txt")) is None


def test_plan_markers_quoted_above_live_composer_do_not_classify() -> None:
    # The plan question quoted in settled transcript, with a live composer below.
    # The active-region scope drops everything above the composer, so a session
    # merely discussing a plan dialog is not read as having one open.
    screen = "\n".join(
        [
            "I am ready to execute. Would you like to proceed? (from the docs)",
            "  ❯ 1. Yes, and use auto mode",
            "    2. Yes, manually approve edits",
            "",
            '❯ Try "edit a file"',
        ]
    )
    assert classify(screen) is PaneScreen.OTHER
    assert parse_plan_dialog(screen) is None


def test_parse_approval_ignores_quoted_question_above_live_dialog() -> None:
    # A "Do you want to …?" quoted at line-start in the transcript, above a real
    # approval. classify() is region-scoped, so the screen is APPROVAL; the parser
    # must return the live dialog's question (the bottom-most), not the quote.
    screen = "\n".join(
        [
            "Do you want to delete the_old_file.txt?",
            "",
            " Create file",
            "   probe_out.txt",
            " Do you want to create probe_out.txt?",
            " ❯ 1. Yes",
            "   2. No",
            " Esc to cancel · Tab to amend",
        ]
    )
    dialog = parse_approval(screen)
    assert dialog is not None
    assert dialog.question == "Do you want to create probe_out.txt?"
    assert (dialog.tool_name, dialog.target) == ("Write", "probe_out.txt")


def test_parse_model_selector_ignores_quoted_options_above_live_popup() -> None:
    # A quoted "Select model" + option above the live /model popup must not pull
    # spurious rows into the parse; anchor to the bottom-most "Select model".
    screen = "\n".join(
        [
            "Select model",
            "  ❯ 1. Fake Quoted Model    bogus",
            "❯ /model",
            "  Select model",
            "  ❯ 1. Default (recommended) real",
            "    2. Sonnet                real",
            "  Enter to set as default · Esc to cancel",
        ]
    )
    options = parse_model_selector(screen)
    assert options is not None
    assert [o.label for o in options] == [
        "Default (recommended) real",
        "Sonnet                real",
    ]


def test_parse_model_selector() -> None:
    options = parse_model_selector(_load("model_selector.txt"))
    assert options is not None
    labels = [o.label for o in options]
    assert any(label.startswith("Default") for label in labels)
    assert any(label.startswith("Sonnet") for label in labels)
    selected = [o for o in options if o.selected]
    assert len(selected) == 1 and selected[0].number == 1


def test_parse_model_selector_returns_none_off_screen() -> None:
    assert parse_model_selector(_load("ready.txt")) is None


def test_classify_robust_to_spacing_variation() -> None:
    # A reflowed dialog with collapsed/expanded inter-word spacing must still
    # classify via the whitespace-compact anchor match.
    screen = _load("approval_write.txt")
    squeezed = re.sub(r" {2,}", " ", screen)
    padded = screen.replace("Tab to amend", "Tab   to   amend")
    assert classify(squeezed) is PaneScreen.APPROVAL
    assert classify(padded) is PaneScreen.APPROVAL


def test_parse_real_ansi_capture() -> None:
    # A pane captured with `tmux capture-pane -e` (as the live tailer does)
    # carries ANSI colour/cursor codes interleaved with the text. The detector
    # must strip them. This fixture is a real capture from a running session
    # whose Bash dialog rendered no "Bash(...)" header — tool/target must come
    # from the dialog body.
    screen = _load("approval_bash_ansi.txt")
    assert "\x1b" in screen  # guard: fixture really contains escapes
    assert classify(screen) is PaneScreen.APPROVAL
    dialog = parse_approval(screen)
    assert dialog is not None
    assert dialog.tool_name == "Bash"
    assert dialog.target == "mkdir /tmp/cctty-e2e-made"
    assert _yes_and_no(dialog) == (1, 3)


def test_body_extraction_ignores_earlier_scrollback_label() -> None:
    # A line equal to a body label ("Bash command") sitting earlier in the
    # scrollback (e.g. echoed transcript text) must not win over the actual
    # dialog block at the bottom of the pane.
    real = _load("approval_bash.txt")
    decoy = "● I ran a Bash command\n Bash command\n   rm -rf /decoy\n\n"
    dialog = parse_approval(decoy + real)
    assert dialog is not None
    assert dialog.tool_name == "Bash"
    assert dialog.target == "mkdir /tmp/cc-tty-probe/probe_subdir"
    assert dialog.target != "rm -rf /decoy"


def test_overflow_bash_approval_yields_no_tool_but_valid_options() -> None:
    # A long Bash command's box overflows the pane, dropping the "Bash command"
    # label and tool header off the capture. The tool can no longer be read off
    # the pane, but classify and the options still parse — enough for the tailer
    # to approve/decline while it recovers the tool from the transcript.
    dialog = parse_approval(_load("overflow_bash.txt"))
    assert dialog is not None
    assert dialog.tool_name is None
    assert dialog.target is None
    assert dialog.question == "Do you want to proceed?"
    assert _yes_and_no(dialog) == (1, 3)


def test_classify_robust_to_wrapped_footer() -> None:
    # The footer wrapping across two lines breaks a raw substring match but not
    # the compact one.
    screen = _load("approval_bash.txt").replace(
        "Esc to cancel · Tab to amend", "Esc to cancel · Tab to\namend"
    )
    assert classify(screen) is PaneScreen.APPROVAL


def test_quoted_dialog_markers_above_composer_do_not_block() -> None:
    # Regression: a session reasoning about this very parser printed the approval
    # markers into its transcript, then a live composer (with a typed reply) sat
    # below them. Whole-pane matching read the quoted markers as a live dialog and
    # refused every send, wedging the session. Detection must scope to the active
    # region at/below the composer, so quoted markers above it are inert.
    screen = _load("approval_quoted_in_transcript.txt")
    assert "Do you want to" in screen and "Esc to cancel · Tab to amend" in screen
    assert classify(screen) is PaneScreen.OTHER
    assert shows_blocking_dialog(screen) is False
    assert parse_approval(screen) is None


def test_classify_scopes_to_region_below_live_composer() -> None:
    # A constructed pane: approval markers quoted in the transcript, then the live
    # composer below with the user's reply. The composer is the bottom-most prompt,
    # so the quoted markers are settled transcript and must not classify.
    screen = "\n".join(
        [
            "● Discussing the approval dialog parser:",
            '  question marker is "Do you want to" and the footer is',
            "  Esc to cancel · Tab to amend",
            "────────────────────────────",
            "❯ yes, go ahead and implement it",
            "────────────────────────────",
            "  ? for shortcuts",
        ]
    )
    assert classify(screen) is PaneScreen.OTHER
    assert shows_blocking_dialog(screen) is False


def test_message_quoting_dialog_in_composer_does_not_block() -> None:
    # A typed message sits in the composer in full. One quoting a captured
    # dialog (borders, a ❯ option row, footers) must not read as a live dialog,
    # or the submit-confirm loop would refuse to press Enter.
    rule = "─" * 40
    screen = "\n".join(
        [
            rule,
            "❯ please look at this dialog:",
            "  " + "─" * 30,
            "   Do you want to proceed?",
            "   ❯ 1. Yes",
            "  ❯ quoted prompt line",
            "   Esc to cancel · Tab to amend",
            "  " + "─" * 30,
            "  Enter to select · Esc to cancel",
            rule,
            "  ⏸ manual mode on",
        ]
    )
    assert classify(screen) is PaneScreen.OTHER
    assert shows_blocking_dialog(screen) is False
    assert parse_approval(screen) is None


def test_popup_below_slash_command_echo_still_classifies() -> None:
    # The /model and /effort popups render below the composer's own slash-command
    # echo (a free-text ❯ line). The active region must extend from that echo
    # downward so the popup — which is below it — is still detected.
    assert classify(_load("model_selector.txt")) is PaneScreen.MODEL_SELECTOR
    assert classify(_load("effort_popup.txt")) is PaneScreen.EFFORT_POPUP


def test_real_dialog_below_quoted_marker_still_classifies() -> None:
    # A quoted marker on a composer-prompt line — and as the bottom-most such line
    # above a genuine dialog that renders below it — must not suppress detection:
    # the region runs from that line down and still contains the live dialog.
    screen = "\n".join(
        [
            "● Earlier I explained the footer reads Esc to cancel · Tab to amend",
            "❯ ok, now actually delete the file",
            "",
            " Do you want to delete probe_out.txt?",
            " ❯ 1. Yes",
            "   2. No",
            "",
            " Esc to cancel · Tab to amend",
        ]
    )
    assert classify(screen) is PaneScreen.APPROVAL


def test_glyph_in_dialog_body_does_not_truncate_region() -> None:
    # Regression: a ❯ rendered *inside* the dialog (a diff-preview row, a command,
    # an option label quoting the glyph) must not be read as a composer prompt.
    # Treating a mid-line ❯ as a region boundary would slice the dialog between
    # its question and footer, dropping a real approval to OTHER — a false
    # negative that would let a send bulldoze a live prompt.
    # The glyph is injected *below* the option rows so it would be the bottom-most
    # ❯ under a naive "any ❯ is the composer" rule, slicing off the question above
    # — the test fails without the leading-prompt anchor.
    screen = _load("approval_write.txt").replace(
        "   3. No",
        '   3. No\n   1 print("❯ prompt")',
    )
    assert classify(screen) is PaneScreen.APPROVAL
    assert shows_blocking_dialog(screen) is True
    dialog = parse_approval(screen)
    assert (
        dialog is not None and dialog.question == "Do you want to create probe_out.txt?"
    )


def test_queued_messages_below_footer_do_not_mask_dialog() -> None:
    # Captured live (Claude Code 2.1.x): a human who sends a follow-up while the
    # turn is still generating has it queued and rendered as a leading-❯ line below
    # the live dialog's footer. The region selector must skip that trailing run
    # (any depth) rather than slice the pane to it, or the dialog above is dropped
    # and classify returns OTHER — the session hangs on an unanswerable prompt.
    one = _load("question_with_one_queued.txt")
    two = _load("question_with_two_queued.txt")
    assert "❯ QMSG-ONE" in one
    assert "❯ QMSG-ONE" in two and "❯ QMSG-TWO" in two
    assert classify(one) is PaneScreen.QUESTION
    assert classify(two) is PaneScreen.QUESTION
    assert shows_blocking_dialog(one) is True
    assert shows_blocking_dialog(two) is True


def test_approval_with_queued_still_parses() -> None:
    # A tool-approval dialog with queued messages beneath its footer must both
    # classify as APPROVAL and parse the live tool/target/options — the tailer
    # surfaces the card and the transport still refuses to send into it.
    dialog = parse_approval(_load("approval_with_queued.txt"))
    assert dialog is not None
    assert dialog.tool_name == "Write"
    assert dialog.target == "probe.txt"
    assert dialog.question == "Do you want to create probe.txt?"
    assert [o.number for o in dialog.options] == [1, 2, 3]
    assert _yes_and_no(dialog) == (1, 3)


def test_freetext_answer_field_below_footer_classifies() -> None:
    # The AskUserQuestion "Type something" option opens a free-text ❯ field that
    # renders below the footer exactly like a single queued message (the N=1 case).
    # It must not be read as the live composer.
    screen = "\n".join(
        [
            " ☐ Fav color",
            "What is your favorite color?",
            "❯ 1. Red",
            "  2. Green",
            "  3. Blue",
            "  4. Type something.",
            "Enter to select · ↑/↓ to navigate · Esc to cancel",
            "",
            "  ❯ ",
        ]
    )
    assert classify(screen) is PaneScreen.QUESTION
    assert shows_blocking_dialog(screen) is True


def test_queued_messages_with_no_dialog_do_not_classify() -> None:
    # The no-dialog counterpart: queued messages sit in the transcript flow above
    # the *true* composer (the "Press up to edit queued messages" ghost),
    # whose status footer is present below it. No dialog footer rests under the
    # trailing run, so the region bounds at the true composer and stays OTHER.
    screen = "\n".join(
        [
            "❯ QMSG-ONE queued during the turn",
            "",
            "❯ QMSG-TWO queued during the turn",
            "────────────────────────────",
            "❯ Press up to edit queued messages",
            "────────────────────────────",
            "  ⏸ manual mode on · esc to interrupt · ← for agents",
        ]
    )
    assert classify(screen) is PaneScreen.OTHER
    assert shows_blocking_dialog(screen) is False


def test_quoted_footer_directly_above_composer_does_not_mask_it() -> None:
    # FR4 guard under the new run-aware skip: a dialog footer quoted in transcript,
    # directly above a live composer holding a typed reply (its status footer
    # below), must not be read as a live dialog. The composer does not rest on the
    # quoted footer — a rule line and the status footer sit between — so the skip
    # never fires and the region bounds at the composer.
    screen = "\n".join(
        [
            "● As I said the footer reads Esc to cancel · Tab to amend",
            "────────────────────────────",
            "❯ yes, go ahead and implement it",
            "────────────────────────────",
            "  ⏸ manual mode on · ? for shortcuts · ← for agents",
        ]
    )
    assert classify(screen) is PaneScreen.OTHER
    assert shows_blocking_dialog(screen) is False


@pytest.mark.parametrize(
    "fixture, offset",
    [
        ("trust_dialog.txt", 0),
        ("trust_dialog_2_1_331.txt", 1),
        ("trust_dialog_2_1_331_trust_selected.txt", 0),
        ("trust_dialog_2_1_345.txt", 1),
        ("trust_dialog_narrow_2_1_345.txt", 1),
        ("ready.txt", None),
    ],
)
def test_trust_option_offset(fixture: str, offset: int | None) -> None:
    assert trust_option_offset(_load(fixture)) == offset


def test_composer_is_empty_for_bare_prompt() -> None:
    # After a real submit the composer clears to a bare ``❯`` above the footer.
    screen = "\n".join(
        [
            "● Done",
            "────────────────────────────",
            "❯ ",
            "────────────────────────────",
            "  ⏸ plan mode on (shift+tab to cycle)",
        ]
    )
    assert composer_is_empty(screen) is True


def test_composer_not_empty_while_message_pending() -> None:
    # The pasted message (incl. an image chip) sits on the last ``❯`` line; a
    # prior submitted turn echoes above with the same glyph and must be ignored.
    screen = "\n".join(
        [
            "❯ earlier submitted message",
            "────────────────────────────",
            "❯ [Image #1]Describe the image.",
            "  Attached files:",
            "  - /tmp/x.png",
            "────────────────────────────",
            "  ⏸ plan mode on (shift+tab to cycle)",
        ]
    )
    assert composer_is_empty(screen) is False


def test_composer_is_empty_tolerates_ansi_and_nbsp() -> None:
    # capture-pane -e carries colour codes, and the prompt is padded with a
    # non-breaking space; both must be normalized before the emptiness check.
    screen = "\x1b[2m❯\xa0\x1b[0m   "
    assert composer_is_empty(screen) is True


def test_composer_is_empty_when_no_prompt_found() -> None:
    # No locatable composer → the pane is booting or dead, so nothing has been
    # submitted; report not-empty so the confirm loop keeps retrying.
    assert composer_is_empty("just some text\nno prompt here") is False


def test_composer_is_empty_for_idle_placeholder() -> None:
    # An idle composer renders ghost placeholder text after the prompt
    # (e.g. ``❯ Try "fix typecheck errors"``); it is empty for submit-confirm
    # purposes, so the confirm loop must not keep firing Enter at it.
    assert composer_is_empty(_load("ready.txt")) is True


_PENDING_MESSAGE = "\n".join(
    [
        "❯ earlier submitted message",
        _RULE,
        "❯ Write the numbers 1 to 30.",
        _RULE,
        "  ⏸ manual mode on · ? for shortcuts",
    ]
)
_PROMPT_ECHO = "❯ Run this exact shell command and report the output."
_STATUS_PANEL = "\n".join(
    [
        _PROMPT_ECHO,
        "● Done.",
        "▔" * 40,
        "  Settings  Status   Config   Usage   Stats",
        "  Version:           2.1.331",
        "  ←/→ to switch · Esc to close",
    ]
)
_SHELL_MODE = "\n".join(
    [_PROMPT_ECHO, "● Done.", _RULE, "! ", _RULE, "  ! for shell mode"]
)


# A box left over above a panel that has taken its place.
_LEFTOVER_BOX = "\n".join(
    [_RULE, "❯ an earlier draft", _RULE, "● Done.", _RULE, "  Usage"]
)


def test_a_composer_in_shell_mode_is_not_empty() -> None:
    assert not composer_is_empty(_SHELL_MODE)


def test_composer_holds_input_for_unsent_message() -> None:
    assert composer_holds_input(_PENDING_MESSAGE) is True


def test_composer_holds_wrapped_input() -> None:
    screen = "\n".join([_RULE, "❯ ", "  second line of a typed message", _RULE])
    assert composer_holds_input(screen) is True


@pytest.mark.parametrize(
    "screen",
    [
        _load("ready.txt"),
        "\n".join([_RULE, "❯ ", _RULE]),
        "loading Claude...\nno prompt yet",
        _load("approval_with_queued.txt"),
        _load("trust_dialog.txt"),
        _load("question_dialog.txt"),
        _STATUS_PANEL,
        _SHELL_MODE,
        _LEFTOVER_BOX,
    ],
    ids=[
        "placeholder",
        "bare-prompt",
        "booting",
        "approval",
        "trust",
        "question",
        "status-panel",
        "shell-mode",
        "leftover-box",
    ],
)
def test_composer_holds_no_input_enter_would_submit(screen: str) -> None:
    assert composer_holds_input(screen) is False


def test_composer_ready_when_prompt_drawn() -> None:
    # The composer prompt is present once the TUI has booted.
    assert composer_ready("❯ ") is True
    assert composer_ready(_load("ready.txt")) is True


def test_composer_not_ready_while_booting() -> None:
    # A freshly relaunched pane has no prompt yet; the transport must wait
    # rather than paste into the boot screen.
    assert composer_ready("loading Claude...\nno prompt yet") is False


_COMMAND_WRAPPED = (
    "touch probe_wrapped_alpha_beta_gamma_delta_epsilon_zeta_eta_theta_iota_kappa.txt"
    ' && echo "this is a long probe line\nthat must wrap in the dialog box because it'
    " keeps going and going and going past one hundred and twenty columns for\n"
    'sure"'
)


@pytest.mark.parametrize(
    "fixture, heading, agent, tool, target",
    [
        (
            "approval_bash_wrapped_boxed.txt",
            "Bash command",
            None,
            "Bash",
            _COMMAND_WRAPPED,
        ),
        (
            "approval_subagent_bash_decoy.txt",
            "Bash command",
            "general-purpose",
            "Bash",
            "mkdir -p sub_probe_dir_xyz && echo from-subagent",
        ),
        ("approval_overwrite.txt", "Overwrite file", None, "Write", "notes.txt"),
        ("approval_edit.txt", "Edit file", None, "Edit", "notes.txt"),
        (
            "approval_read_wrapped.txt",
            "Read file",
            None,
            "Read",
            "/tmp/probe/outside/a_folder_name_long_enough_to_force_the_read_dialog_to_"
            "hard_wrap_the_path_midway_through_it-here/readme_outside.txt",
        ),
        (
            "approval_notebook.txt",
            "Edit notebook",
            None,
            "NotebookEdit",
            "/tmp/probe/repo/a_notebook_folder_name_that_is_long_enough_to_wrap_the_"
            "path_across_two_dialog_lines_for_the_test/nb.ipynb",
        ),
        ("approval_fetch_subagent.txt", "Fetch", "web-fetch", "WebFetch", None),
        ("approval_websearch.txt", "Tool use", None, "WebSearch", None),
        ("approval_agent.txt", "Tool use", None, "Agent", None),
        ("approval_mcp.txt", "Tool use", None, None, None),
        (
            "approval_skill.txt",
            'Use skill "probe-skill"?',
            None,
            "Skill",
            "probe-skill",
        ),
    ],
)
def test_parse_dialog_heading_and_pane_reading(
    fixture: str, heading: str, agent: str | None, tool: str | None, target: str | None
) -> None:
    screen = _load(fixture)
    assert classify(screen) is PaneScreen.APPROVAL
    assert shows_blocking_dialog(screen)
    assert not composer_drawn(screen)
    dialog = parse_approval(screen)
    assert dialog is not None
    assert (dialog.heading, dialog.agent, dialog.tool_name) == (heading, agent, tool)
    if target is not None:
        assert dialog.target == target
    # The bar marking wrapped lines is the box's, not the call's.
    assert "│" not in (dialog.target or "")
    assert _yes_and_no(dialog)[0] == 1


def test_pane_reading_never_names_a_call_above_the_dialog() -> None:
    screen = _load("approval_subagent_bash_decoy.txt").replace(
        " mkdir -p sub_probe_dir_xyz && echo from-subagent\n", ""
    )
    dialog = parse_approval(screen)
    assert dialog is not None
    assert "sleep 60" not in (dialog.target or "")


@pytest.mark.parametrize(
    "quoted",
    ["ready to execute. Would you like to proceed?", "Enter to select · Esc to cancel"],
)
def test_a_fetch_prompt_quoting_another_dialog_stays_a_fetch(quoted: str) -> None:
    screen = _load("approval_fetch_subagent.txt").replace(" title text.", f" {quoted}")
    assert quoted in screen
    assert classify(screen) is PaneScreen.APPROVAL


def test_footerless_fetch_dialog_is_an_approval() -> None:
    screen = _load("approval_fetch_subagent.txt")
    assert "Esc to cancel" not in screen
    dialog = parse_approval(screen)
    assert dialog is not None
    assert dialog.question == "Do you want to allow Claude to fetch this content?"
    assert _yes_and_no(dialog) == (1, 3)


def test_identity_ignores_the_highlight_but_not_the_spacing() -> None:
    screen = _load("approval_bash_wrapped_boxed.txt")
    original = parse_approval(screen)
    moved = parse_approval(
        screen.replace(" ❯ 1. Yes", "   1. Yes").replace("   4. No", " ❯ 4. No")
    )
    spaced = parse_approval(screen.replace("alpha_beta", "alpha _beta"))
    assert original is not None and moved is not None and spaced is not None
    assert original.identity == moved.identity
    assert original.identity != spaced.identity


_SUBAGENT_HEADING = " Bash command · from the general-purpose agent"


def _with_heading(heading: str) -> ApprovalDialog:
    screen = _load("approval_subagent_bash_decoy.txt")
    assert _SUBAGENT_HEADING in screen
    dialog = parse_approval(screen.replace(_SUBAGENT_HEADING, heading))
    assert dialog is not None
    return dialog


@pytest.mark.parametrize(
    "wrapped",
    [
        " Bash command · from the general-purpose\n              agent",
        " Bash command · from the\n              general-purpose agent",
        " Bash command ·\n              from the general-purpose\n              agent",
    ],
)
def test_a_suffix_wrapped_in_its_column_is_rejoined(wrapped: str) -> None:
    dialog = _with_heading(wrapped)
    assert (dialog.heading, dialog.agent, dialog.matchable) == (
        "Bash command",
        "general-purpose",
        True,
    )


@pytest.mark.parametrize(
    "heading",
    [
        # Cut short.
        " Bash command · from the",
        # The title wraps in its own column on a narrow pane.
        " Bash       · from the general-purpose\n command    agent",
        " Bash     · from the\n command  general-purpose\n          agent",
        # A suffix on its own line is no known layout.
        " Bash command\n · from the general-purpose agent",
    ],
)
def test_an_unreadable_heading_is_not_matchable(heading: str) -> None:
    assert not _with_heading(heading).matchable


@pytest.mark.parametrize(
    ("fixture", "text", "heading"),
    [
        ("approval_bash_boxed.txt", " Create probe dir\n", "Bash command"),
        (
            "approval_websearch.txt",
            "search the web for: tmux capture-pane docs\n",
            "Tool use",
        ),
    ],
)
def test_text_below_a_heading_names_no_subagent(
    fixture: str, text: str, heading: str
) -> None:
    screen = _load(fixture)
    assert text in screen
    forged = f"{text.rstrip()} · from the general-purpose agent\n"
    dialog = parse_approval(screen.replace(text, forged))
    assert dialog is not None
    assert (dialog.heading, dialog.agent, dialog.matchable) == (heading, None, True)


def test_stale_composer_above_a_popup_is_not_a_composer() -> None:
    rule = "─" * 60
    screen = f"{rule}\n❯ \n{rule}\n\n{rule}\n Pick one\n\n ❯ 1. This\n   2. That\n"
    assert not composer_drawn(screen)
    assert shows_blocking_dialog(screen)


def test_queued_message_under_the_fetch_dialog_keeps_it_live() -> None:
    screen = _load("approval_fetch_subagent.txt") + "\n  ❯ queued message\n"
    assert classify(screen) is PaneScreen.APPROVAL


@pytest.mark.parametrize(
    "fixture, drawn",
    [
        ("ready.txt", True),
        ("slash_menu.txt", True),
        ("composer_quotes_dialog.txt", True),
        ("approval_quoted_in_transcript.txt", True),
        ("approval_write.txt", False),
        ("approval_with_queued.txt", False),
        ("plan_approval.txt", False),
        ("question_dialog.txt", False),
        ("trust_dialog.txt", False),
        ("model_selector.txt", False),
        ("effort_popup.txt", False),
        *((name, False) for name, _ in _POPUPS_2_1_345),
    ],
)
def test_composer_drawn(fixture: str, drawn: bool) -> None:
    assert composer_drawn(_load(fixture)) is drawn


def test_composer_border_may_carry_a_label() -> None:
    rule = "─" * 40
    assert composer_drawn(f"● done\n\n{rule} my-session ──\n❯ \n{rule}\n  hints")
    assert composer_drawn(f"{rule}\n! ls\n{rule}\n  ! for shell mode")


@pytest.mark.parametrize(
    "popup",
    [
        " What do you want to do?\n\n ❯ 1. Stop and wait\n   2. Switch plan\n",
        " Resume from summary?\n\n ❯ Resume from summary\n   Start over\n\n"
        " Enter to confirm · Esc to cancel\n",
    ],
)
def test_unrecognized_popup_blocks_typing(popup: str) -> None:
    screen = "❯ earlier prompt\n\n● Done.\n\n" + "─" * 100 + "\n" + popup
    assert classify(screen) is PaneScreen.OTHER
    assert shows_blocking_dialog(screen)


def test_booting_pane_is_neither_ready_nor_blocked() -> None:
    screen = "\n  Claude Code is starting…\n"
    assert not composer_drawn(screen)
    assert not shows_blocking_dialog(screen)


@pytest.mark.parametrize(
    "footer, path",
    [
        (
            " ctrl+g to edit in Vim · ~/.claude-work/plans/a-b.md",
            "~/.claude-work/plans/a-b.md",
        ),
        (
            " ctrl+g to edit in Vim · /home/u/.claude/plans/a-very-long-na\n me.md",
            "/home/u/.claude/plans/a-very-long-name.md",
        ),
        (" ~/.claude/plans/no-editor.md", "~/.claude/plans/no-editor.md"),
        (" ctrl+g to edit in Vim", None),
    ],
)
def test_plan_path_is_read_from_the_footer(footer: str, path: str | None) -> None:
    screen = _load("plan_approval_file_footer.txt")
    lines = screen.rstrip("\n").split("\n")
    start = next(i for i, line in enumerate(lines) if "/plans/" in line)
    dialog = parse_plan_dialog("\n".join([*lines[:start], footer]))
    assert dialog is not None
    assert dialog.plan_path == path


@pytest.mark.parametrize("fixture", ["composer_labelled.txt", "composer_shell.txt"])
def test_a_labelled_or_shell_composer_holds_its_input(fixture: str) -> None:
    screen = _load(fixture)
    assert composer_drawn(screen)
    assert composer_holds_input(screen)
    assert not shows_blocking_dialog(screen)


def test_a_typed_numbered_line_is_input_not_an_option() -> None:
    screen = _load("composer_labelled.txt").replace("plain draft", "1. numbered draft")
    assert composer_drawn(screen)
    assert composer_holds_input(screen)


@pytest.mark.parametrize(
    ("fixture", "agent", "matchable"),
    [
        ("approval_bash_subagent_narrow.txt", "general-purpose", True),
        ("approval_bash_subagent_title_wrapped.txt", None, False),
    ],
)
def test_captured_narrow_subagent_headings(
    fixture: str, agent: str | None, matchable: bool
) -> None:
    dialog = parse_approval(_load(fixture))
    assert dialog is not None
    assert (dialog.agent, dialog.matchable) == (agent, matchable)


# Captured from Claude Code 2.1.332 with input taller than the box, at 120 and 44
# columns: rows hidden above the visible ones, below them, or both.
_OVERFLOWED = {
    "composer_overflow_above_wide.txt": ("↑ 181 more", ""),
    "composer_overflow_below_wide.txt": ("", "↓ 181 more"),
    "composer_overflow_both_wide.txt": ("↑ 90 more", "↓ 91 more"),
    "composer_overflow_above_narrow.txt": ("↑ 191 more", ""),
    "composer_overflow_below_narrow.txt": ("", "↓ 191 more"),
    "composer_overflow_both_narrow.txt": ("↑ 95 more", "↓ 96 more"),
    "composer_overflow_labelled.txt": ("↑ 181 more", ""),
    "composer_overflow_shell.txt": ("↑ 20 more", ""),
    "composer_overflow_one_line.txt": ("↑ 80 more", ""),
    # The typed text quotes composer frames and approval, question and plan
    # dialogs.
    "composer_overflow_quoting.txt": ("↑ 63 more", ""),
}


@pytest.mark.parametrize("fixture", _OVERFLOWED)
def test_an_overflowed_composer_is_drawn_and_holds_input(fixture: str) -> None:
    screen = _load(fixture)

    assert composer_drawn(screen)
    assert composer_holds_input(screen)
    assert not composer_is_empty(screen)
    typed = composer_input(screen)
    assert typed is not None
    assert typed.hidden == _OVERFLOWED[fixture]
    assert typed.shell is (fixture == "composer_overflow_shell.txt")
    assert not typed.clear


@pytest.mark.parametrize("fixture", _OVERFLOWED)
def test_an_overflowed_composer_scopes_dialog_reading_below_it(fixture: str) -> None:
    lines = _load(fixture).splitlines()
    top, bottom = [
        index for index, line in enumerate(lines) if strip_ansi(line).startswith("─")
    ][-2:]
    dialog = _load("approval_mcp.txt").splitlines()

    # A dialog quoted in the typed text is no live dialog.
    typed = [f"  {row}" for row in dialog]
    quoting = "\n".join([*lines[:bottom], *typed, *lines[bottom:]])
    assert composer_drawn(quoting)
    assert classify(quoting) is PaneScreen.OTHER
    assert not shows_blocking_dialog(quoting)
    # One that takes the box's place is read.
    live = "\n".join([*lines[:top], *dialog])
    assert classify(live) is PaneScreen.APPROVAL


_RULE_120 = "─" * 120


@pytest.mark.parametrize(
    "screen",
    [
        # Typed or transcript text is indented, so its rules are no border.
        f"  ─── ↑ 3 more {'─' * 40}\n  row\n  {'─' * 40}\n",
        # A dialog's rule has indented rows below it, but counts nothing hidden.
        f"{_RULE_120}\n   Bash command\n     rm -rf build\n{_RULE_120}\n",
        # A session named like the count sits at the rule's right end.
        f"{'─' * 100} ↑ 3 more ─\n  indented\n{_RULE_120}\n",
    ],
    ids=["typed-rule", "dialog-rule", "right-label"],
)
def test_only_the_hidden_row_count_frames_a_composer_without_a_prompt(
    screen: str,
) -> None:
    assert not composer_drawn(screen)


def test_a_right_label_like_the_count_leaves_a_prompted_composer_empty() -> None:
    screen = f"{'─' * 100} ↑ 3 more ─\n❯ \n{_RULE_120}\n  hints"

    assert composer_is_empty(screen)
    assert not composer_holds_input(screen)


def test_an_overflow_of_blank_rows_is_input() -> None:
    screen = f"─── ↑ 40 more {'─' * 100}\n\n\n{_RULE_120}\n  hints"

    assert composer_holds_input(screen)
    assert not composer_is_empty(screen)


def test_a_bare_prompt_quoted_in_an_overflowed_message_is_not_empty() -> None:
    screen = f"─── ↑ 4 more {'─' * 100}\n  ❯\n{_RULE_120}\n  hints"

    assert not composer_is_empty(screen)


_QUEUED_HINT = "Press up to edit queued messages"


@pytest.mark.parametrize(
    "fixture, hint",
    [
        ("composer_queued_placeholder.txt", _QUEUED_HINT),
        # The cursor is drawn over the ghost text's first letter.
        ("composer_queued_placeholder_cursor.txt", _QUEUED_HINT),
        # The light themes draw their hints grey.
        ("composer_light_queued.txt", _QUEUED_HINT),
        ("composer_light_ansi_queued.txt", _QUEUED_HINT),
        ("composer_light_idle.txt", 'Try "fix lint errors"'),
        ("composer_light_ansi_idle.txt", 'Try "fix lint errors"'),
        # A suggested next prompt, which Enter does not submit.
        ("composer_light_suggestion.txt", "run it"),
        # A dim suggested prompt.
        ("approval_quoted_in_transcript.txt", "implement the fix"),
    ],
)
def test_ghost_text_leaves_the_composer_empty(fixture: str, hint: str) -> None:
    screen = _load(fixture)

    assert hint in strip_ansi(screen)
    assert composer_is_empty(screen)
    assert not composer_holds_input(screen)
    assert _typed(fixture).clear


@pytest.mark.parametrize(
    "fixture, rows",
    [
        ("composer_light_typed.txt", ("then say done",)),
        ("composer_light_ansi_typed.txt", ("then say done",)),
        # The prompt is dim here, so it is not told from the text by its style.
        ("composer_dark_ansi_typed.txt", ("then say done",)),
        # The hint of the command's arguments follows it in grey.
        ("composer_light_argument_hint.txt", ("/compact",)),
    ],
)
def test_typed_text_is_read_whole(fixture: str, rows: tuple[str, ...]) -> None:
    screen = _load(fixture)

    assert _typed(fixture).rows == rows
    assert not composer_is_empty(screen)
    assert composer_holds_input(screen)


@pytest.mark.parametrize(
    "hint", [_QUEUED_HINT, f"{_QUEUED_HINT}, Enter to send them now"]
)
@pytest.mark.parametrize(
    "restyle",
    [
        strip_ansi,
        # A theme that draws the hint in a hue.
        lambda screen: screen.replace("\x1b[38;5;240m❯", "\x1b[38;5;63m❯"),
    ],
    ids=["no-escapes", "coloured"],
)
def test_the_queued_hint_is_known_by_its_words(
    restyle: Callable[[str], str], hint: str
) -> None:
    screen = restyle(_load("composer_light_queued.txt")).replace(_QUEUED_HINT, hint)

    assert composer_is_empty(screen)
    assert not composer_holds_input(screen)
    assert (typed := composer_input(screen)) is not None and typed.clear


def test_a_prompt_without_a_frame_is_read_by_its_words() -> None:
    lines = _load("composer_light_queued.txt").splitlines()
    # A sent message's echo, grey like the hint below it.
    echo = lines[0]
    prompt = next(line for line in lines if _QUEUED_HINT in line)

    assert not composer_is_empty(echo)
    assert composer_is_empty(f"{echo}\n{prompt}")


@pytest.mark.parametrize(
    "message", [f"{_QUEUED_HINT} now", 'Try "fix lint errors" and report']
)
def test_a_typed_message_that_starts_like_a_hint_is_input(message: str) -> None:
    screen = _load("composer_light_typed.txt").replace("then say done", message)

    assert not composer_is_empty(screen)
    assert composer_holds_input(screen)
    assert (typed := composer_input(screen)) is not None
    assert typed.rows == (message,)


def _typed(fixture: str) -> ComposerInput:
    typed = composer_input(_load(fixture))
    assert typed is not None
    return typed


_PROBE_MESSAGE = "\n".join(f"Line {n}: probe filler text" for n in range(1, 201))


@pytest.mark.parametrize(
    "fixture, text, stranded, held",
    [
        # Any visible piece of a message left there counts.
        ("composer_labelled.txt", "plain draft", True, True),
        ("composer_labelled.txt", "plain draft", False, True),
        ("composer_labelled.txt", "some other message", True, False),
        # A short message counts when the box holds all of it.
        ("composer_labelled.txt", "plain", True, True),
        # With no send on record, a short overlap is chance.
        ("composer_labelled.txt", "a plain draft of mine", False, False),
        # Hidden rows may hold what the visible ones do not show.
        ("composer_overflow_above_wide.txt", "something else", True, True),
        ("composer_overflow_above_wide.txt", "something else", False, False),
        ("composer_overflow_above_wide.txt", _PROBE_MESSAGE, False, True),
        # An image path shows as a chip.
        ("composer_image_chip.txt", "describe it /rev @re/tmp/red.png", True, True),
        ("composer_queued_placeholder.txt", "anything at all", True, False),
        # Control characters never reach the box.
        ("composer_labelled.txt", "plain\x1b draft", False, True),
        # A typed leading "!" is drawn as the prompt.
        ("composer_shell.txt", "!echo shell-mode", False, True),
    ],
)
def test_whether_the_composer_holds_a_message(
    fixture: str, text: str, stranded: bool, held: bool
) -> None:
    typed = _typed(fixture)
    holds = typed.holds_stranded if stranded else typed.holds_message

    assert holds(text) is held


_LONG_LINE = "this message is certainly long enough to be recognised whole"


@pytest.mark.parametrize(
    "rows, text, stranded, held",
    [
        # A long enough piece of a message left there, among other input.
        (
            ("the first line left behind", "typed since"),
            "the first line left behind, and more",
            True,
            True,
        ),
        # A short piece among other input is chance.
        (("go on", "typed since"), "go on with the rest", True, False),
        # A long message the box holds whole, with more after it.
        ((_LONG_LINE, "typed since"), _LONG_LINE, False, True),
        (("fix it", "typed since"), "fix it", False, False),
        # A short message split by a chip.
        (("see [Image #1] ok", ""), "see /tmp/a.png ok", True, True),
    ],
)
def test_a_message_among_other_input(
    rows: tuple[str, str], text: str, stranded: bool, held: bool
) -> None:
    box = [f"❯ {rows[0]}", *(f"  {row}" for row in rows[1:])]
    typed = composer_input("\n".join([_RULE_120, *box, _RULE_120, "  hints"]))
    assert typed is not None
    holds = typed.holds_stranded if stranded else typed.holds_message

    assert holds(text) is held


def test_a_chip_alone_may_be_the_message_left_there() -> None:
    box = [_RULE_120, "❯ [Image #1]", _RULE_120, "  hints"]
    typed = composer_input("\n".join(box))
    assert typed is not None

    assert not typed.clear
    assert typed.holds_stranded("/tmp/red.png")
    assert not typed.holds_message("/tmp/red.png")


# ── Hint case and order ──


def _lowercased_hints(screen: str) -> str:
    return re.sub(
        r"esc to cancel|enter to (?:select|confirm|continue|set as default)"
        r"|tab to amend|space to toggle",
        lambda hint: hint.group().lower(),
        screen,
        flags=re.IGNORECASE,
    )


@pytest.mark.parametrize(
    "fixture",
    sorted(
        path.name
        for path in FIXTURES.glob("*.txt")
        if _lowercased_hints(path.read_text()) != path.read_text()
    ),
)
def test_hint_case_does_not_change_what_a_screen_is(fixture: str) -> None:
    screen = _load(fixture)
    lowered = _lowercased_hints(screen)
    assert classify(lowered) is classify(screen)
    assert shows_blocking_dialog(lowered) is shows_blocking_dialog(screen)
    assert composer_drawn(lowered) is composer_drawn(screen)
    assert trust_option_offset(lowered) == trust_option_offset(screen)
    if (approval := parse_approval(screen)) is not None:
        assert (lowered_approval := parse_approval(lowered)) is not None
        assert lowered_approval.identity == approval.identity
        assert lowered_approval.options == approval.options


_APPROVAL_FOOTER = "Esc to cancel · Tab to amend"


@pytest.mark.parametrize(
    "fixture",
    sorted(
        path.name
        for path in FIXTURES.glob("*.txt")
        if _APPROVAL_FOOTER in path.read_text()
    ),
)
def test_approval_footer_order_does_not_matter(fixture: str) -> None:
    screen = _load(fixture)
    swapped = screen.replace(_APPROVAL_FOOTER, "tab to amend · esc to cancel")
    assert swapped != screen
    assert classify(swapped) is classify(screen)
    assert shows_blocking_dialog(swapped) is shows_blocking_dialog(screen)
    if (approval := parse_approval(screen)) is not None:
        assert (reordered := parse_approval(swapped)) is not None
        assert reordered.identity == approval.identity
        assert reordered.options == approval.options


def test_numbered_queued_messages_below_the_footer_are_no_options() -> None:
    screen = _load("approval_with_queued.txt")
    queued = [
        line for line in screen.splitlines() if line.lstrip().startswith("❯ QMSG")
    ]
    assert queued
    numbered = screen
    for number, line in enumerate(queued, 1):
        numbered = numbered.replace(line, f"  ❯ {number}. fix the typo")
    assert numbered != screen
    assert classify(numbered) is PaneScreen.APPROVAL
    assert (dialog := parse_approval(numbered)) is not None
    assert [option.number for option in dialog.options] == [1, 2, 3]


# ── Claude Code 2.1.345 ──


@pytest.mark.parametrize("fixture, tool, target, decline", APPROVALS_2_1_345)
def test_parse_approval_2_1_345(
    fixture: str, tool: str, target: str | None, decline: int
) -> None:
    dialog = parse_approval(_load(fixture))
    assert dialog is not None
    assert dialog.tool_name == tool
    assert dialog.matchable is True
    if target is not None:
        assert dialog.target == target
    # The plain "Yes" and the last row, "No": never a row that widens what is
    # allowed ("always allow", "switch to auto mode").
    assert _yes_and_no(dialog) == (1, decline)
    assert dialog.options[0].label == "Yes"
    assert [option.number for option in dialog.options] == list(range(1, decline + 1))


def test_bash_approval_2_1_345_lists_the_options_the_replies_skip() -> None:
    dialog = parse_approval(_load("approval_bash_2_1_345.txt"))
    assert dialog is not None
    assert [option.label for option in dialog.options][1:3] == [
        "Yes, and always allow access to /tmp/probe/repo from this project",
        "Yes, and switch to auto mode · auto mode handles these prompts for you",
    ]


def test_fetch_approval_2_1_345_reads_its_subagent_past_the_report_hint() -> None:
    # The heading line ends with a right-aligned "ctrl+x r to report unwanted
    # prompt".
    dialog = parse_approval(_load("approval_fetch_subagent_2_1_345.txt"))
    assert dialog is not None
    assert (dialog.heading, dialog.agent) == ("Fetch", "web-fetch")


def test_approval_at_the_narrowest_width_is_read_by_its_structure() -> None:
    # The footer reads "tab to am… · esc to cancel".
    assert classify(_load("approval_bash_narrowest_2_1_345.txt")) is PaneScreen.APPROVAL


def test_approval_queued_messages_are_drawn_above_the_dialog() -> None:
    screen = _load("approval_with_queued_2_1_345.txt")
    assert screen.index("❯ queued message two") < screen.index(" Bash command")
    dialog = parse_approval(screen)
    assert dialog is not None
    assert dialog.heading == "Bash command"
    assert dialog.header[0].strip() == "Create directory qd2 under probe work folder"


def test_quoted_popup_text_above_the_composer_is_no_popup_2_1_345() -> None:
    bar = "─" * 80
    quoted = "\n".join(
        [
            "  I saw this footer: tab to amend · esc to cancel",
            "  and this one: ↑/↓ to navigate · enter to select · esc to cancel",
            "  Do you want to proceed?",
            f"  {_AUTO_MODE_TITLE}",
            "  Would you like to proceed?",
            "",
            bar,
            "❯ ",
            bar,
            "  ⏸ manual mode on · ? for shortcuts",
        ]
    )
    assert classify(quoted) is PaneScreen.OTHER
    assert shows_blocking_dialog(quoted) is False


def _quoting_above_the_popup(screen: str, border: str, *quoted: str) -> str:
    """``screen`` with transcript lines above its popup's top border."""
    lines = screen.splitlines()
    top = next(i for i, line in enumerate(lines) if line.startswith(border))
    return "\n".join([*lines[:top], *quoted, *lines[top:]]) + "\n"


@pytest.mark.parametrize(
    "fixture, border, expected",
    [
        ("question_single_2_1_345.txt", "─" * 20, PaneScreen.QUESTION),
        ("question_multi_2_1_345.txt", "─" * 20, PaneScreen.QUESTION),
        ("effort_popup_2_1_345.txt", "─" * 20, PaneScreen.EFFORT_POPUP),
        ("plan_approval_2_1_345.txt", "▔", PaneScreen.PLAN),
    ],
)
@pytest.mark.parametrize(
    "quoted",
    [
        ["  Do you want to proceed?", "  tab to amend · esc to cancel"],
        ["  tab to amend · esc to cancel", "  Do you want to proceed?"],
        ["  Do you want to proceed? tab to amend · esc to cancel"],
        [
            "  Do you want to proceed?",
            "  ❯ 1. Yes",
            "    2. No",
            "  tab to amend · esc to cancel",
        ],
    ],
)
def test_popup_is_read_whatever_the_transcript_above_it_quotes(
    fixture: str, border: str, expected: PaneScreen, quoted: list[str]
) -> None:
    screen = _quoting_above_the_popup(_load(fixture), border, *quoted)
    assert classify(screen) is expected


def test_trust_prompt_2_1_345_with_the_trust_option_selected() -> None:
    screen = (
        _load("trust_dialog_2_1_345.txt")
        .replace("❯ No, exit", "  No, exit")
        .replace("  Yes, I trust this folder", "❯ Yes, I trust this folder")
    )
    assert classify(screen) is PaneScreen.TRUST
    assert trust_option_offset(screen) == 0


@pytest.mark.parametrize(
    "fixture, shown_path",
    [
        (
            "plan_approval_2_1_345.txt",
            "…rite-a-tiny-plan-jolly-lampson-of-00000000-0000-4000-8000-000000000000.md",
        ),
        (
            "plan_approval_middle_elided_2_1_345.txt",
            "~/.c…/make-a-very-short-humble-fern-of-00000000-0000-4000-8000-000000000000.md",
        ),
        (
            "plan_approval_tilde_elided_2_1_345.txt",
            "~…/make-a-very-short-misty-pike-of-00000000-0000-4000-8000-000000000000.md",
        ),
    ],
)
def test_parse_plan_dialog_2_1_345(fixture: str, shown_path: str) -> None:
    dialog = parse_plan_dialog(_load(fixture))
    assert dialog is not None
    assert [(option.number, option.label) for option in dialog.options] == [
        (1, "Yes, and use auto mode"),
        (2, "Yes, manually approve edits"),
        (3, "Tell Claude what to change"),
    ]
    assert dialog.manual_option is not None and dialog.manual_option.number == 2
    assert dialog.auto_option is not None and dialog.auto_option.number == 1
    assert dialog.plan_path == shown_path
    assert dialog.path_elided is True


def test_plan_dialog_with_a_whole_path_is_not_elided() -> None:
    dialog = parse_plan_dialog(_load("plan_approval.txt"))
    assert dialog is not None
    assert dialog.plan_path == "~/.claude/plans/make-a-plan-to-linear-hennessy.md"
    assert dialog.path_elided is False


def test_a_quoted_plan_question_needs_the_hint_under_its_options() -> None:
    # A bare question an agent quoted is no plan dialog.
    assert classify("Would you like to proceed?\n  ❯ 1. Yes\n    2. No") is (
        PaneScreen.OTHER
    )
    assert classify("  Would you like to proceed?\n  esc to cancel") is PaneScreen.OTHER


@pytest.mark.parametrize(
    "question",
    [
        "    Would you like to proceed?",
        "    Claude has written up a plan and is ready to execute. "
        "Would you like to proceed?",
    ],
)
def test_a_quoted_plan_dialog_above_a_popup_is_no_plan(question: str) -> None:
    quoted = "\n".join(
        [
            "❯ what does the plan dialog look like?",
            "",
            "● It reads:",
            "",
            question,
            "    ❯ 1. Yes, and use auto mode",
            "      2. Yes, manually approve edits",
            "      3. Tell Claude what to change",
            "         shift+tab to approve with this feedback",
            "",
        ]
    )
    screen = f"{quoted}\n{_load('question_single_2_1_345.txt')}"
    assert classify(screen) is PaneScreen.QUESTION
    assert parse_plan_dialog(screen) is None


def test_model_selector_2_1_345() -> None:
    options = parse_model_selector(_load("model_selector_2_1_345.txt"))
    assert options is not None
    assert [(option.number, option.selected) for option in options] == [
        (1, False),
        (2, False),
        (3, False),
        (4, False),
        (5, True),
    ]
    assert options[4].label.startswith("Haiku 5.5")


def test_auto_mode_title_above_another_popup_is_no_teaching_popup() -> None:
    screen = "\n".join(
        [
            f"  {_AUTO_MODE_TITLE}",
            "",
            "─" * 80,
            "  Select model",
            "",
            "  ❯ 1. Default",
            "    2. Opus",
            "",
            "  esc to cancel",
        ]
    )
    assert classify(screen) is PaneScreen.MODEL_SELECTOR
    assert classify(screen.replace("Select model", "Something else")) is (
        PaneScreen.OTHER
    )


def test_a_draft_quoting_the_auto_mode_popup_is_no_popup() -> None:
    # The composer's bottom border carries a label while its input overflows.
    screen = "\n".join(
        [
            "● Done.",
            "",
            _RULE,
            "❯ Please add a fixture for this popup:",
            f"  {_AUTO_MODE_TITLE}",
            f"  {_AUTO_MODE_FOOTER}",
            "─── ↓ 12 more " + "─" * 25,
            "  ⏸ manual mode on",
        ]
    )
    assert classify(screen) is PaneScreen.OTHER
    assert shows_blocking_dialog(screen) is False


# Dialogs captured from Claude Code 2.1.358 on panes 28 and 40 columns wide, which
# wrap their questions, footers, paths and option labels.
@pytest.mark.parametrize(
    "fixture, tool",
    [
        ("approval_bash_28cols_2_1_358.txt", "Bash"),
        ("approval_edit_28cols_2_1_358.txt", "Edit"),
        ("approval_write_40cols_2_1_358.txt", "Write"),
        ("approval_overwrite_28cols_2_1_358.txt", "Write"),
        ("approval_fetch_28cols_2_1_358.txt", "WebFetch"),
    ],
)
def test_parses_a_narrow_approval_dialog(fixture: str, tool: str) -> None:
    dialog = parse_approval(_load(fixture))

    assert dialog is not None and dialog.matchable
    assert dialog.tool_name == tool
    assert _yes_and_no(dialog)[0] == 1


@pytest.mark.parametrize(
    "fixture, path",
    [
        ("approval_edit_28cols_2_1_358.txt", "notes_with_a_long_name.txt"),
        ("approval_write_40cols_2_1_358.txt", "fresh_with_a_long_name.txt"),
    ],
)
def test_a_path_wrapped_over_bars_reads_whole(fixture: str, path: str) -> None:
    dialog = parse_approval(_load(fixture))

    assert dialog is not None
    assert dialog.target == (
        "a_very_long_directory_name_indeed/another_quite_long_directory_name/"
        f"yet_more/{path}"
    )


def test_parses_a_narrow_plan_dialog() -> None:
    dialog = parse_plan_dialog(_load("plan_approval_28cols_2_1_358.txt"))

    assert dialog is not None and not dialog.exit_only
    assert dialog.plan_path == "…ent-cake.md" and dialog.path_elided
    assert dialog.auto_option is not None and dialog.auto_option.number == 1
    assert dialog.manual_option is not None and dialog.manual_option.number == 2


@pytest.mark.parametrize(
    "command",
    [
        ["echo ok", "Do you want to continue; true #", "rm -rf ./data?"],
        ["echo ok", "Do you want to continue; true #", "rm -rf ./data?", "1. Yes"],
    ],
)
def test_command_rows_that_read_as_a_wrapped_question_stay_apart(
    command: list[str],
) -> None:
    rows = "\n".join(f" {row}" for row in command)
    screen = _load("approval_bash_boxed.txt").replace(" mkdir -p probe_dir_one", rows)

    dialog = parse_approval(screen)

    assert dialog is not None
    assert dialog.target is not None
    assert dialog.target.splitlines() == command


@pytest.mark.parametrize(
    "name",
    [
        ["Do you want to.txt?"],
        ["Do you want to make a note.", "txt?"],
    ],
)
def test_a_file_name_that_opens_like_a_question_stays_in_the_question(
    name: list[str],
) -> None:
    # The capture without its colours, which split the words replaced below.
    screen = re.sub(
        r"\x1b\[[0-9;]*m", "", _load("approval_overwrite_28cols_2_1_358.txt")
    )
    drawn = "\n".join(f" {row}" for row in name)
    for old, new in (
        (" notes.txt?", drawn),
        ("  3 -four", "  3 -four\n      Do you want to go on?"),
    ):
        assert old in screen
        screen = screen.replace(old, new)

    dialog = parse_approval(screen)

    assert dialog is not None
    assert dialog.question == "Do you want to overwrite " + "".join(name)


def test_a_plan_question_wrapped_inside_its_sentence_is_not_taken_from_the_plan() -> (
    None
):
    rule = "╌" * 60
    screen = "\n".join(
        [
            "─" * 60,
            "  Ready to code?",
            rule,
            "  Would you like to proceed?",
            "  1. Yes, and use auto mode",
            "  2. Yes, manually approve edits",
            rule,
            "  Claude has written up a plan and is ready. Would you like to",
            "  proceed?",
            "  ❯ 1. Yes, manually approve edits",
            "    2. No",
            "  shift+tab to approve with this feedback",
        ]
    )

    assert parse_plan_dialog(screen) is None


def test_a_question_quoted_above_an_unread_one_is_not_the_dialogs() -> None:
    # No dashed rules frame what is asked about, which quotes a whole dialog.
    screen = "\n".join(
        [
            "─" * 60,
            " Bash command",
            "     Do you want to proceed?",
            "     ❯ 1. Yes",
            "       2. No",
            " Do you want to",
            " run ok?",
            " now?",
            " ❯ 1. Yes",
            "   2. No",
            " Esc to cancel · Tab to amend",
        ]
    )

    assert parse_approval(screen) is None


def test_labels_wrapped_to_a_word_still_tell_the_plan_options_apart() -> None:
    screen = "\n".join(
        [
            "   Would you like to",
            "   proceed?",
            "",
            "   ❯ 1. Yes,",
            "        and use",
            "        auto",
            "        mode",
            "     2. Yes,",
            "        manually",
            "        approve",
            "     3. Tell Claude",
            "        what to change",
            "        shift+tab to",
            "        approve with",
            "        this feedback",
            "",
            "   ctrl+g to edit in Vim",
        ]
    )

    dialog = parse_plan_dialog(screen)

    assert dialog is not None
    assert dialog.auto_option is not None and dialog.auto_option.number == 1
    assert dialog.manual_option is not None and dialog.manual_option.number == 2


@pytest.mark.parametrize(
    "fixture", ["exit_plan_28cols_2_1_358.txt", "exit_plan_40cols_2_1_358.txt"]
)
def test_parses_the_exit_plan_mode_dialog(fixture: str) -> None:
    screen = _load(fixture)
    assert classify(screen) is PaneScreen.PLAN

    dialog = parse_plan_dialog(screen)

    assert dialog is not None and dialog.exit_only and dialog.plan_path is None
    assert dialog.manual_option is not None and dialog.manual_option.number == 1
    assert dialog.auto_option is None


def test_an_exit_plan_dialog_quoted_above_a_composer_is_not_one() -> None:
    screen = _load("exit_plan_40cols_2_1_358.txt") + _load("ready.txt")

    assert classify(screen) is not PaneScreen.PLAN
    assert parse_plan_dialog(screen) is None


def test_a_request_waiting_above_typed_text_is_no_dialog() -> None:
    screen = _load("approval_waiting_over_composer_2_1_358.txt")

    assert classify(screen) is PaneScreen.OTHER
    assert composer_drawn(screen) and not composer_is_empty(screen)


@pytest.mark.parametrize(
    ("fixture", "nothing_waits"),
    [
        ("ready.txt", True),
        ("composer_light_ansi_idle.txt", True),
        # A message being typed, with nothing over it.
        ("composer_labelled.txt", False),
        # A message being typed, with a plan's request held back.
        ("box_typed_plan_held_back_2_1_358.txt", False),
        # A message being typed, with a request drawn above it.
        ("approval_waiting_over_composer_2_1_358.txt", False),
        # The same request, for the moment after the message is cleared.
        ("box_emptied_under_request_2_1_358.txt", False),
        # A request taller than the pane, whose top rule has scrolled away.
        ("box_emptied_under_tall_request_2_1_358.txt", False),
        # A plan's request, not drawn yet.
        ("box_emptied_plan_on_its_way_2_1_358.txt", False),
        # The agents view, whose box takes a task for a new session.
        ("agents_view_2_1_358.txt", False),
        ("agents_view_heading_row_2_1_358.txt", False),
    ],
)
def test_an_empty_box_shows_no_request_only_where_none_can_be_waiting(
    fixture: str, nothing_waits: bool
) -> None:
    assert shows_no_request(_load(fixture)) is nothing_waits


def test_a_hint_under_the_waiting_line_does_not_hide_it() -> None:
    screen = _load("box_emptied_plan_on_its_way_2_1_358.txt")
    assert screen.count("Waiting for permission…") == 1
    hinted = screen.replace(
        "Waiting for permission…", "Waiting for permission…\n      ◐ medium · /effort"
    )

    assert not shows_no_request(hinted)


@pytest.mark.parametrize(
    ("text", "width"),
    [
        ("abc", 3),
        ("漢字", 4),
        # A combining mark, a Thai vowel sign and an enclosing circle.
        ("e\u0301", 1),
        ("\u0e01\u0e34\u0e19", 2),
        ("a\u20dd", 1),
        # A zero-width space, a skin tone and a joined family.
        ("a\u200bb", 2),
        ("\U0001f44d\U0001f3fd", 2),
        ("\U0001f468\u200d\U0001f469\u200d\U0001f467", 2),
    ],
)
def test_columns_counts_a_character_drawn_on_another_as_nothing(
    text: str, width: int
) -> None:
    assert columns(text) == width


@pytest.mark.parametrize(
    ("fixture", "heading", "agent"),
    [
        ("approval_fetch_1_of_2_2_1_358.txt", "Fetch", None),
        (
            "approval_bash_subagent_1_of_2_2_1_358.txt",
            "Bash command",
            "general-purpose",
        ),
    ],
)
def test_the_count_of_waiting_requests_is_no_part_of_a_heading(
    fixture: str, heading: str, agent: str | None
) -> None:
    screen = _load(fixture)
    assert "1 of 2" in strip_ansi(screen)

    dialog = parse_approval(screen)

    assert dialog is not None
    assert (dialog.heading, dialog.agent, dialog.matchable) == (heading, agent, True)
