"""The variables a coding-agent session sets for its own shell.

The daemon outlives the session that starts or restarts it, so it is handed none
of them.
"""

import re
from collections.abc import Mapping
from pathlib import Path

from waypointctl.config import INSECURE_PASSWORDS, load_stack_config, read_dotenv

# Any of these says the caller is inside an agent's session.
_MARKERS = (
    "WAYPOINT_SESSION_ID",
    "CLAUDECODE",
    "CODEX_THREAD_ID",
    "OPENCODE",
    "OPENCODE_SESSION_ID",
)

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

# A top-level ``password:`` as ``waypoint.yaml`` writes it: quoted, or plain.
_YAML_PASSWORD = re.compile(
    r"""^password:[ \t]+(?:"([^"\n]+)"|'([^'\n]+)'|([^"'#\s|>&*{\[]\S*))""",
    re.MULTILINE,
)
# Plain scalars that read as no value.
_YAML_NULLS = frozenset({"null", "Null", "NULL", "~"})


def inside_session(env: Mapping[str, str]) -> bool:
    return any(env.get(name) for name in _MARKERS)


def without_session_variables(env: Mapping[str, str]) -> dict[str, str]:
    return {key: value for key, value in env.items() if key not in SESSION_VARIABLES}


def session_start_refusal(home: Path, env: Mapping[str, str]) -> str | None:
    """Why a stack is not to be started from ``env``, or ``None`` when it may be.
    A session does not inherit the password, so a stack started from inside one
    must find it configured."""
    if not inside_session(env):
        return None
    if password_configured(home, without_session_variables(env)):
        return None
    return (
        "no password is configured: set WAYPOINT_PASSWORD in .env (or "
        "waypoint.yaml), or run this from your own shell"
    )


def password_configured(home: Path, env: Mapping[str, str]) -> bool:
    """Whether a backend started for ``home`` from ``env`` gets a password of the
    person's own, from the environment, ``.env`` or its config file."""
    merged = {**env, **read_dotenv(home)}
    # A variable that is set decides alone, as the backend reads it.
    if (password := merged.get("WAYPOINT_PASSWORD")) is not None:
        return password not in INSECURE_PASSWORDS
    config = load_stack_config(home, merged).backend_config
    try:
        found = _YAML_PASSWORD.search(config.read_text(encoding="utf-8"))
    except OSError:
        return False
    if found is None or found[3] in _YAML_NULLS:
        return False
    return (found[1] or found[2] or found[3]) not in INSECURE_PASSWORDS
