"""How the dialog watchers poll a Claude pane."""

# Consecutive captures of one dialog before it is acted on.
STABLE_TICKS = 2
# Polls without a dialog before it counts as gone: one can catch the TUI
# mid-redraw.
CLEARED_POLLS = 2
# Polls showing no request before those that waited count as answered: about 5 s,
# as Claude can leave the box empty for a moment before it draws one.
EMPTY_BOX_POLLS = 6
# Polls after which a replied-to dialog still drawn is raised again regardless.
LOST_REPLY_POLLS = 5
# Scrollback captured when a tall dialog's heading is above the screen.
DEEP_CAPTURE_LINE = -2000


class Debounce:
    """Tells when consecutive captures have shown one dialog long enough."""

    def __init__(self) -> None:
        # What the last capture showed.
        self.identity: str | None = None
        # The captures running that showed it.
        self._count = 0

    def is_stable(self, identity: str) -> bool:
        """Count a capture showing ``identity``."""
        if identity != self.identity:
            self.identity, self._count = identity, 0
        self._count += 1
        return self._count >= STABLE_TICKS

    def reset(self) -> None:
        self.identity, self._count = None, 0
