"""The model Claude switches to by itself when its safeguards flag a message.

The session's ``model`` stays the one chosen, ``fallback_model`` records the one
running instead, and a relaunch goes back to the chosen one. The structured and
tty transports share this.
"""

from typing import TYPE_CHECKING, Any, NamedTuple, cast

from waypoint.backends.claude_code.models import (
    DEFAULT_CLAUDE_MODELS,
    catalogue_model_id,
    claude_alias_targets,
    link_equivalent_ids,
    merge_model_catalogue,
    observe_claude_model,
)
from waypoint.backends.events import mark_important
from waypoint.schemas import BackendModelOption, find_model_option

if TYPE_CHECKING:
    from waypoint.backends.claude_code.plugin import ClaudeCatalogueConfig
    from waypoint.runtime import SessionRuntime

# The system record's subtype, in a transcript and in stream-json.
SWITCH_RECORD_SUBTYPE = "model_refusal_fallback"
_MODEL_SWITCH_METHOD = "model.fallback"


class ModelSwitch(NamedTuple):
    # The id of the model whose safeguards flagged the message.
    original: str
    # The id of the model Claude switched to.
    fallback: str

    @property
    def replaced(self) -> str | None:
        """The catalogue id of the model switched from."""
        return catalogue_model_id(self.original)

    @property
    def running(self) -> str:
        """The catalogue id of the model now running."""
        return catalogue_model_id(self.fallback) or self.fallback


def read_model_switch(record: dict[str, Any]) -> ModelSwitch | None:
    """The switch a ``model_refusal_fallback`` record reports, else None. A
    transcript spells the fields in camelCase, stream-json in snake_case."""
    if record.get("subtype") != SWITCH_RECORD_SUBTYPE:
        return None
    original = record.get("originalModel", record.get("original_model"))
    fallback = record.get("fallbackModel", record.get("fallback_model"))
    if not (isinstance(original, str) and original):
        return None
    if not (isinstance(fallback, str) and fallback):
        return None
    return ModelSwitch(original, fallback)


def _catalogue(runtime: "SessionRuntime", backend: str) -> list[BackendModelOption]:
    """The models the apps name for ``backend``."""
    config = cast("ClaudeCatalogueConfig", runtime.settings.plugin_config(backend))
    merged = merge_model_catalogue(config.models, config.extra_models)
    return link_equivalent_ids(merged, claude_alias_targets(None))


def model_label(runtime: "SessionRuntime", backend: str, model_id: str) -> str:
    """The name the apps show for ``model_id``, else the id."""
    options = _catalogue(runtime, backend)
    option = find_model_option(options, model_id) or find_model_option(
        options, catalogue_model_id(model_id)
    )
    return option.label if option else model_id


def model_id_for_label(
    runtime: "SessionRuntime", backend: str, label: str
) -> str | None:
    """The id of the model named ``label`` by the apps, else by the built-in
    catalogue, whose names are Claude's own; else None."""
    wanted = label.strip().casefold()
    options = [*_catalogue(runtime, backend), *DEFAULT_CLAUDE_MODELS]
    return next((o.id for o in options if o.label.casefold() == wanted), None)


def switch_note(runtime: "SessionRuntime", backend: str, switch: ModelSwitch) -> str:
    original = model_label(runtime, backend, switch.original)
    fallback = model_label(runtime, backend, switch.fallback)
    return f"Claude switched from {original} to {fallback}"


async def record_model_switch(
    runtime: "SessionRuntime",
    session_id: str,
    switch: ModelSwitch,
    resolved_model: str | None = None,
) -> str | None:
    """Record the model now running beside the chosen one and note the switch.

    A session with no chosen model takes the one Claude switched from, so that a
    relaunch names it: a resume with no ``--model`` restores the model switched to.
    Returns the model recorded as chosen for such a session, else None.
    ``resolved_model`` is the running model's id where the transport records it
    otherwise than by its catalogue id.
    """
    session = runtime.storage.get_session(session_id)
    if session is None:
        return None
    running = switch.running
    chosen = switch.replaced if session.model is None else None
    updates: dict[str, Any] = {
        "fallback_model": running,
        "resolved_model": resolved_model or running,
    }
    if chosen is not None:
        updates["model"] = chosen
    await runtime.update_session_fields(session_id, **updates)
    await runtime._record_system_event(
        session_id,
        switch_note(runtime, session.backend, switch),
        metadata=mark_important(
            {
                "method": _MODEL_SWITCH_METHOD,
                "previous_model": switch.replaced,
                "current_model": running,
            }
        ),
    )
    return chosen


def running_model(model: str | None, fallback_model: str | None) -> str | None:
    """The selection whose context window a session runs on: the chosen ``model``,
    or the one Claude switched to, with the choice's ``[1m]`` where it applies."""
    if not fallback_model:
        return model
    observation = observe_claude_model(fallback_model, model, None)
    if observation is None or observation.adopt_selection is None:
        return fallback_model
    return observation.adopt_selection
