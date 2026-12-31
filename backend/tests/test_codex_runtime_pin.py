"""An install brings the Codex program its SDK asks for."""

from importlib.metadata import requires, version

from packaging.requirements import Requirement


def test_installed_codex_program_is_the_one_the_sdk_asks_for() -> None:
    (required,) = [
        requirement
        for requirement in map(Requirement, requires("openai-codex") or [])
        if requirement.name == "openai-codex-cli-bin"
    ]
    assert version("openai-codex-cli-bin") in required.specifier
