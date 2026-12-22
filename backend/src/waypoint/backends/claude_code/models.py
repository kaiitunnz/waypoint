"""Claude Code model catalogue.

Static mirror of the per-model factory functions baked into the CLI
binary; bumped manually when a new alias ships. Codex has a runtime
``model/list`` RPC, Claude does not.
"""

import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from typing import NamedTuple

from waypoint.schemas import BackendModelOption

# Per-model `supported_efforts` is the ladder Waypoint offers and enforces. The CLI
# accepts `--effort` for every model, so a narrower list only narrows Waypoint; the
# server may still clamp a request via the account's `max_effort_level` entitlement.
CLAUDE_EFFORT_LEVELS: tuple[str, ...] = ("low", "medium", "high", "xhigh", "max")

# The family alias each full model id belongs to.
#
# Append-only: entries must never be removed, even after a concrete model id
# is superseded. Resumed sessions persist historical concrete ids (e.g.
# claude-sonnet-4-5), and those ids must keep resolving for display and usage
# tracking for as long as such sessions can be resumed.
CLAUDE_MODEL_ALIASES: dict[str, str] = {
    "claude-opus-5-6": "opus",
    "claude-opus-5-5": "opus",
    "claude-opus-5": "opus",
    "claude-opus-4-8": "opus",
    "claude-opus-4-7": "opus",
    "claude-opus-4-6": "opus",
    "claude-opus-4-5": "opus",
    "claude-sonnet-5-6": "sonnet",
    "claude-sonnet-5-5": "sonnet",
    "claude-sonnet-5": "sonnet",
    "claude-sonnet-4-6": "sonnet",
    "claude-sonnet-4-5": "sonnet",
    "claude-haiku-5-5": "haiku",
    "claude-haiku-4-5": "haiku",
    "claude-fable-5-2": "fable",
    "claude-fable-5-1": "fable",
    "claude-fable-5": "fable",
}

_ONE_M_SUFFIX = "[1m]"
_ONE_M_WINDOW = 1_000_000
_STANDARD_WINDOW = 200_000


class _LongContext(NamedTuple):
    """The first versions of a family with a 1M context window."""

    native: tuple[int, int]
    """The first version that runs 1M with or without ``[1m]``."""
    suffixed: tuple[int, int] | None
    """The first version that runs 1M only when asked with ``[1m]``, if any."""


_LONG_CONTEXT: dict[str, _LongContext] = {
    "opus": _LongContext(native=(4, 7), suffixed=(4, 6)),
    "sonnet": _LongContext(native=(5, 0), suffixed=(4, 5)),
    "haiku": _LongContext(native=(5, 5), suffixed=None),
    "fable": _LongContext(native=(5, 0), suffixed=None),
}

_FAMILIES = "|".join(_LONG_CONTEXT)

# A model version: the major, and the minor where given. An eight-digit date is not
# a version part.
_VERSION = r"(\d{1,2})(?:[-.](\d{1,2}))?(?!\d)"
# A Claude model id in any provider's spelling (``us.anthropic.claude-opus-4-8-v1:0``,
# ``claude-haiku-4-5@20251001``, ``claude-3-5-haiku``): the family and its version,
# if it has one.
_CLAUDE_ID = re.compile(
    rf"claude-(?:{_VERSION}-({_FAMILIES})" rf"|({_FAMILIES})(?:-{_VERSION})?)"
)

# The full id each family alias runs on a current CLI; the epochs below roll it back.
_ALIAS_TARGETS: dict[str, str] = {
    "opus": "claude-opus-5-6",
    "sonnet": "claude-sonnet-5-6",
    "haiku": "claude-haiku-5-5",
    "fable": "claude-fable-5-2",
}

