"""The texts a watch sends, and their per-watch overrides.

Every text has a default and a name. A watch may override a text with a
template whose ``{placeholders}`` are validated when it is set. The
``[ctx-watch ...]`` header of an alert is not a text: it is always generated, so
a lead that parses it keeps working whatever the body says.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from string import Formatter
from typing import Any

from waypoint.context_watch.contracts import WatchConfig
from waypoint.schemas import ContextWatchGrounding

# The pointer an alert ends with.
FOLLOW = "Follow the waypoint-context skill's references/alerts.md."
# The longest override a watch accepts.
MAX_PROMPT_CHARS = 2000


@dataclass(frozen=True, slots=True)
class Prompt:
    description: str
    placeholders: frozenset[str]
    default: str


_PARK = frozenset({"pct", "notes", "lead", "target", "title"})

PROMPTS: dict[str, Prompt] = {
    "alert": Prompt(
        "the body of a threshold, reminder or pair-stalled alert to the lead",
        frozenset(
            {
                "target",
                "title",
                "level",
                "pct",
                "used_k",
                "window_k",
                "first",
                "second",
                "notes",
                "notes_sentence",
            }
        ),
        "context at {pct} ({used_k}k of {window_k}k); thresholds {first}/{second}."
        f"{{notes_sentence}} {FOLLOW}",
    ),
    "pair_alert": Prompt(
        "the body of a pair-failed or pair-held alert to the lead",
        frozenset({"target", "title", "level", "reason"}),
        f"{{reason}}. {FOLLOW}",
    ),
    "grounding": Prompt(
        "the message that follows the compact command",
        frozenset({"action", "notes_path", "target", "title"}),
        "Ground yourself comprehensively and {action}",
    ),
    "park_first": Prompt(
        "the park request at the first threshold",
        _PARK,
        "Your context is at {pct}. Find a good checkpoint, update {notes}, and park "
        "with nothing still running; I will compact your context. Ping me once parked.",
    ),
    "park_second": Prompt(
        "the park request at the second threshold",
        _PARK,
        "Stop the current work, update {notes}, and park for context compaction, "
        "with nothing still running. Ping me once parked.",
    ),
    "park_redrive": Prompt(
        "the park request before follow-up work",
        _PARK,
        "Update {notes} and park for context compaction, with nothing still "
        "running. Ping me once parked.",
    ),
}

# The default grounding when the watch names notes to re-read.
GROUNDING_WITH_NOTES = (
    "Re-read {notes_path}, then ground yourself comprehensively and {action}"
)


class PromptError(ValueError):
    """An override that cannot be used."""


def validate_names(names: Iterable[str]) -> None:
    """Raise ``PromptError`` for a name that is not a prompt."""
    for name in names:
        if name not in PROMPTS:
            raise PromptError(f"unknown prompt {name!r}; known: {', '.join(PROMPTS)}")


def validate_prompts(prompts: dict[str, str]) -> None:
    """Raise ``PromptError`` for an unknown name, an over-long text, or a
    placeholder the text does not offer. Only plain ``{name}`` fields are
    accepted: no attribute, index, conversion or format spec."""
    validate_names(prompts)
    for name, template in prompts.items():
        prompt = PROMPTS[name]
        if not template.strip():
            raise PromptError(f"prompt {name!r} is empty")
        if len(template) > MAX_PROMPT_CHARS:
            raise PromptError(f"prompt {name!r} is longer than {MAX_PROMPT_CHARS}")
        try:
            fields = list(Formatter().parse(template))
        except ValueError as exc:
            raise PromptError(f"prompt {name!r}: {exc}") from exc
        for _, field, spec, conversion in fields:
            if field is None:
                continue
            if field not in prompt.placeholders or spec or conversion:
                raise PromptError(
                    f"prompt {name!r}: unknown placeholder {{{field}}}; "
                    f"known: {', '.join(sorted(prompt.placeholders))}"
                )


def _template(config: WatchConfig, name: str) -> str:
    override = config.prompts.get(name)
    if override:
        return override
    if name == "grounding" and config.handoff:
        return GROUNDING_WITH_NOTES
    return PROMPTS[name].default


def render(config: WatchConfig, name: str, **values: Any) -> str:
    return _template(config, name).format(**values)


def notes_phrase(config: WatchConfig) -> str:
    return f"your notes ({config.handoff})" if config.handoff else "your notes"


def grounding_text(
    config: WatchConfig,
    action: ContextWatchGrounding,
    *,
    target: str = "",
    title: str = "",
) -> str:
    return render(
        config,
        "grounding",
        action=action.value,
        notes_path=config.handoff or "",
        target=target,
        title=title,
    )


def alert_header(
    target: str, title: str, cycle_id: int, level: str, refill_fast: bool = False
) -> str:
    tags = f"cycle={cycle_id} level={level}"
    if refill_fast:
        tags += " refill-fast"
    return f'[ctx-watch target={target} "{title}" {tags}]'


def percent(fraction: float) -> str:
    return f"{fraction:.0%}"
