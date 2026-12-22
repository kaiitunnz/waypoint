"""The other ids that pick a catalogue row (``BackendModelOption.equivalent_ids``)."""

import pytest

from waypoint.backends.claude_code.models import (
    DEFAULT_CLAUDE_MODELS,
    OPUS56_SONNET56_MIN_CLI_VERSION,
)
from waypoint.backends.claude_code.plugin import (
    ClaudeCodePluginConfig,
    offered_claude_models,
    raise_for_unsupported_selection,
)
from waypoint.schemas import BackendModelOption, find_model_option

# Both `opus` forms, a full id, and a row the suffix matters for.
_PICKS = [
    "opus",
    "opus[1m]",
    "claude-opus-5-6",
    "claude-opus-5-6[1m]",
    "claude-opus-4-6",
    "claude-opus-4-6[1m]",
]

_OPERATOR_CONFIGS: list[dict] = [
    {},
    {"extra_models": [BackendModelOption(id="opus[1m]", label="Mine 1M")]},
    {"extra_models": [BackendModelOption(id="opus", label="Mine")]},
    {"extra_models": [BackendModelOption(id="claude-opus-5-6", label="Pinned")]},
    {"extra_models": [BackendModelOption(id="claude-opus-5-5[1m]", label="Mine")]},
    {"extra_models": [BackendModelOption(id="kimi-k3[1m]", label="Kimi")]},
    {"models": [BackendModelOption(id="opus[1m]", label="Only 1M")]},
    {
        "models": [
            BackendModelOption(id="opus", label="Opus"),
            BackendModelOption(id="opus[1m]", label="Opus 1M"),
        ]
    },
]


def _offered(
    monkeypatch: pytest.MonkeyPatch,
    version: tuple[int, ...] | None,
    **config,
) -> list[BackendModelOption]:
    monkeypatch.setattr(
        "waypoint.backends.claude_code.plugin.detect_claude_cli_version",
        lambda binary, launch_target: version,
    )
    models, _ = offered_claude_models(ClaudeCodePluginConfig(**config), "claude", None)
    return models


def _picked(models: list[BackendModelOption], model_id: str) -> str | None:
    option = find_model_option(models, model_id)
    return option.id if option else None


def _row(models: list[BackendModelOption], model_id: str) -> BackendModelOption:
    option = find_model_option(models, model_id)
    assert option is not None, model_id
    return option


@pytest.mark.parametrize(
    ("row", "equivalent"),
    [
        ("opus", ["opus[1m]", "claude-opus-5-6", "claude-opus-5-6[1m]"]),
        ("sonnet", ["sonnet[1m]", "claude-sonnet-5-6", "claude-sonnet-5-6[1m]"]),
        ("fable", ["fable[1m]", "claude-fable-5-2", "claude-fable-5-2[1m]"]),
        ("haiku", ["haiku[1m]", "claude-haiku-5-5", "claude-haiku-5-5[1m]"]),
        ("claude-opus-5-5", ["claude-opus-5-5[1m]"]),
        ("claude-opus-4-6", []),
        ("claude-opus-4-6[1m]", []),
        ("claude-haiku-4-5", []),
    ],
)
def test_current_rows(
    monkeypatch: pytest.MonkeyPatch, row: str, equivalent: list[str]
) -> None:
    models = _offered(monkeypatch, OPUS56_SONNET56_MIN_CLI_VERSION)
    assert _row(models, row).equivalent_ids == equivalent


@pytest.mark.parametrize(
    ("version", "pick", "row"),
    [
        # An older CLI's alias picks the pin the epoch drops.
        ((2, 1, 353), "claude-opus-5-5", "opus"),
        ((2, 1, 353), "claude-opus-5-5[1m]", "opus"),
        ((2, 1, 353), "claude-opus-5-6", None),
        ((2, 1, 292), "claude-haiku-4-5", "haiku"),
        ((2, 1, 196), "claude-sonnet-4-6", "sonnet"),
        ((2, 1, 196), "claude-sonnet-4-6[1m]", "sonnet[1m]"),
        ((2, 1, 196), "sonnet[1m]", "sonnet[1m]"),
        (OPUS56_SONNET56_MIN_CLI_VERSION, "claude-opus-5-5", "claude-opus-5-5"),
        (OPUS56_SONNET56_MIN_CLI_VERSION, "sonnet[1m]", "sonnet"),
    ],
)
def test_a_saved_pick_finds_its_row(
    monkeypatch: pytest.MonkeyPatch,
    version: tuple[int, ...],
    pick: str,
    row: str | None,
) -> None:
    assert _picked(_offered(monkeypatch, version), pick) == row


