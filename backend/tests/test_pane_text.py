import pytest

from waypoint.backends.pane_text import strip_dim


@pytest.mark.parametrize(
    "screen, expected",
    [
        ("❯ \x1b[2mTry this\n\x1b[0m\x1b[38;5;244m────", "❯ \n────"),
        ("❯ \x1b[7m\x1b[39mP\x1b[0;2mress up\x1b[0m", "❯ "),
        ("\x1b[7mbar\n\x1b[0;2mghost\x1b[0m\nrow", "bar\n\nrow"),
        ("hello ty\x1b[7mp\x1b[0med", "hello typed"),
        ("\x1b[38;5;2mgreen \x1b[48;2;2;2;2mblock\x1b[22m", "green block"),
        ("\x1b[2;39mghost\x1b[22m typed", " typed"),
    ],
    ids=[
        "ghost-text",
        "cursor-over-ghost",
        "inverse-line-break",
        "cursor-in-typed-text",
        "extended-colours",
        "normal-intensity",
    ],
)
def test_strip_dim(screen: str, expected: str) -> None:
    assert strip_dim(screen) == expected


def test_strip_dim_keeps_every_kind_of_line_break() -> None:
    # Rows are split with ``splitlines``, so what it breaks on must survive.
    screen = "one\x1b[2m\u2028ghost\x85\x1b[0mtwo"

    assert strip_dim(screen).splitlines() == ["one", "", "two"]
