import pytest

from waypoint.backends.claude_code.models import (
    claude_context_window_for_model,
    is_claude_plan_switching_model,
    map_observed_model_id,
    observe_claude_model,
)


@pytest.mark.parametrize(
    ("concrete", "expected"),
    [
        # Current-epoch alias targets have no pinned entry -> map to the alias.
        ("claude-opus-5-6", "opus"),
        ("claude-sonnet-5-6", "sonnet"),
        ("claude-haiku-5-5", "haiku"),
        ("claude-fable-5-2", "fable"),
        ("claude-fable-5-2[1m]", "fable"),
        ("claude-fable-5-1", "claude-fable-5-1"),
        # Pinned legacy ids keep their distinct identity (checked before alias).
        ("claude-opus-5-5", "claude-opus-5-5"),
        ("claude-sonnet-5-5", "claude-sonnet-5-5"),
        ("claude-opus-5", "claude-opus-5"),
        ("claude-sonnet-5", "claude-sonnet-5"),
        ("claude-opus-4-8", "claude-opus-4-8"),
        ("claude-sonnet-4-6", "claude-sonnet-4-6"),
        # The [1m] suffix is stripped from the stored base either way.
        ("claude-opus-5-6[1m]", "opus"),
        ("claude-opus-5-5[1m]", "claude-opus-5-5"),
        ("claude-opus-5[1m]", "claude-opus-5"),
        ("claude-sonnet-5-6[1m]", "sonnet"),
        ("claude-sonnet-5-5[1m]", "claude-sonnet-5-5"),
        ("claude-sonnet-5[1m]", "claude-sonnet-5"),
        ("claude-opus-4-8[1m]", "claude-opus-4-8"),
        # A release-dated id is the catalogued model without its date.
        ("claude-haiku-4-5", "claude-haiku-4-5"),
        ("claude-haiku-4-5-20251001", "claude-haiku-4-5"),
        ("claude-haiku-5-5-20261007", "haiku"),
        ("claude-opus-4-5-20251101", "claude-opus-4-5"),
        ("claude-sonnet-4-5-20250929[1m]", "claude-sonnet-4-5"),
        ("claude-opus-9-9-20270101", "claude-opus-9-9-20270101"),
        # Unknown ids round-trip unchanged (picker shows a Custom entry).
        ("claude-opus-9", "claude-opus-9"),
        ("", None),
        (None, None),
    ],
)
def test_map_observed_model_id(concrete: str | None, expected: str | None) -> None:
    assert map_observed_model_id(concrete) == expected


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("opusplan", True),
        ("opusplan[1m]", True),
        ("OpusPlan", True),
        ("opus", False),
        ("claude-opus-5", False),
        (None, False),
    ],
)
def test_is_plan_switching(model: str | None, expected: bool) -> None:
    assert is_claude_plan_switching_model(model) is expected


def test_alias_resolution_first_reply_no_toast() -> None:
    # select opus[1m], first reply runs claude-opus-5-6 -> same model, just resolved.
    obs = observe_claude_model("claude-opus-5-6", "opus[1m]", prev_base=None)
    assert obs is not None
    assert obs.resolved_base == "opus"
    assert obs.adopt_selection is None
    assert obs.reason is None


def test_first_reply_intra_family_fallback_adopts_and_toasts() -> None:
    # select opus (Opus 5.6), first reply runs Opus 4.8 -> a real fallback.
    obs = observe_claude_model("claude-opus-4-8", "opus", prev_base=None)
    assert obs is not None
    assert obs.resolved_base == "claude-opus-4-8"
    assert obs.adopt_selection == "claude-opus-4-8"
    assert obs.reason == "initial_mismatch"


@pytest.mark.parametrize(
    ("concrete", "selection"),
    [
        # A CLI older than the alias's current model, picked with or without `[1m]`.
        ("claude-opus-5", "opus[1m]"),
        ("claude-sonnet-5", "sonnet[1m]"),
        ("claude-fable-5-1", "fable[1m]"),
        ("claude-opus-5-5", "opus"),
        ("claude-sonnet-5-5", "sonnet[1m]"),
        # A full-id pick that another model answers.
        ("claude-opus-5-5", "claude-opus-5-6[1m]"),
    ],
)
def test_another_1m_model_is_adopted_without_the_suffix(
    concrete: str, selection: str
) -> None:
    obs = observe_claude_model(concrete, selection, prev_base=None)
    assert obs is not None
    assert obs.resolved_base == concrete
    assert obs.adopt_selection == concrete
    assert obs.reason == "initial_mismatch"
    assert claude_context_window_for_model(obs.adopt_selection) == 1_000_000


@pytest.mark.parametrize(
    ("concrete", "selection", "adopted", "window"),
    [
        ("claude-opus-4-6", "opus[1m]", "claude-opus-4-6[1m]", 1_000_000),
        ("claude-sonnet-4-6", "sonnet[1m]", "claude-sonnet-4-6[1m]", 1_000_000),
        ("claude-sonnet-4-5", "sonnet[1m]", "claude-sonnet-4-5[1m]", 1_000_000),
        ("claude-sonnet-4-6", "sonnet", "claude-sonnet-4-6", 200_000),
        ("claude-opus-4-5", "opus[1m]", "claude-opus-4-5", 200_000),
    ],
)
def test_the_suffix_is_kept_where_it_changes_the_window(
    concrete: str, selection: str, adopted: str, window: int
) -> None:
    obs = observe_claude_model(concrete, selection, prev_base=None)
    assert obs is not None
    assert obs.adopt_selection == adopted
    assert claude_context_window_for_model(obs.adopt_selection) == window


