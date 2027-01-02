"""A fake tmux pane that draws screens captured from the real Codex and OpenCode.

Each file in ``fixtures/pane_input`` is the cursor line ``flag x y`` followed by
the screen as ``capture-pane -p -e`` prints it.
"""

from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures" / "pane_input"


def screen(name: str) -> str:
    return (FIXTURES / f"{name}.txt").read_text()


class FakePane:
    """Answers tmux for one pane, and records what was typed into it.

    It draws ``start``, then ``typed`` once anything has been typed and
    ``entered`` once an Enter has. ``redraws`` changes ``start`` at a numbered
    read of the screen and its cursor, counted in ``looks``.
    """

    def __init__(
        self, start: str, *, typed: str | None = None, entered: str | None = None
    ) -> None:
        self.start = screen(start)
        self.typed = screen(typed) if typed else None
        self.entered = screen(entered) if entered else None
        self.keys: list[tuple[str, ...]] = []
        self.looks = 0
        self.redraws: dict[int, str] = {}

    @property
    def enters(self) -> int:
        return sum(keys[-1] == "Enter" for keys in self.keys)

    async def run(self, *args: str) -> str:
        if args[0] == "display-message":
            self.looks += 1
            if name := self.redraws.get(self.looks):
                self.start = screen(name)
        drawn = self.start
        if self.keys and self.typed:
            drawn = self.typed
        if self.enters and self.entered:
            drawn = self.entered
        # Without ``-e`` a box reader would see no bold, dim or colour.
        if args[0] == "display-message":
            assert "capture-pane" in args and "-e" in args
            return drawn
        if args[0] == "capture-pane":
            assert "-e" in args
            return drawn.partition("\n")[2]
        self.keys.append(args)
        return ""
