from waypoint.backends.pane_text import strip_dim


def test_strip_dim_drops_ghost_text_and_keeps_line_breaks() -> None:
    screen = "❯ \x1b[2mTry this\n\x1b[0m\x1b[38;5;244m────"

    assert strip_dim(screen) == "❯ \n────"


def test_strip_dim_drops_the_cursor_drawn_over_ghost_text() -> None:
    assert strip_dim("❯ \x1b[7m\x1b[39mP\x1b[0;2mress up\x1b[0m") == "❯ "


def test_strip_dim_keeps_an_inverse_line_break_before_ghost_text() -> None:
    assert strip_dim("\x1b[7mbar\n\x1b[0;2mghost\x1b[0m\nrow") == "bar\n\nrow"


def test_strip_dim_keeps_every_kind_of_line_break() -> None:
    # Rows are split with ``splitlines``, so what it breaks on must survive.
    screen = "one\x1b[2m\u2028ghost\x85\x1b[0mtwo"

    assert strip_dim(screen).splitlines() == ["one", "", "two"]


def test_strip_dim_keeps_the_cursor_within_typed_text() -> None:
    assert strip_dim("hello ty\x1b[7mp\x1b[0med") == "hello typed"


def test_strip_dim_reads_extended_colours_as_colours() -> None:
    assert strip_dim("\x1b[38;5;2mgreen \x1b[48;2;2;2;2mblock\x1b[22m") == "green block"


def test_strip_dim_ends_at_normal_intensity() -> None:
    assert strip_dim("\x1b[2;39mghost\x1b[22m typed") == " typed"
