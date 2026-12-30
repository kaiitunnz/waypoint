"""The variables a coding-agent session sets for its own shell.

The stack outlives the session that starts or restarts it, so it is handed none
of them.
"""

import re
from collections.abc import Mapping
from pathlib import Path

from waypointctl.config import load_stack_config, read_dotenv

# Any of these says the caller is inside an agent's session.
_MARKERS = ("WAYPOINT_SESSION_ID", "CLAUDECODE", "CODEX_THREAD_ID", "OPENCODE")

SESSION_VARIABLES = frozenset(
    {
        *_MARKERS,
        "AI_AGENT",
        "CLAUDE_CODE_CHILD_NOTES_DIR",
        "CLAUDE_CODE_CHILD_SESSION",
        "CLAUDE_CODE_ENTRYPOINT",
        "CLAUDE_CODE_EXECPATH",
        "CLAUDE_CODE_MESSAGING_SOCKET",
        "CLAUDE_CODE_MESSAGING_TOKEN",
        "CLAUDE_CODE_SESSION_ATTENDED",
        "CLAUDE_CODE_SESSION_ID",
        "CLAUDE_CODE_SSE_PORT",
        "CLAUDE_EFFORT",
        "CLAUDE_PID",
        "CODEX_CI",
        "CODEX_SANDBOX",
        "CODEX_SANDBOX_NETWORK_DISABLED",
        "OPENCODE_PASSWORD",
        "OPENCODE_PID",
        "OPENCODE_SERVER_PASSWORD",
        "TMUX",
        "TMUX_PANE",
        "UV_RUN_RECURSION_DEPTH",
        "VIRTUAL_ENV",
        "VIRTUAL_ENV_PROMPT",
    }
)

# A top-level ``password:`` with a value, as ``waypoint.yaml`` writes it.
_YAML_PASSWORD = re.compile(r"""^password:[ \t]+["']?([^"'#\s]+)""", re.MULTILINE)
_DEFAULT_PASSWORD = "change-me"


def inside_session(env: Mapping[str, str]) -> bool:
    return any(env.get(name) for name in _MARKERS)


def without_session_variables(env: Mapping[str, str]) -> dict[str, str]:
    return {key: value for key, value in env.items() if key not in SESSION_VARIABLES}


def password_configured(home: Path, env: Mapping[str, str]) -> bool:
    """Whether a backend started for ``home`` from ``env`` gets a password of the
    person's own, from the environment, ``.env`` or its config file."""
    merged = {**env, **read_dotenv(home)}
    if merged.get("WAYPOINT_PASSWORD") not in (None, "", _DEFAULT_PASSWORD):
        return True
    config = load_stack_config(home, merged).backend_config
    try:
        found = _YAML_PASSWORD.search(config.read_text(encoding="utf-8"))
    except OSError:
        return False
    return found is not None and found.group(1) != _DEFAULT_PASSWORD