# Legacy models the CLI still runs, pinned by full model name; its own short picker
# keys (`opus48`, `sonnet46`, ...) are internal and rejected by `--model`.
# `claude-opus-4-1` is remapped to Opus 5 and `claude-3-5-haiku` is retired, so neither
# is offered. `supported_efforts` stays unset, leaving the CLI the authority, except for
# a model with no effort knob. Probed against 2.1.220; the remap/retirement table is
# server-fetched and can drift.
_LEGACY_CLAUDE_MODELS: tuple[BackendModelOption, ...] = (
    BackendModelOption(
        id="claude-opus-5-5",
        label="Opus 5.5",
        description="Previous Opus version",
    ),
    BackendModelOption(
        id="claude-opus-5",
        label="Opus 5",
        description="Previous Opus version",
    ),
    BackendModelOption(
        id="claude-opus-4-8",
        label="Opus 4.8",
        description="Previous Opus version",
    ),
    BackendModelOption(
        id="claude-opus-4-7",
        label="Opus 4.7",
        description="Legacy Opus version",
    ),
    BackendModelOption(
        id="claude-opus-4-6",
        label="Opus 4.6",
        description="Legacy Opus version",
    ),
    BackendModelOption(
        id="claude-opus-4-5",
        label="Opus 4.5",
        description="Legacy Opus version",
    ),
    BackendModelOption(
        id="claude-sonnet-5-5",
        label="Sonnet 5.5",
        description="Previous Sonnet version",
    ),
    BackendModelOption(
        id="claude-sonnet-5",
        label="Sonnet 5",
        description="Previous Sonnet version",
    ),
    BackendModelOption(
        id="claude-sonnet-4-6",
        label="Sonnet 4.6",
        description="Previous Sonnet version",
    ),
    BackendModelOption(
        id="claude-sonnet-4-5",
        label="Sonnet 4.5",
        description="Legacy Sonnet version",
    ),
    BackendModelOption(
        id="claude-fable-5-1",
        label="Fable 5.1",
        description="Previous Fable version",
    ),
    BackendModelOption(
        id="claude-fable-5",
        label="Fable 5",
        description="Previous Fable version",
    ),
    BackendModelOption(
        id="claude-haiku-4-5",
        label="Haiku 4.5",
        description="Previous Haiku version",
        # Offer no effort control; explicit [] so the None default (unknown) rejects.
        # A deployment with `default_effort` set therefore cannot launch it without
        # overriding the effort -- see issue #361.
        supported_efforts=[],
    ),
)

# Grouped by family, newest first. A model that needs `[1m]` for 1M also gets a row
# for it, derived by `_with_one_m_rows`.
_CLAUDE_MODELS: tuple[BackendModelOption, ...] = (
    BackendModelOption(
        id="opus",
        label="Opus 5.6",
        description="Most capable for complex work",
        is_default=True,
        supported_efforts=list(CLAUDE_EFFORT_LEVELS),
        default_effort="medium",
    ),
    BackendModelOption(
        id="sonnet",
        label="Sonnet 5.6",
        description="Best for everyday tasks",
        supported_efforts=list(CLAUDE_EFFORT_LEVELS),
        default_effort="medium",
    ),
    BackendModelOption(
        id="fable",
        label="Fable 5.2",
        description="Most capable for the hardest, longest-running tasks",
        supported_efforts=list(CLAUDE_EFFORT_LEVELS),
        default_effort="medium",
    ),
    BackendModelOption(
        id="haiku",
        label="Haiku 5.5",
        description="Fast and lightweight",
        supported_efforts=list(CLAUDE_EFFORT_LEVELS),
        default_effort="medium",
    ),
    *_LEGACY_CLAUDE_MODELS,
)

_MODEL_LABELS: dict[str, str] = {option.id: option.label for option in _CLAUDE_MODELS}


def merge_model_catalogue(
    base: Sequence[BackendModelOption],
    extra: list[BackendModelOption],
) -> list[BackendModelOption]:
    """Add ``extra`` to ``base``.

    An extra whose id matches a base entry replaces that entry in place
    (preserving position), which lets an operator relabel or re-effort a
    built-in. A net-new ``X[1m]`` goes right after ``X``; others append in
    declared order.
    """
    merged = list(base)
    for opt in extra:
        ids = [row.id for row in merged]
        if opt.id in ids:
            merged[ids.index(opt.id)] = opt
        elif (bare := _strip_one_m(opt.id)) != opt.id and bare in ids:
            merged.insert(ids.index(bare) + 1, opt)
        else:
            merged.append(opt)
    return merged


