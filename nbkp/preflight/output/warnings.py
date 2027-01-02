"""Render what preflight warns of, as text and JSON."""

from collections.abc import Sequence

from rich.console import RenderableType
from rich.padding import Padding
from rich.text import Text

from nbkp.preflight.warnings import BetaEngineWarning

_RISKS = (
    "A bug in it can damage a repository, or lose what is in it.",
    "The next beta may not read this repository: read its notes before installing it.",
    "Keep another backup of the same data, which another tool makes.",
)


def format_warnings(warnings: Sequence[BetaEngineWarning]) -> list[RenderableType]:
    """Return the lines that say what is at risk, none without a warning."""
    return [line for warning in warnings for line in _beta_lines(warning)]


def _beta_lines(warning: BetaEngineWarning) -> list[RenderableType]:
    return [
        Text(""),
        Text.assemble(
            ("WARNING: EXPERIMENTAL. ", "yellow bold"),
            f"These syncs use a beta, {warning.engine.capitalize()}"
            f" {warning.minimum_version} or later: ",
            (", ".join(warning.syncs), "bold"),
        ),
        *(Padding(Text(f"- {risk}"), (0, 0, 0, 2)) for risk in _RISKS),
    ]


def warnings_json(warnings: Sequence[BetaEngineWarning]) -> list[dict[str, object]]:
    """Return the ``-o json`` entries of *warnings*."""
    return [
        {
            "kind": "beta-engine",
            "engine": warning.engine,
            "minimum_version": warning.minimum_version,
            "syncs": list(warning.syncs),
        }
        for warning in warnings
    ]
