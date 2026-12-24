import pytest

from waypoint.backends.pane_text import blank_ghost, strip_ansi


@pytest.mark.parametrize(
    "screen, expected",
    [
        ("❯ \x1b[2mTry this\n\x1b[0m\x1b[34m────", "❯         \n────"),
        ("❯ \x1b[7m\x1b[39mP\x1b[0;2mress up\x1b[0m", "❯         "),
        ("❯ \x1b[7mP\x1b[27m\x1b[38;5;240mress\x1b[39m", "❯      "),
        ("\x1b[7mbar\n\x1b[0;2mghost\x1b[0m\nrow", "bar\n     \nrow"),
        ("hello ty\x1b[7mp\x1b[0med", "hello typed"),
        ("\x1b[38;5;2mgreen \x1b[48;2;2;2;2mblock\x1b[22m", "green block"),
        ("\x1b[2;39mghost\x1b[22m typed", "      typed"),
        ("\x1b[38;5;240mhint\x1b[39m typed", "     typed"),
        ("\x1b[90mhint\x1b[39m typed", "     typed"),
        ("\x1b[38;2;95;95;95mhint\x1b[39m typed", "     typed"),
        (
            "\x1b[90mab\x1b[34mcd\x1b[90mef\x1b[38;5;63mgh"
            "\x1b[90mij\x1b[38;2;76;76;238mkl\x1b[90mmn\x1b[0mop",
            "  cd  gh  kl  op",
        ),
        (
            "\x1b[38;5;16ma\x1b[38;5;231mb\x1b[38;2;0;0;0mc"
            "\x1b[38;2;255;255;255md\x1b[37me",
            "abcde",
        ),
        ("\x1b[48;5;240mon\x1b[48;2;95;95;95m grey\x1b[100m", "on grey"),
        (
            "\x1b[38;5;8ma\x1b[38;5;59mb\x1b[38;5;102mc\x1b[38;5;145md"
            "\x1b[38;5;188me\x1b[38;5;232mf\x1b[38;5;255mg\x1b[38;5;16mh",
            "       h",
        ),
    ],
    ids=[
        "ghost-text",
        "cursor-over-dim-ghost",
        "cursor-over-grey-ghost",
        "inverse-line-break",
        "cursor-in-typed-text",
        "extended-colours",
        "normal-intensity",
        "grey-256",
        "grey-bright-black",
        "grey-truecolor",
        "grey-ended-by-a-hue-or-reset",
        "black-and-white-are-not-grey",
        "grey-background",
        "grey-palette",
    ],
)
def test_blank_ghost(screen: str, expected: str) -> None:
    assert blank_ghost(screen) == expected


def test_blank_ghost_keeps_every_kind_of_line_break() -> None:
    # Rows are split with ``splitlines``, so what it breaks on must survive.
    screen = "one\x1b[2m\u2028ghost\x85\x1b[0mtwo"

    assert blank_ghost(screen).splitlines() == ["one", "     ", "two"]


@pytest.mark.parametrize("end", ["\x07", "\x1b\\"], ids=["bel", "string-terminator"])
def test_hyperlinks_leave_only_their_text(end: str) -> None:
    screen = f"see \x1b]8;id=1;https://example.com/a{end}the page\x1b]8;;{end} now"

    assert strip_ansi(screen) == "see the page now"
    assert blank_ghost(screen) == "see the page now"