def test_first_reply_family_mismatch() -> None:
    obs = observe_claude_model("claude-sonnet-5-6", "opus[1m]", prev_base=None)
    assert obs is not None
    assert obs.resolved_base == "sonnet"
    assert obs.adopt_selection == "sonnet"
    assert obs.reason == "initial_mismatch"


def test_mid_session_switch_toasts_and_marks() -> None:
    obs = observe_claude_model("claude-sonnet-5-6", "opus", prev_base="opus")
    assert obs is not None
    assert obs.resolved_base == "sonnet"
    assert obs.adopt_selection == "sonnet"
    assert obs.reason == "switch"


def test_stable_model_no_notice() -> None:
    obs = observe_claude_model("claude-opus-5-6", "opus", prev_base="opus")
    assert obs is not None
    assert obs.resolved_base == "opus"
    assert obs.adopt_selection is None
    assert obs.reason is None


def test_no_selection_adopts_without_toast() -> None:
    # No explicit selection (agent default) -> fill in the actual model, no alarm.
    obs = observe_claude_model("claude-opus-5-6", None, prev_base=None)
    assert obs is not None
    assert obs.resolved_base == "opus"
    assert obs.adopt_selection == "opus"
    assert obs.reason is None


def test_custom_gateway_model_is_not_observed() -> None:
    # A custom selection's gateway id must be left untouched.
    assert observe_claude_model("kimi-k3-0711", "kimi-k3[1m]", prev_base=None) is None
    # Even a Claude concrete id is left alone under a custom selection.
    assert observe_claude_model("claude-opus-5", "kimi-k3[1m]", prev_base=None) is None
    # A non-Claude concrete id under a Claude selection is also ignored.
    assert observe_claude_model("kimi-k3-0711", "opus", prev_base=None) is None


def test_uncatalogued_claude_model_still_observed() -> None:
    obs = observe_claude_model("claude-opus-9", "opus", prev_base=None)
    assert obs is not None
    assert obs.resolved_base == "claude-opus-9"
    assert obs.adopt_selection == "claude-opus-9"
    assert obs.reason == "initial_mismatch"


@pytest.mark.parametrize(
    ("concrete", "adopted"),
    [("claude-haiku-5-5", "haiku"), ("claude-haiku-4-5", "claude-haiku-4-5")],
)
def test_one_m_not_reattached_for_family_without_variant(
    concrete: str, adopted: str
) -> None:
    # haiku has no [1m] catalogue entry; the suffix must resolve away.
    obs = observe_claude_model(concrete, "opus[1m]", prev_base="opus")
    assert obs is not None
    assert obs.resolved_base == adopted
    assert obs.adopt_selection == adopted


@pytest.mark.parametrize(
    ("concrete", "selection", "window"),
    [
        ("claude-haiku-5-5", "haiku", 1_000_000),
        ("claude-haiku-4-5-20251001", "claude-haiku-4-5", 200_000),
    ],
)
def test_haiku_run_keeps_the_selection(
    concrete: str, selection: str, window: int
) -> None:
    obs = observe_claude_model(concrete, selection, prev_base=None)
    assert obs is not None
    assert obs.adopt_selection is None
    assert obs.reason is None
    assert claude_context_window_for_model(selection) == window


def test_haiku_4_5_run_under_the_alias_adopts_the_pin() -> None:
    # A CLI older than 2.1.293 runs Haiku 4.5 for `haiku`.
    obs = observe_claude_model("claude-haiku-4-5-20251001", "haiku", prev_base=None)
    assert obs is not None
    assert obs.adopt_selection == "claude-haiku-4-5"
    assert obs.reason == "initial_mismatch"
    assert claude_context_window_for_model(obs.adopt_selection) == 200_000


@pytest.mark.parametrize("selection", ["fable", "fable[1m]"])
def test_fable52_alias_resolution_keeps_selection(selection: str) -> None:
    obs = observe_claude_model("claude-fable-5-2", selection, prev_base=None)
    assert obs is not None
    assert obs.resolved_base == "fable"
    assert obs.adopt_selection is None
    assert obs.reason is None


@pytest.mark.parametrize("family", ["opus", "sonnet"])
@pytest.mark.parametrize(
    "picked",
    [
        "{family}",
        "{family}[1m]",
        "claude-{family}-5-6",
        "claude-{family}-5-6[1m]",
    ],
)
def test_56_run_keeps_the_selection(family: str, picked: str) -> None:
    # An alias pick and a full-id pick that run the model they name are left alone.
    selection = picked.format(family=family)
    for prev_base in (None, family):
        obs = observe_claude_model(f"claude-{family}-5-6", selection, prev_base)
        assert obs is not None
        assert obs.resolved_base == family
        assert obs.adopt_selection is None
        assert obs.reason is None
    assert claude_context_window_for_model(selection) == 1_000_000


def test_a_model_newer_than_the_catalogue_keeps_1m() -> None:
    obs = observe_claude_model("claude-opus-9-9", "opus[1m]", prev_base=None)
    assert obs is not None
    assert obs.adopt_selection == "claude-opus-9-9"
    assert claude_context_window_for_model(obs.adopt_selection) == 1_000_000

    second = observe_claude_model(
        "claude-opus-9-9", obs.adopt_selection, prev_base=obs.resolved_base
    )
    assert second is not None
    assert second.adopt_selection is None
    assert second.reason is None
