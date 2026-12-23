import os
from pathlib import Path

# The commands that would start a real service.
_SERVICE_COMMANDS = ("uv", "npm", "waypoint", "caffeinate", "docker")


class ServiceGuard:
    """Stand-ins for the commands that start a real service, put first on ``PATH``
    so that the daemons a test spawns find them too.

    Each records its call and fails. A test that expects a call takes it; a call
    left at teardown fails the test.
    """

    def __init__(self, root: Path) -> None:
        self.bin_dir = root / "bin"
        self.bin_dir.mkdir()
        self._log = root / "service-commands.log"
        for name in _SERVICE_COMMANDS:
            self.stand_in(name, "exit 97")

    @property
    def path(self) -> str:
        return f"{self.bin_dir}{os.pathsep}{os.environ['PATH']}"

    def stand_in(self, name: str, body: str) -> None:
        """Make ``name`` a shell script that records its call, then runs ``body``."""
        script = self.bin_dir / name
        script.write_text(f'#!/bin/sh\necho "{name} $*" >> "{self._log}"\n{body}\n')
        script.chmod(0o755)

    def calls(self) -> list[str]:
        try:
            return self._log.read_text().splitlines()
        except FileNotFoundError:
            return []

    def take(self) -> list[str]:
        calls = self.calls()
        self._log.unlink(missing_ok=True)
        return calls
