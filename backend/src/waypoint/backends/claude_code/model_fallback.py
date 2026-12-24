"""The model Claude switches to by itself when its safeguards flag a message.

The session's ``model`` stays the one chosen, ``fallback_model`` records the one
running instead, and a relaunch goes back to the chosen one. The structured and
tty transports share this.
"""

from typing import TYPE_CHECKING, Any, NamedTuple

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
    from waypoint.runtime import SessionRuntime

# The system record's subtype, in a transcript and in stream-json.
SWITCH_RECORD_SUBTYPE = "model_refusal_fallback"
# ``--model`` for a session with no chosen model, in a conversation Claude has
# switched: without it a resume restores the model Claude switched to.
_DEFAULT_MODEL_ARG = "default"
_MODEL_SWITCH_METHOD = "model.fallback"


class ModelSwitch(NamedTuple):
    # The id of the model whose safeguards flagged the message.
    original: str
    # The id of the model Claude switched to.
    fallback: str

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
    """The models the apps name for ``backend``: the configured list where a
    deployment sets one, else the built-in one, with its extras."""
    config = runtime.settings.plugin_config(backend)
    base = (
        getattr(config, "models", DEFAULT_CLAUDE_MODELS)
        if "models" in config.model_fields_set
        else DEFAULT_CLAUDE_MODELS
    )
    merged = merge_model_catalogue(base, getattr(config, "extra_models", []))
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
    runtime: "SessionRuntime", session_id: str, switch: ModelSwitch
) -> str | None:
    """Record the model now running beside the chosen one and note the switch.
    Returns the running model's id, or None for a session that is gone."""
    session = runtime.storage.get_session(session_id)
    if session is None:
        return None
    running = switch.running
    await runtime.update_session_fields(
        session_id,
        fallback_model=running,
        resolved_model=running,
        model_switched=True,
    )
    await runtime._record_system_event(
        session_id,
        switch_note(runtime, session.backend, switch),
        metadata=mark_important(
            {
                "method": _MODEL_SWITCH_METHOD,
                "previous_model": catalogue_model_id(switch.original),
                "current_model": running,
            }
        ),
    )
    return running


def launch_model(model: str | None, model_switched: bool) -> str | None:
    """The ``--model`` a launch passes for a conversation whose chosen model is
    ``model``. ``model_switched`` says Claude has switched that conversation's
    model, so a resume with no ``--model`` may not run the default."""
    if model:
        return model
    return _DEFAULT_MODEL_ARG if model_switched else None


def running_model(model: str | None, fallback_model: str | None) -> str | None:
    """The selection whose context window a session runs on: the chosen ``model``,
    or the one Claude switched to, with the choice's ``[1m]`` where it applies."""
    if not fallback_model:
        return model
    observation = observe_claude_model(fallback_model, model, None)
    if observation is None or observation.adopt_selection is None:
        return fallback_model
    return observation.adopt_selection
