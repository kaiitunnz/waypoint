"""Unit tests for the version-gated claude_code model offering.

Distinct from test_claude_models_resolution.py, which covers the
Phase 1 resolution layer (normalize/family/context-window) that stays full
and version-independent. This file covers claude_models_for_version, which
decides which *offering* (subset/labels) a given CLI build should see.
"""

import logging

import pytest

from waypoint.backends.claude_code.models import (
    CLAUDE_EFFORT_LEVELS,
    DEFAULT_CLAUDE_MODELS,
    OPUS56_SONNET56_MIN_CLI_VERSION,
    SONNET5_MIN_CLI_VERSION,
    claude_models_for_version,
    merge_model_catalogue,
    overridden_builtin_ids,
)
from waypoint.backends.claude_code.plugin import (
    ClaudeCodePluginConfig,
    offered_claude_models,
)
from waypoint.schemas import BackendModelOption

FULL = list(CLAUDE_EFFORT_LEVELS)
NO_XHIGH = ["low", "medium", "high", "max"]

# One row per model that runs 1M anyway; a second, `[1m]`, row where the suffix
# changes the window.
CURRENT_IDS = [
    "opus",
    "sonnet",
    "fable",
    "haiku",
    "claude-opus-5-5",
    "claude-opus-5",
    "claude-opus-4-8",
    "claude-opus-4-7",
    "claude-opus-4-6",
    "claude-opus-4-6[1m]",
    "claude-opus-4-5",
    "claude-sonnet-5-5",
    "claude-sonnet-5",
    "claude-sonnet-4-6",
    "claude-sonnet-4-6[1m]",
    "claude-sonnet-4-5",
    "claude-sonnet-4-5[1m]",
    "claude-fable-5-1",
    "claude-fable-5",
    "claude-haiku-4-5",
]


def _by_id(models: tuple, model_id: str):
    return next(opt for opt in models if opt.id == model_id)


def _ids(models) -> list[str]:
    return [opt.id for opt in models]


@pytest.mark.parametrize("version", [None, OPUS56_SONNET56_MIN_CLI_VERSION, (2, 2, 0)])
def test_current_offering_for_none_or_recent_version(version) -> None:
    models = claude_models_for_version(version)

    assert models == DEFAULT_CLAUDE_MODELS
    assert _ids(models) == CURRENT_IDS
    assert [opt.id for opt in models if opt.is_default] == ["opus"]
    assert {opt.id for opt in models if "(1M context)" in opt.label} == {
        "claude-opus-4-6[1m]",
        "claude-sonnet-4-6[1m]",
        "claude-sonnet-4-5[1m]",
    }
    assert _by_id(models, "claude-haiku-4-5").supported_efforts == []


# What each family alias shows at both sides of every boundary: its label, effort
# ladder and default.
_OPUS_56 = ("Opus 5.6", FULL, "medium")
_OPUS_55 = ("Opus 5.5", FULL, "medium")
_OPUS_5 = ("Opus 5", FULL, "high")
_OPUS_48 = ("Opus 4.8", FULL, "high")
_SONNET_56 = ("Sonnet 5.6", FULL, "medium")
_SONNET_55 = ("Sonnet 5.5", FULL, "medium")
_SONNET_5 = ("Sonnet 5", FULL, "high")
_SONNET_46 = ("Sonnet 4.6", NO_XHIGH, "high")
_FABLE_52 = ("Fable 5.2", FULL, "medium")
_FABLE_51 = ("Fable 5.1", FULL, "high")
_FABLE_5 = ("Fable 5", FULL, "high")
_HAIKU_55 = ("Haiku 5.5", FULL, "medium")
_HAIKU_45: tuple[str, list[str], None] = ("Haiku 4.5", [], None)