def link_equivalent_ids(
    options: Sequence[BackendModelOption], alias_targets: Mapping[str, str]
) -> list[BackendModelOption]:
    """Give each option the other ids that pick its model (``equivalent_ids``).

    Those are the model with and without a ``[1m]`` that changes nothing, and for a
    family alias the full id it runs (``alias_targets``). An id with a row of its own,
    or whose model has one, stays with that row.
    """
    own = {option.id for option in options}
    own_models = {_strip_one_m(model) for model in own}
    linked: list[BackendModelOption] = []
    for option in options:
        bare = _strip_one_m(option.id)
        target = alias_targets.get(bare, bare)
        sibling = f"{bare}{_ONE_M_SUFFIX}" if option.id == bare else bare
        suffixes: tuple[str, ...] = (option.id[len(bare) :],)
        if sibling not in own and _runs_one_m(target):
            suffixes = ("", _ONE_M_SUFFIX)
        spellings = [
            f"{model}{suffix}"
            for model in (bare, target)
            for suffix in suffixes
            if model == bare or model not in own_models
        ]
        equivalent = [
            spelling
            for spelling in dict.fromkeys([*option.equivalent_ids, *spellings])
            if spelling not in own
        ]
        linked.append(option.model_copy(update={"equivalent_ids": equivalent}))
    return linked


def overridden_builtin_ids(extra: list[BackendModelOption]) -> list[str]:
    """The ``extra`` ids that shadow a current-epoch built-in.

    The reference set is ``DEFAULT_CLAUDE_MODELS`` (startup-time; not gated on a
    target's CLI version).
    """
    return [opt.id for opt in extra if opt.id in _BUILTIN_MODEL_IDS]


def claude_model_family(model: str | None) -> str | None:
    if model is None or not (candidate := model.strip()):
        return None
    base = _strip_one_m(candidate)
    # An id that mentions a family resolves to it, so a resumed session on an
    # unlisted concrete id keeps working.
    lowered = base.lower()
    return next((f for f in _LONG_CONTEXT if f in lowered), base.split("[", 1)[0])


# Free-form --model selections that switch the running model across a turn (e.g.
# opusplan), never a catalogue entry, so an observed model is never adopted over them.
CLAUDE_PLAN_SWITCHING_MODELS: frozenset[str] = frozenset({"opusplan"})


def _strip_one_m(model: str) -> str:
    return model[: -len(_ONE_M_SUFFIX)] if model.endswith(_ONE_M_SUFFIX) else model


def is_claude_plan_switching_model(model: str | None) -> bool:
    """True for a selection that switches the running model by design."""
    if not isinstance(model, str):
        return False
    return _strip_one_m(model.strip().lower()) in CLAUDE_PLAN_SWITCHING_MODELS


def is_claude_model_id(model: str | None) -> bool:
    """True when ``model`` is a recognizable Claude model id.

    A custom gateway model's concrete id matches no Claude entry; adopting it
    would corrupt the custom selection's context window.
    """
    if not isinstance(model, str):
        return False
    base = _strip_one_m(model.strip())
    if not base:
        return False
    return (
        base in _BUILTIN_MODEL_IDS
        or base in CLAUDE_MODEL_ALIASES
        or base.startswith("claude-")
    )


_SNAPSHOT_DATE = re.compile(r"-\d{8}$")


def _drop_snapshot_date(model: str) -> str:
    """``model`` without its release date, when the rest names a catalogued model.

    The CLI reports some models with one (``claude-haiku-4-5-20251001``).
    """
    undated = _SNAPSHOT_DATE.sub("", model)
    return undated if undated in CLAUDE_MODEL_ALIASES else model


def catalogue_model_id(model: str | None) -> str | None:
    """The catalogue id, without ``[1m]``, for a reported or selected model id.

    ``None`` for a blank input; an unrecognized id round-trips unchanged. The
    pinned-id check precedes the alias lookup so a legacy id keeps its identity.
    """
    if not isinstance(model, str):
        return None
    candidate = _drop_snapshot_date(_strip_one_m(model.strip()))
    if not candidate:
        return None
    if candidate in _BUILTIN_MODEL_IDS:
        return candidate
    alias = CLAUDE_MODEL_ALIASES.get(candidate)
    if alias is not None:
        return alias
    return candidate


