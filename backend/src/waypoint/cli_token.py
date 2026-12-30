"""The token file the same-host ``waypoint`` CLI signs in with, and the variables
that lead a session's CLI to it."""

from pathlib import Path

from waypoint.settings import Settings

CLI_TOKEN_FILENAME = "cli-token"


def cli_environment(settings: Settings) -> dict[str, str]:
    """The variables that give a session's CLI this server's config and data dir.

    The paths are absolute, as a session runs in its own directory.
    """
    environment = {"WAYPOINT_DATA_DIR": str(settings.data_dir.resolve())}
    if settings.config_path is not None:
        environment["WAYPOINT_CONFIG_PATH"] = str(settings.config_path.resolve())
    return environment


def cli_token_path(settings: Settings) -> Path:
    return settings.data_dir / CLI_TOKEN_FILENAME


def write_cli_token(settings: Settings, token: str) -> Path:
    """Persist ``token`` to the local token file with 0600 permissions."""
    path = cli_token_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(token, encoding="utf-8")
    path.chmod(0o600)
    return path