@pytest.mark.parametrize(
    ("version", "opus", "sonnet", "fable", "haiku"),
    [
        ((2, 1, 354), _OPUS_56, _SONNET_56, _FABLE_52, _HAIKU_55),
        ((2, 1, 353), _OPUS_55, _SONNET_55, _FABLE_52, _HAIKU_55),
        ((2, 1, 321), _OPUS_55, _SONNET_55, _FABLE_52, _HAIKU_55),
        ((2, 1, 320), _OPUS_55, _SONNET_55, _FABLE_51, _HAIKU_55),
        ((2, 1, 293), _OPUS_55, _SONNET_55, _FABLE_51, _HAIKU_55),
        ((2, 1, 292), _OPUS_55, _SONNET_55, _FABLE_51, _HAIKU_45),
        ((2, 1, 284), _OPUS_55, _SONNET_55, _FABLE_51, _HAIKU_45),
        ((2, 1, 283), _OPUS_55, _SONNET_5, _FABLE_51, _HAIKU_45),
        ((2, 1, 279), _OPUS_55, _SONNET_5, _FABLE_51, _HAIKU_45),
        ((2, 1, 278), _OPUS_5, _SONNET_5, _FABLE_51, _HAIKU_45),
        ((2, 1, 257), _OPUS_5, _SONNET_5, _FABLE_51, _HAIKU_45),
        ((2, 1, 256), _OPUS_5, _SONNET_5, _FABLE_5, _HAIKU_45),
        ((2, 1, 219), _OPUS_5, _SONNET_5, _FABLE_5, _HAIKU_45),
        ((2, 1, 218), _OPUS_48, _SONNET_5, _FABLE_5, _HAIKU_45),
        ((2, 1, 197), _OPUS_48, _SONNET_5, _FABLE_5, _HAIKU_45),
        ((2, 1, 196), _OPUS_48, _SONNET_46, _FABLE_5, _HAIKU_45),
    ],
)
def test_rollbacks_apply_cumulatively_at_each_boundary(
    version, opus, sonnet, fable, haiku
) -> None:
    # Each boundary is inclusive of its own epoch; a build below several gets every
    # rollback.
    models = claude_models_for_version(version)
    for model_id, expected in [
        ("opus", opus),
        ("sonnet", sonnet),
        ("fable", fable),
        ("haiku", haiku),
    ]:
        option = _by_id(models, model_id)
        shown = (option.label, option.supported_efforts, option.default_effort)
        assert shown == expected, model_id


@pytest.mark.parametrize(
    ("version", "absent", "present"),
    [
        ((2, 1, 353), ["claude-opus-5-5", "claude-sonnet-5-5"], ["claude-opus-5"]),
        ((2, 1, 320), ["claude-fable-5-1"], ["claude-fable-5"]),
        ((2, 1, 292), ["claude-haiku-4-5"], ["claude-fable-5"]),
        ((2, 1, 283), ["claude-sonnet-5"], ["claude-sonnet-4-6"]),
        ((2, 1, 278), ["claude-opus-5"], ["claude-opus-4-8"]),
        ((2, 1, 256), ["claude-fable-5"], []),
        ((2, 1, 218), ["claude-opus-4-8"], ["claude-opus-4-7"]),
        ((2, 1, 196), ["claude-sonnet-4-6"], ["claude-sonnet-4-5"]),
    ],
)
def test_rollbacks_drop_the_pin_the_alias_makes_redundant(
    version, absent: list[str], present: list[str]
) -> None:
    ids = set(_ids(claude_models_for_version(version)))

    for model_id in absent:
        assert model_id not in ids
        assert f"{model_id}[1m]" not in ids
        assert model_id in CURRENT_IDS
    assert set(present) <= ids


def test_sonnet_keeps_its_1m_row_where_the_alias_runs_sonnet_4_6() -> None:
    older = claude_models_for_version((2, 1, 196))
    assert _ids(older)[:3] == ["opus", "sonnet", "sonnet[1m]"]
    assert _by_id(older, "sonnet[1m]").label == "Sonnet 4.6 (1M context)"
    assert _by_id(older, "sonnet[1m]").supported_efforts == NO_XHIGH

    assert "sonnet[1m]" not in _ids(claude_models_for_version((2, 1, 197)))