class ClaudeModelObservation(NamedTuple):
    """Outcome of observing one concrete model against a session's selection.

    ``resolved_base`` is stored in ``resolved_model``; ``adopt_selection`` is the
    id to write into ``session.model`` when the model diverged (else ``None``);
    ``reason`` is ``"switch"``, ``"initial_mismatch"``, or ``None``.
    """

    resolved_base: str
    adopt_selection: str | None
    reason: str | None


def observe_claude_model(
    concrete: str,
    selection: str | None,
    prev_base: str | None,
) -> ClaudeModelObservation | None:
    """Decide adoption and notice for one observed concrete model.

    ``prev_base`` is the previous real reply's base id in this pane's lifetime
    (``None`` on the first reply). Returns ``None`` when ``concrete`` or
    ``selection`` isn't a Claude model id.
    """
    if not is_claude_model_id(concrete):
        return None
    if selection is not None and not is_claude_model_id(selection):
        return None
    resolved_base = catalogue_model_id(concrete)
    if resolved_base is None:
        return None
    selection_base = catalogue_model_id(selection)
    if prev_base is None:
        changed = selection_base is not None and resolved_base != selection_base
        reason = "initial_mismatch" if changed else None
    else:
        reason = "switch" if resolved_base != prev_base else None
    if resolved_base != selection_base:
        # A 1M model keeps the pick's `[1m]` too, since the next model observed may
        # need it.
        suffix = (
            _ONE_M_SUFFIX
            if selection
            and selection.strip().endswith(_ONE_M_SUFFIX)
            and _runs_one_m(f"{resolved_base}{_ONE_M_SUFFIX}")
            else ""
        )
        adopt_selection: str | None = f"{resolved_base}{suffix}"
    else:
        adopt_selection = None
    return ClaudeModelObservation(
        resolved_base=resolved_base,
        adopt_selection=adopt_selection,
        reason=reason,
    )


def claude_context_window_for_model(model: str | None) -> int | None:
    """The window a ``--model`` selection or a reported model id runs with.

    A family alias, and a Claude id with no readable version, count as current
    models. An id that names no Claude family has no window.
    """
    if not isinstance(model, str) or not (candidate := model.strip()):
        return None
    base = _strip_one_m(candidate)
    suffixed = base != candidate
    if base in _LONG_CONTEXT or base in CLAUDE_PLAN_SWITCHING_MODELS:
        return _ONE_M_WINDOW
    if match := _CLAUDE_ID.search(base):
        old_major, old_minor, old_family, family, major, minor = match.groups()
        if (major := major or old_major) is None:
            return _ONE_M_WINDOW
        version = (int(major), int(minor or old_minor or 0))
        windows = _LONG_CONTEXT[family or old_family]
        if version >= windows.native or (
            suffixed and windows.suffixed is not None and version >= windows.suffixed
        ):
            return _ONE_M_WINDOW
        return _STANDARD_WINDOW
    # A custom id that names a family gets 1M only when asked for it.
    if claude_model_family(base) in _LONG_CONTEXT:
        return _ONE_M_WINDOW if suffixed else _STANDARD_WINDOW
    return None


def _runs_one_m(model: str) -> bool:
    return claude_context_window_for_model(model) == _ONE_M_WINDOW


# A pure "selected model id -> context window tokens" lookup. The static
# ``claude_context_window_for_model`` is itself a valid resolver and is the
# default every usage producer falls back to when no configured override applies.
ClaudeContextWindowResolver = Callable[[str | None], int | None]


def configured_context_windows(
    models: Iterable[BackendModelOption],
    extra_models: Iterable[BackendModelOption],
) -> dict[str, int]:
    """Map configured model ids to their operator-declared context window.

    An entry's window also covers its equivalent ids in ``models`` merged with
    ``extra_models``. Built-in entries declare no window.
    """
    rows = link_equivalent_ids(
        merge_model_catalogue(list(models), list(extra_models)), _ALIAS_TARGETS
    )
    return {
        model_id.strip(): row.context_window
        for row in rows
        if row.context_window is not None
        for model_id in (row.id, *row.equivalent_ids)
    }


def resolve_claude_context_window(
    model: str | None, configured: Mapping[str, int]
) -> int | None:
    """``model``'s window: the one configured for that exact id, else the built-in one.

    ``None`` when neither knows the id.
    """
    if isinstance(model, str):
        window = configured.get(model.strip())
        if window is not None:
            return window
    return claude_context_window_for_model(model)


