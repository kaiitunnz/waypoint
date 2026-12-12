"""Copies variables from an existing session's launch env into a launch or schedule request.

The browser learns a session's variable keys and never a value, so a client names the
source session and keys (``inherit_launch_env``) and the values are copied here, at the API
boundary, as a preset is overlaid. The runtime, the scheduler and the agent plugins never
see the field.
"""

from fastapi import HTTPException, status

from waypoint.backends.registry import BackendRegistry
from waypoint.launch_env import protected_launch_env_keys
from waypoint.schemas import LaunchEnvInheritance, SessionSource
from waypoint.storage import Storage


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