_BOUNDARY_VERSIONS = [
    (2, 0, 0),
    (2, 1, 196),
    (2, 1, 218),
    (2, 1, 256),
    (2, 1, 278),
    (2, 1, 283),
    (2, 1, 292),
    (2, 1, 320),
    (2, 1, 353),
    OPUS56_SONNET56_MIN_CLI_VERSION,
]


@pytest.mark.parametrize("version", _BOUNDARY_VERSIONS)
def test_every_offering_keeps_the_current_order_with_one_default(version) -> None:
    # A rollback may drop a redundant pin, so an older offering is a subset of the
    # current one, never reordered, with exactly one default. A `[1m]` row follows
    # its base.
    offering = claude_models_for_version(version)
    bare = [opt.id for opt in offering if not opt.id.endswith("[1m]")]
    current = [model_id for model_id in CURRENT_IDS if not model_id.endswith("[1m]")]

    assert bare == [model_id for model_id in current if model_id in bare]
    ids = _ids(offering)
    for index, model_id in enumerate(ids):
        if model_id.endswith("[1m]"):
            assert ids[index - 1] == model_id.removesuffix("[1m]")
    assert sum(opt.is_default for opt in offering) == 1


@pytest.mark.parametrize("version", _BOUNDARY_VERSIONS)
def test_no_offering_lists_a_label_twice(version) -> None:
    # Below 2.1.219 the `opus` alias is itself labelled "Opus 4.8"; likewise `sonnet`
    # below 2.1.197.
    labels = [opt.label for opt in claude_models_for_version(version)]
    assert len(labels) == len(set(labels)), sorted(
        label for label in labels if labels.count(label) > 1
    )


# --- pinned legacy models -------------------------------------------------


_LEGACY_IDS = (
    "claude-opus-5-5",
    "claude-sonnet-5-5",
    "claude-opus-5",
    "claude-opus-4-8",
    "claude-opus-4-7",
    "claude-opus-4-6",
    "claude-opus-4-5",
    "claude-sonnet-5",
    "claude-sonnet-4-6",
    "claude-sonnet-4-5",
    "claude-fable-5-1",
    "claude-fable-5",
    "claude-haiku-4-5",
)


@pytest.mark.parametrize("model_id", _LEGACY_IDS)
def test_reachable_legacy_models_are_offered(model_id: str) -> None:
    assert _by_id(DEFAULT_CLAUDE_MODELS, model_id).id == model_id


@pytest.mark.parametrize(
    "model_id",
    # Remapped to Opus 5, retired, and internal picker keys.
    ["claude-opus-4-1", "claude-3-5-haiku", "opus48", "opus47", "sonnet46"],
)
def test_unreachable_models_and_internal_picker_keys_are_not_offered(
    model_id: str,
) -> None:
    assert all(opt.id != model_id for opt in DEFAULT_CLAUDE_MODELS)


@pytest.mark.parametrize(
    "model_id", [i for i in _LEGACY_IDS if i != "claude-haiku-4-5"]
)
def test_legacy_models_forward_effort_unvalidated(model_id: str) -> None:
    # The CLI accepts any --effort, so a narrower list would only narrow Waypoint.
    assert _by_id(DEFAULT_CLAUDE_MODELS, model_id).supported_efforts is None


def test_extra_appends_when_the_epoch_already_dropped_that_pin() -> None:
    # The pin is gone from the gated base, so an entry reusing its id appends.
    gated = claude_models_for_version((2, 1, 218))
    assert all(opt.id != "claude-opus-4-8" for opt in gated)

    extra = BackendModelOption(id="claude-opus-4-8", label="Opus 4.8 (mine)")
    merged = merge_model_catalogue(list(gated), [extra])

    assert len(merged) == len(gated) + 1
    assert merged[-1] is extra
    # Collision detection reads the ungated built-in set.
    assert overridden_builtin_ids([extra]) == ["claude-opus-4-8"]