def make_context_window_resolver(
    models: Iterable[BackendModelOption],
    extra_models: Iterable[BackendModelOption],
) -> ClaudeContextWindowResolver:
    """A resolver bound to a configuration's declared custom windows."""
    configured = configured_context_windows(models, extra_models)
    if not configured:
        # No operator overrides -> the static resolver is exactly equivalent and
        # avoids an extra dict lookup on every usage update.
        return claude_context_window_for_model
    return lambda model: resolve_claude_context_window(model, configured)


def claude_default_model_id() -> str | None:
    for option in DEFAULT_CLAUDE_MODELS:
        if option.is_default:
            return option.id
    return None


def resolve_import_model_id(
    requested: str | None, default_model_id: str | None
) -> str | None:
    """Effective durable model for an imported thread.

    A non-blank request value wins (accepting both catalogue aliases and
    free-form ids, mirroring ``set_model``'s trim contract); otherwise the
    plugin's configured default. Returns ``None`` only when neither is set.
    """
    if isinstance(requested, str) and requested.strip():
        return requested.strip()
    return default_model_id


# Catalogue boundaries from the official changelog (anthropics/claude-code) and the CLI
# binaries; when the first build shipping a model follows a skipped version, the skipped
# version is the boundary. The introductions of Opus 4.8 (2.1.154) and Fable 5
# (2.1.170) have no boundary, so a CLI below them is still offered the model.

# `sonnet` becomes Sonnet 5.
SONNET5_MIN_CLI_VERSION: tuple[int, ...] = (2, 1, 197)
# `opus` becomes Opus 5.
OPUS5_MIN_CLI_VERSION: tuple[int, ...] = (2, 1, 219)
# `fable` becomes Fable 5.1.
FABLE51_MIN_CLI_VERSION: tuple[int, ...] = (2, 1, 257)
# `opus` becomes Opus 5.5.
OPUS55_MIN_CLI_VERSION: tuple[int, ...] = (2, 1, 279)
# `sonnet` becomes Sonnet 5.5.
SONNET55_MIN_CLI_VERSION: tuple[int, ...] = (2, 1, 284)
# `haiku` becomes Haiku 5.5.
HAIKU55_MIN_CLI_VERSION: tuple[int, ...] = (2, 1, 293)
# `fable` becomes Fable 5.2.
FABLE52_MIN_CLI_VERSION: tuple[int, ...] = (2, 1, 321)
# `opus` becomes Opus 5.6 and `sonnet` becomes Sonnet 5.6.
OPUS56_SONNET56_MIN_CLI_VERSION: tuple[int, ...] = (2, 1, 354)


class _ModelEpoch(NamedTuple):
    """What an alias swap looks like to CLI builds older than ``min_version``."""

    min_version: tuple[int, ...]
    """The first build without the rollback."""
    targets: Mapping[str, str]
    """What each affected alias runs on older builds. The alias takes that pinned
    model's label and the pin's row goes, so the default selection, an alias id,
    stays valid."""
    efforts: tuple[str, ...] | None = None
    """The affected alias's effort ladder there, if narrower. An empty one, for a
    model with no effort knob, also clears the default."""
    default_effort: str | None = None
    """The affected alias's default effort there, if different."""


