import pytest

from waypoint.backends.claude_code.models import (
    CLAUDE_MODEL_ALIASES,
    DEFAULT_CLAUDE_MODELS,
    claude_context_window_for_model,
    claude_model_family,
    normalize_claude_model_id,
)

# Each listed model's window without and with `[1m]`.
_WINDOWS = [
    ("opus", 1_000_000, 1_000_000),
    ("sonnet", 1_000_000, 1_000_000),
    ("fable", 1_000_000, 1_000_000),
    ("haiku", 1_000_000, 1_000_000),
    ("claude-opus-5-5", 1_000_000, 1_000_000),
    ("claude-opus-5", 1_000_000, 1_000_000),
    ("claude-opus-4-8", 1_000_000, 1_000_000),
    ("claude-opus-4-7", 1_000_000, 1_000_000),
    ("claude-opus-4-6", 200_000, 1_000_000),
    ("claude-opus-4-5", 200_000, 200_000),
    ("claude-sonnet-5-5", 1_000_000, 1_000_000),
    ("claude-sonnet-5", 1_000_000, 1_000_000),
    ("claude-sonnet-4-6", 200_000, 1_000_000),
    ("claude-sonnet-4-5", 200_000, 1_000_000),
    ("claude-fable-5-1", 1_000_000, 1_000_000),
    ("claude-fable-5", 1_000_000, 1_000_000),
    ("claude-haiku-4-5", 200_000, 200_000),
]


@pytest.mark.parametrize(("model", "bare", "suffixed"), _WINDOWS)
def test_listed_model_windows(model: str, bare: int, suffixed: int) -> None:
    assert claude_context_window_for_model(model) == bare
    assert claude_context_window_for_model(f"{model}[1m]") == suffixed


def test_every_listed_model_has_an_expected_window() -> None:
    listed = {option.id.removesuffix("[1m]") for option in DEFAULT_CLAUDE_MODELS}
    assert listed == {model for model, _, _ in _WINDOWS}


@pytest.mark.parametrize(
    ("model", "window"),
    [
        # Bedrock, Vertex, gateway and release-dated spellings.
        ("us.anthropic.claude-opus-4-8-v1:0", 1_000_000),
        ("claude-opus-4-8@20260101", 1_000_000),
        ("claude-opus-4-8-20260101", 1_000_000),
        ("us.anthropic.claude-opus-4-6-v1", 200_000),
        ("claude-opus-4-6@20260101", 200_000),
        ("claude-opus-4-6-20260101", 200_000),
        ("us.anthropic.claude-sonnet-5-v1:0", 1_000_000),
        ("claude-sonnet-5@20260101", 1_000_000),
        ("claude-sonnet-5-20260101", 1_000_000),
        ("us.anthropic.claude-sonnet-4-6", 200_000),
        ("claude-sonnet-4-5@20250929", 200_000),
        ("claude-sonnet-4-5-20250929", 200_000),
        ("claude-sonnet-4-5-20250929[1m]", 1_000_000),
        ("us.anthropic.claude-haiku-5-5", 1_000_000),
        ("claude-haiku-5-5@20261007", 1_000_000),
        ("claude-haiku-5-5-20261007", 1_000_000),
        ("us.anthropic.claude-haiku-4-5-20251001-v1:0", 200_000),
        ("claude-haiku-4-5@20251001", 200_000),
        ("claude-haiku-4-5-20251001", 200_000),
        (" claude-haiku-4-5-20251001[1m] ", 200_000),
        ("anthropic/claude-haiku-4.5", 200_000),
        ("claude-3-5-haiku-20241022", 200_000),
        ("claude-3-7-sonnet-latest", 200_000),
        ("claude-opus-4-20250514", 200_000),
    ],
)
def test_provider_spellings_read_their_models_window(model: str, window: int) -> None:
    assert claude_context_window_for_model(model) == window


@pytest.mark.parametrize(
    "model",
    [
        "claude-opus-9-9",
        "claude-sonnet-6",
        "claude-fable-7-1",
        "claude-haiku-latest",
        "claude-sonnet-latest",
        "opusplan",
    ],
)
def test_newer_and_unversioned_claude_ids_count_as_1m(model: str) -> None:
    assert claude_context_window_for_model(model) == 1_000_000


@pytest.mark.parametrize(
    ("model", "window"),
    [
        ("my-sonnet-gateway", 200_000),
        ("my-sonnet-gateway[1m]", 1_000_000),
        ("claude-mythos-5-2", None),
        ("kimi-k3[1m]", None),
        ("", None),
        (None, None),
    ],
)
def test_ids_outside_the_claude_families(model: str | None, window: int | None) -> None:
    assert claude_context_window_for_model(model) == window


@pytest.mark.parametrize(
    ("model", "family"),
    [
        ("claude-sonnet-4-5", "sonnet"),
        ("claude-opus-5", "opus"),
        ("claude-opus-5-6", "opus"),
        ("claude-sonnet-5-6", "sonnet"),
        ("claude-haiku-4-5-20251001", "haiku"),
        ("claude-haiku-5-5", "haiku"),
        ("claude-fable-5-1", "fable"),
        ("claude-fable-5-2", "fable"),
    ],
)
def test_concrete_ids_resolve_to_family(model: str, family: str) -> None:
    assert normalize_claude_model_id(model) == family
    assert claude_model_family(model) == family


@pytest.mark.parametrize(
    ("model", "normalized"),
    [
        ("claude-opus-5[1m]", "opus[1m]"),
        ("claude-opus-4-8[1m]", "opus[1m]"),
        ("claude-sonnet-5[1m]", "sonnet[1m]"),
        ("claude-fable-5[1m]", "fable[1m]"),
        ("claude-haiku-4-5[1m]", "haiku"),
    ],
)
def test_normalize_keeps_the_suffix_where_the_alias_takes_one(
    model: str, normalized: str
) -> None:
    assert normalize_claude_model_id(model) == normalized
    assert claude_model_family(model) == normalized.removesuffix("[1m]")


@pytest.mark.parametrize("model", ["gpt-4o[1m]", "weird[1m]"])
def test_1m_suffix_on_garbage_still_passes_through(model: str) -> None:
    assert normalize_claude_model_id(model) == model
    assert claude_context_window_for_model(model) is None


@pytest.mark.parametrize(
    ("model", "window"),
    [("claude-sonnet-9", 1_000_000), ("some-sonnet-thing", 200_000)],
)
def test_forward_unknown_but_familyish_ids_infer_family(
    model: str, window: int
) -> None:
    assert claude_model_family(model) == "sonnet"
    assert claude_context_window_for_model(model) == window


@pytest.mark.parametrize("model", ["gpt-4o", "random"])
def test_genuine_garbage_passes_through_unresolved(model: str) -> None:
    assert normalize_claude_model_id(model) == model
    assert claude_context_window_for_model(model) is None


def test_every_alias_normalizes_to_its_mapped_family() -> None:
    for concrete_id, family in CLAUDE_MODEL_ALIASES.items():
        assert normalize_claude_model_id(concrete_id) == family
