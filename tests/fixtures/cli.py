"""Shared CLI test fixtures: the runner, and a Rich panel flattener."""

import re

from typer.testing import CliRunner

runner = CliRunner()


def strip_panel(text: str) -> str:
    """Strip the borders and colours of a Rich panel, and normalize whitespace."""
    # Typer colours its panels on GitHub Actions.
    text = re.sub(r"\x1b\[[0-9;]*m", "", text)
    text = re.sub(r"[╭╮╰╯│─]", "", text)
    return re.sub(r"\s+", " ", text).strip()
