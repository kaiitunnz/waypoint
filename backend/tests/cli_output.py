import re


def error_text(output: str) -> str:
    """CliRunner output with ANSI, Rich panel borders, and wrapping removed.

    Rich wraps a BadParameter panel at the detected terminal width, so a message
    can span box lines at a narrow width (CI) but not a wide one (local shell).
    Stripping the borders and collapsing whitespace makes a substring assertion
    independent of the render width.
    """
    text = re.sub(r"\x1b\[[0-9;]*m", "", output)
    text = re.sub(r"[│╭╮╰╯─]", " ", text)
    return re.sub(r"\s+", " ", text)