def test_legacy_models_are_visible() -> None:
    assert all(not opt.hidden for opt in DEFAULT_CLAUDE_MODELS)


# --- merge_model_catalogue ------------------------------------------------


def test_merge_appends_net_new_in_declared_order() -> None:
    base = list(DEFAULT_CLAUDE_MODELS)
    extra = [
        BackendModelOption(id="kimi-k3[1m]", label="Kimi K3 (1M context)"),
        BackendModelOption(id="gw-mini", label="Gateway Mini"),
    ]
    merged = merge_model_catalogue(base, extra)
    assert [opt.id for opt in merged] == (
        [opt.id for opt in base] + ["kimi-k3[1m]", "gw-mini"]
    )


def test_merge_replaces_colliding_id_in_place() -> None:
    base = list(DEFAULT_CLAUDE_MODELS)
    sonnet_index = next(i for i, opt in enumerate(base) if opt.id == "sonnet")
    replacement = BackendModelOption(id="sonnet", label="Sonnet (relabeled)")
    merged = merge_model_catalogue(base, [replacement])

    assert len(merged) == len(base)
    assert [opt.id for opt in merged] == [opt.id for opt in base]
    assert merged[sonnet_index] is replacement
    assert merged[sonnet_index].label == "Sonnet (relabeled)"


def test_merge_empty_extra_is_noop() -> None:
    base = list(DEFAULT_CLAUDE_MODELS)
    merged = merge_model_catalogue(base, [])
    assert merged == base
    assert merged is not base  # a fresh list, not the caller's


# --- overridden_builtin_ids ----------------------------------------------


def test_overridden_builtin_ids_returns_only_colliding() -> None:
    extra = [
        BackendModelOption(id="sonnet", label="X"),
        BackendModelOption(id="kimi-k3[1m]", label="Y"),
        BackendModelOption(id="opus", label="Z"),
    ]
    assert overridden_builtin_ids(extra) == ["sonnet", "opus"]


def test_config_logs_override_line(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="waypoint.backends.claude_code"):
        ClaudeCodePluginConfig(
            extra_models=[BackendModelOption(id="sonnet", label="Relabeled")]
        )
    assert "sonnet" in caplog.text
    assert "overrides a built-in" in caplog.text


# --- offered_claude_models with extra_models ------------------------------


def test_offered_appends_extras_and_keeps_version_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "waypoint.backends.claude_code.plugin.detect_claude_cli_version",
        lambda binary, launch_target: SONNET5_MIN_CLI_VERSION,
    )
    config = ClaudeCodePluginConfig(
        extra_models=[
            BackendModelOption(id="kimi-k3[1m]", label="Kimi K3 (1M context)")
        ]
    )

    models, version = offered_claude_models(config, "claude", None)

    # Extras append after the gated base, not the current-epoch catalogue.
    assert version == SONNET5_MIN_CLI_VERSION
    gated = [opt.id for opt in claude_models_for_version(SONNET5_MIN_CLI_VERSION)]
    ids = [opt.id for opt in models]
    assert ids[: len(gated)] == gated
    assert ids[-1] == "kimi-k3[1m]"


def test_offered_merges_extras_on_explicit_models_with_none_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_detect(binary: str, launch_target: object) -> tuple[int, ...] | None:
        raise AssertionError("explicit models opt out of version detection")

    monkeypatch.setattr(
        "waypoint.backends.claude_code.plugin.detect_claude_cli_version", fail_detect
    )
    config = ClaudeCodePluginConfig(
        models=[BackendModelOption(id="only-model", label="Only")],
        extra_models=[
            BackendModelOption(id="kimi-k3[1m]", label="Kimi K3 (1M context)")
        ],
    )

    models, version = offered_claude_models(config, "claude", None)

    assert version is None
    assert [opt.id for opt in models] == ["only-model", "kimi-k3[1m]"]
