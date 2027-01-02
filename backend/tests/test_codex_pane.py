"""Offline validation of Codex composer-submit detection used by the tmux
submit-confirm loop. Codex renders input literally and shows a rotating ghost
placeholder when empty, so submission is keyed on the sent text leaving the
last ``›`` prompt line (the live composer; submitted turns echo above it)."""

from pane_input_harness import screen
from waypoint.backends.codex.pane import composer_submitted

SENT = "Reply with exactly the token X and nothing else.\n\nAttached files:\n- /tmp/a"


def test_not_submitted_while_message_in_composer() -> None:
    pane = "\n".join(
        [
            "› Reply with exactly the token X and nothing else.",
            "  Attached files:",
            "  - /tmp/a",
            "  gpt-5.5 xhigh · ~/waypoint",
        ]
    )
    assert composer_submitted(pane, SENT) is False


def test_submitted_when_composer_shows_rotating_placeholder() -> None:
    # After submit the message echoes above (same glyph) and the live composer
    # is the last ``›`` line — a ghost suggestion, never the sent text.
    pane = "\n".join(
        [
            "› Reply with exactly the token X and nothing else.",  # transcript echo
            "● working…",
            "› Summarize recent commits",  # composer placeholder (rotates)
            "  gpt-5.5 xhigh · ~/waypoint",
        ]
    )
    assert composer_submitted(pane, SENT) is True


def test_not_submitted_when_no_prompt_line() -> None:
    # No composer drawn → booting/dead pane, nothing submitted; keep retrying.
    assert composer_submitted("just booting\nno prompt yet", SENT) is False


def test_empty_message_treated_as_submitted() -> None:
    assert composer_submitted("› anything", "") is True


def test_not_submitted_while_a_message_sent_with_control_characters_stays() -> None:
    assert composer_submitted("› ab[Zc", "a\x03b\x1b[Zc") is False


def test_the_empty_composers_suggestion_is_not_the_message() -> None:
    # "Ask Codex to do anything", drawn dim, holds the letters of "hi".
    assert composer_submitted(screen("codex_empty"), "hi") is True
    assert composer_submitted(screen("codex_typed"), "half a message") is False


def test_the_rows_under_the_first_are_the_composers_too() -> None:
    # 0.140.0 and older draw no rule under it, and a dim footer.
    pane = "› first\n  second\n\n  \x1b[2m? for shortcuts\x1b[0m"
    assert composer_submitted(pane, "first\nsecond") is False
    assert composer_submitted(pane, "shortcuts") is True