# Newest first, applied cumulatively, so a build below several boundaries gets every
# rollback.
_CLAUDE_MODEL_EPOCHS: tuple[_ModelEpoch, ...] = (
    _ModelEpoch(
        min_version=OPUS56_SONNET56_MIN_CLI_VERSION,
        targets={"opus": "claude-opus-5-5", "sonnet": "claude-sonnet-5-5"},
    ),
    _ModelEpoch(
        min_version=FABLE52_MIN_CLI_VERSION,
        targets={"fable": "claude-fable-5-1"},
        default_effort="high",
    ),
    _ModelEpoch(
        min_version=HAIKU55_MIN_CLI_VERSION,
        targets={"haiku": "claude-haiku-4-5"},
        efforts=(),
    ),
    _ModelEpoch(
        min_version=SONNET55_MIN_CLI_VERSION,
        targets={"sonnet": "claude-sonnet-5"},
        # Sonnet 5 accepts the full ladder, as Sonnet 5.5 does, but defaults to high.
        default_effort="high",
    ),
    _ModelEpoch(
        min_version=OPUS55_MIN_CLI_VERSION,
        targets={"opus": "claude-opus-5"},
        # Opus 5 accepts the full ladder, as Opus 5.5 does, but defaults to high.
        default_effort="high",
    ),
    _ModelEpoch(
        min_version=FABLE51_MIN_CLI_VERSION,
        targets={"fable": "claude-fable-5"},
        # No `efforts`: Fable 5 accepts the full ladder, as Fable 5.1 does.
    ),
    _ModelEpoch(
        min_version=OPUS5_MIN_CLI_VERSION,
        targets={"opus": "claude-opus-4-8"},
        # No `efforts`: Opus 4.8 is in none of the capability lists, as Opus 5 is not.
    ),
    _ModelEpoch(
        min_version=SONNET5_MIN_CLI_VERSION,
        targets={"sonnet": "claude-sonnet-4-6"},
        # Sonnet 4.6 is in `xhigh_effort` but not `max_effort` (2.1.196 binary).
        efforts=tuple(level for level in CLAUDE_EFFORT_LEVELS if level != "xhigh"),
    ),
)


def _epochs_predating(version: tuple[int, ...] | None) -> Iterator[_ModelEpoch]:
    """The boundaries a build at ``version`` is older than, newest first."""
    if version is None:
        return iter(())
    return (epoch for epoch in _CLAUDE_MODEL_EPOCHS if version < epoch.min_version)


def claude_alias_targets(version: tuple[int, ...] | None) -> dict[str, str]:
    """The full id each family alias runs on a CLI at ``version``."""
    targets = _ALIAS_TARGETS.copy()
    for epoch in _epochs_predating(version):
        targets.update(epoch.targets)
    return targets


def _roll_back(
    rows: tuple[BackendModelOption, ...], epoch: _ModelEpoch
) -> tuple[BackendModelOption, ...]:
    """``rows`` as builds older than ``epoch.min_version`` see them."""
    pins = frozenset(epoch.targets.values())
    rolled: list[BackendModelOption] = []
    for option in rows:
        if option.id in pins:
            continue
        target = epoch.targets.get(option.id)
        if target is None:
            rolled.append(option)
            continue
        update: dict[str, str | list[str] | None] = {"label": _MODEL_LABELS[target]}
        if epoch.efforts is not None:
            update["supported_efforts"] = list(epoch.efforts)
            if not epoch.efforts:
                update["default_effort"] = None
        if epoch.default_effort is not None:
            update["default_effort"] = epoch.default_effort
        rolled.append(option.model_copy(update=update))
    return tuple(rolled)


def _with_one_m_rows(
    rows: tuple[BackendModelOption, ...], alias_targets: Mapping[str, str]
) -> Iterator[BackendModelOption]:
    """Follow each row whose model needs ``[1m]`` for 1M with its 1M-context row."""
    for option in rows:
        yield option
        model = alias_targets.get(option.id, option.id)
        if not _runs_one_m(model) and _runs_one_m(f"{model}{_ONE_M_SUFFIX}"):
            yield option.model_copy(
                update={
                    "id": f"{option.id}{_ONE_M_SUFFIX}",
                    "label": f"{option.label} (1M context)",
                    "description": f"{option.description}, long sessions",
                    "is_default": False,
                }
            )


def claude_models_for_version(
    version: tuple[int, ...] | None,
) -> tuple[BackendModelOption, ...]:
    """The model catalogue to offer a CLI at ``version``.

    ``version=None`` means detection failed (remote launch target, missing
    binary, unparsable output, ...) -- callers should treat that as "assume
    latest" and get the current catalogue.
    """
    rows = _CLAUDE_MODELS
    for epoch in _epochs_predating(version):
        rows = _roll_back(rows, epoch)
    return tuple(_with_one_m_rows(rows, claude_alias_targets(version)))


DEFAULT_CLAUDE_MODELS: tuple[BackendModelOption, ...] = claude_models_for_version(None)
_BUILTIN_MODEL_IDS: frozenset[str] = frozenset(opt.id for opt in DEFAULT_CLAUDE_MODELS)