@pytest.mark.parametrize("config", _OPERATOR_CONFIGS)
@pytest.mark.parametrize(
    "version", [None, (2, 1, 196), (2, 1, 292), (2, 1, 353), (2, 1, 354)]
)
def test_no_row_claims_an_id_another_row_has(
    monkeypatch: pytest.MonkeyPatch,
    version: tuple[int, ...] | None,
    config: dict,
) -> None:
    models = _offered(monkeypatch, version, **config)
    ids = [option.id for option in models]
    claimed = [alt for option in models for alt in option.equivalent_ids]

    assert len(ids) == len(set(ids))
    assert not set(claimed) & set(ids)
    assert len(claimed) == len(set(claimed)), claimed


@pytest.mark.parametrize("config", _OPERATOR_CONFIGS[:6])
def test_every_saved_form_still_finds_a_row(
    monkeypatch: pytest.MonkeyPatch, config: dict
) -> None:
    models = _offered(monkeypatch, None, **config)
    assert [pick for pick in _PICKS if find_model_option(models, pick) is None] == []


def test_an_operator_1m_entry_is_its_own_row_and_wins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mine = BackendModelOption(id="opus[1m]", label="Mine 1M", supported_efforts=["low"])
    models = _offered(monkeypatch, None, extra_models=[mine])

    assert [option.id for option in models][:2] == ["opus", "opus[1m]"]
    assert _row(models, "opus[1m]").label == "Mine 1M"
    assert _row(models, "claude-opus-5-6[1m]").label == "Mine 1M"
    assert _row(models, "opus").label == "Opus 5.6"
    assert _row(models, "claude-opus-5-6").label == "Opus 5.6"


def test_an_operator_alias_override_covers_the_suffixed_pick(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mine = BackendModelOption(id="opus", label="Mine", supported_efforts=["low"])
    models = _offered(monkeypatch, None, extra_models=[mine])

    assert _picked(models, "opus[1m]") == "opus"
    with pytest.raises(ValueError, match="does not support effort 'high'"):
        raise_for_unsupported_selection(models, None, "opus[1m]", "high")


def test_a_replaced_catalogue_with_only_the_1m_entry_serves_the_bare_pick(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    models = _offered(
        monkeypatch, None, models=[BackendModelOption(id="opus[1m]", label="Only")]
    )
    assert _picked(models, "opus") == "opus[1m]"


def test_custom_ids_are_left_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    custom = BackendModelOption(id="kimi-k3[1m]", label="Kimi")
    models = _offered(monkeypatch, None, extra_models=[custom])

    assert models[-1].id == "kimi-k3[1m]"
    assert models[-1].equivalent_ids == []
    assert find_model_option(models, "kimi-k3") is None


def test_the_built_in_catalogue_itself_is_unlinked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Links depend on the operator's rows, so they are added when the offering is.
    assert all(not option.equivalent_ids for option in DEFAULT_CLAUDE_MODELS)
    assert any(option.equivalent_ids for option in _offered(monkeypatch, None))


def test_effort_is_validated_against_the_row_a_saved_pick_finds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    models = _offered(monkeypatch, (2, 1, 292))

    with pytest.raises(ValueError, match="claude-haiku-4-5"):
        raise_for_unsupported_selection(models, (2, 1, 292), "claude-haiku-4-5", "low")
    raise_for_unsupported_selection(models, (2, 1, 292), "opus[1m]", "max")


def test_find_model_option_without_a_pick() -> None:
    assert find_model_option(list(DEFAULT_CLAUDE_MODELS), None) is None
