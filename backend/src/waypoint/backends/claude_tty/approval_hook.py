"""The ``PermissionRequest`` hook that records each request Claude is about to ask.

A launch loads it as a plugin of its own (``--plugin-dir``), so nobody's settings
are read or written, and Claude merges it with their hooks. Claude runs it beside
the dialog, on the host the session runs on. It files the request's JSON in the
launch's requests folder and says nothing, so it neither decides nor changes what
the person at the terminal sees. A folder that is gone turns it off: it never
creates one.

Each launch gets a folder of its own, so nothing left of an earlier one is read.
"""

import json
import posixpath
import re
import secrets
import shlex
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import NamedTuple, Protocol

from waypoint.backends import transcript_fs_remote_script as host_fs
from waypoint.launch_targets import SshLaunchTargetConfig
from waypoint.workspace_preview import PRIVATE_FOLDER

# The folders of a launch.
PLUGIN_FOLDER = "plugin"
REQUESTS_FOLDER = "requests"
# The most of a request kept; a longer one is filed cut short, and so unreadable.
REQUEST_LIMIT = 2 * 1024 * 1024
# The newest files a launch's folder keeps.
REQUEST_KEEP = 16
REQUEST_SUFFIX = ".json"
# Past this the hook is stopped, whatever holds it up; the dialog does not wait
# for it.
HOOK_TIMEOUT_SECONDS = 10
PLUGIN_ARG = "--plugin-dir"
# The folder the sessions' hooks sit in, under Waypoint's private one.
_HOOKS_FOLDER = "claude-hook"
# The line ``claude --version`` prints, possibly among a login shell's own.
_VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)\s*\(Claude Code\)")
_PROBE_TIMEOUT_SECONDS = 20.0
_PLUGIN = {
    "name": "waypoint-approvals",
    "version": "1.0.0",
    "description": (
        "Tells Waypoint each permission request Claude asks, so it can be "
        "approved from elsewhere."
    ),
}


def hook_command(requests_dir: str) -> str:
    """A POSIX ``sh`` command filing the request on its stdin in
    ``requests_dir``, readable by the user alone. It exits 0 whatever happens."""
    return (
        f"d={shlex.quote(requests_dir)}; "
        "{ umask 077; "
        '[ -d "$d" ] && f=$(mktemp "$d/new.XXXXXX") && '
        # A write that fails or is killed leaves no part of a request behind.
        "{ trap 'rm -f \"$f\"' 0; trap 'exit 0' 1 2 15; "
        # One byte past the limit, so a cut request shows by its size.
        f'head -c {REQUEST_LIMIT + 1} >"$f" '
        f'&& mv -f "$f" "$d/${{f##*.}}{REQUEST_SUFFIX}"; }}; '
        f'ls -t "$d" | tail -n +{REQUEST_KEEP + 1} | '
        'while IFS= read -r n; do rm -f "$d/$n"; done; '
        # Claude writes the whole request whether or not it is all kept.
        "cat >/dev/null; } >/dev/null 2>&1; exit 0"
    )


class HookHost(Protocol):
    """The files of the host a session runs on. ``RemoteTranscriptFilesystem``
    is one."""

    def replace_tree(self, root: str, name: str, files: dict[str, str]) -> None: ...

    def remove_tree(self, path: str) -> None: ...


class LocalHookHost:
    def replace_tree(self, root: str, name: str, files: dict[str, str]) -> None:
        host_fs.replace_tree(root, name, files)

    def remove_tree(self, path: str) -> None:
        host_fs.remove_tree(path)


class LaunchHook(NamedTuple):
    """Where a launch's hook is."""

    # The launch's folder on the session's host.
    folder: str
    # What ``--plugin-dir`` names.
    plugin_dir: str


def local_root(sessions_dir: Path, session_id: str) -> str:
    """The folder holding a local session's hooks."""
    return str(sessions_dir / session_id / PRIVATE_FOLDER / _HOOKS_FOLDER)


def remote_root(home: str, session_id: str) -> str:
    """The folder holding an SSH session's hooks, under its host's ``home``."""
    return posixpath.join(home, ".waypoint", PRIVATE_FOLDER, _HOOKS_FOLDER, session_id)


def plugin_files(folder: str) -> Mapping[str, str]:
    """A launch's folder: the plugin, filing its requests beside it."""
    command = hook_command(posixpath.join(folder, REQUESTS_FOLDER))
    hooks = {
        "hooks": {
            "PermissionRequest": [
                {
                    "matcher": "*",
                    "hooks": [
                        {
                            "type": "command",
                            "command": command,
                            "timeout": HOOK_TIMEOUT_SECONDS,
                        }
                    ],
                }
            ]
        }
    }
    return {
        f"{PLUGIN_FOLDER}/.claude-plugin/plugin.json": json.dumps(_PLUGIN),
        f"{PLUGIN_FOLDER}/hooks/hooks.json": json.dumps(hooks),
        f"{REQUESTS_FOLDER}/": "",
    }


def install(host: HookHost, root: str) -> LaunchHook:
    """Write a new launch's folder under ``root`` in place of the earlier ones.

    Raises ``OSError`` or ``TranscriptUnavailableError`` when it can't.
    """
    name = secrets.token_hex(8)
    folder = posixpath.join(root, name)
    host.replace_tree(root, name, dict(plugin_files(folder)))
    return LaunchHook(folder, posixpath.join(folder, PLUGIN_FOLDER))


def remote_cli_version(
    launch_target: SshLaunchTargetConfig,
    executable: str,
    cwd: str | None,
    env: dict[str, str],
) -> tuple[int, ...] | None:
    """The version of the ``claude`` an SSH pane would start, asked the way the
    pane starts it; None when it can't be read. Blocking."""
    argv = launch_target.build_remote_exec_args(
        [executable, "--version"], cwd, extra_env=env
    )
    try:
        done = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=_PROBE_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    found = _VERSION_RE.search(done.stdout.decode(errors="replace"))
    if done.returncode != 0 or found is None:
        return None
    return tuple(int(part) for part in found.groups())
