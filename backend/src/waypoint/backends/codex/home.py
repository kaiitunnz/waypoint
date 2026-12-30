"""The folder a local Codex CLI keeps its state in."""

import os
from pathlib import Path


def local_codex_home(config_dir: str | None) -> Path:
    """``config_dir`` where one is given, else ``$CODEX_HOME`` or ``~/.codex``."""
    return Path(config_dir or os.environ.get("CODEX_HOME") or "~/.codex").expanduser()
