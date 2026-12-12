"""Launch-env inheritance: copy variables from an existing session at the API boundary.

A session's launch environment is private: the browser only ever learns its
keys. A client that wants a new launch to start with some of those variables
sends ``inherit_launch_env`` (the source session and the keys) and the values are
copied here, before the request is validated, exactly as a preset is overlaid.
The runtime, the scheduler and the agent plugins never see the field.
"""

from collections.abc import Mapping

from fastapi import HTTPException, status

from waypoint.backends.registry import BackendRegistry
from waypoint.schemas import LaunchEnvInheritance, SessionSource
from waypoint.storage import Storage

# Set by the runtime on every launch; a copy would point the new session at the
# source's id.
SESSION_ID_ENV_KEY = "WAYPOINT_SESSION_ID"


def protected_launch_env_keys(
    config_dir_env_var: str | None, account_profile_id: str | None
) -> list[str]:
    """Keys no client may edit, remove or inherit.

    The runtime owns ``WAYPOINT_SESSION_ID``. While a profile is selected it owns
    the agent's config-dir key as well: a stored copy names the account the
    session started on, and carrying it into a launch that chose another account
    (or none) would start that launch on the wrong one.
    """
    keys = [SESSION_ID_ENV_KEY]
    if config_dir_env_var and account_profile_id:
        keys.append(config_dir_env_var)
    return keys


def inherited_launch_env(
    storage: Storage, registry: BackendRegistry, inherit: LaunchEnvInheritance
) -> dict[str, str]:
    """The named variables of the source session's launch env.

    Raises 404 for an unknown source and 400 for the personal assistant, a key
    the source does not hold, or a protected key. Messages name keys, never
    values.
    """
    source = storage.get_session(inherit.session_id)
    if source is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"unknown session: {inherit.session_id!r}",
        )
    if source.source == SessionSource.ASSISTANT:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="the persistent personal-assistant session's environment cannot be inherited",
        )
    config_dir_env_var = (
        registry.get(source.backend).capabilities.config_dir_env_var
        if registry.has_backend(source.backend)
        else None
    )
    protected = set(
        protected_launch_env_keys(config_dir_env_var, source.account_profile_id)
    )
    env: dict[str, str] = {}
    for key in inherit.keys:
        if key in protected:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"launch variable {key!r} is owned by the runtime or the account profile and cannot be inherited",
            )
        if key not in source.launch_env:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"session {source.id} has no launch variable {key!r}",
            )
        env[key] = source.launch_env[key]
    return env


def overlay_inherited_env(
    merged: Mapping[str, object], inherited_env: Mapping[str, str] | None
) -> dict[str, object]:
    """``merged`` with ``launch_env`` made of the inherited variables under its own.

    ``launch_env`` counts as explicit afterwards, so the agent's default
    environment is not added: a request that inherits spells out its environment,
    as the launch form does. Inheriting nothing leaves the request as it was.
    """
    if not inherited_env:
        return dict(merged)
    own = merged.get("launch_env")
    result = dict(merged)
    result["launch_env"] = {**inherited_env, **(own if isinstance(own, dict) else {})}
    return result
