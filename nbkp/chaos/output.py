"""Render what the ``nbkp chaos`` commands did, and how nbkp took it."""

import shlex
from collections.abc import Collection
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

from rich.text import Text

from nbkp.kebab import kebab
from nbkp.policy import Severity
from nbkp.theme import severity_style, severity_symbol
lazy from nbkp.chaos.setup import SetupError, SetupErrorKind

if TYPE_CHECKING:
    from nbkp.chaos.faults import Expectation, Fault, Verdict
    from nbkp.sync import SyncOutcome


def format_started(config_dir: Path) -> Text:
    """Return what to do with a new setup."""
    config = shlex.quote(str(config_dir))
    return Text(
        "The host is up, and its drive has a first backup. Try nbkp on it:\n"
        f"    nbkp run --config {config}\n"
        "Break it with `nbkp chaos unplug`, or another of `nbkp chaos --help`.\n"
        "Remove it all with `nbkp chaos stop`.",
    )


def format_caused(fault: Fault, config_dir: Path) -> Text:
    """Return what *fault* did, and how to see nbkp take it."""
    config = shlex.quote(str(config_dir))
    return Text(
        f"{fault.what}\n"
        f"nbkp should end with: {format_expectation(fault.expected)}\n"
        f"See for yourself:  nbkp run --config {config}\n"
        "Check it:          nbkp chaos verify\n"
        "Undo it:           nbkp chaos repair",
    )


def format_verdict(title: str, verdict: Verdict) -> Text:
    """Return the lines that say how nbkp took a backup."""
    severity = Severity.OK if verdict.passed else Severity.ERROR
    symbol = (severity_symbol(severity), severity_style(severity))
    reaction = verdict.reaction
    lines = [
        Text.assemble(symbol, " ", (title, "bold")),
        Text(f"    nbkp: {_ending(reaction.outcome, reaction.reasons)}"),
    ]
    if not verdict.passed:
        lines.append(Text(f"    expected: {format_expectation(verdict.expected)}"))
        if reaction.said:
            lines.append(Text(f"    {reaction.said.strip()}"))
    return Text("\n").join(lines)


def format_expectation(expected: Expectation) -> str:
    """Return how a backup should end."""
    if expected.reason is None:
        return f"{_ending(expected.outcome, ())}, with the file in the last snapshot"
    else:
        return _ending(expected.outcome, [expected.reason])


def _ending(outcome: SyncOutcome | None, reasons: Collection[StrEnum]) -> str:
    ending = "refuses to start" if outcome is None else f"sync {kebab(outcome)}"
    said = ", ".join(sorted(kebab(reason) for reason in reasons))
    return f"{ending} ({said})" if said else ending


def format_setup_error(e: SetupError) -> str:
    """Return why a command cannot do what it is asked to, and what to do."""
    match e.kind:
        case SetupErrorKind.ALREADY_STARTED:
            return "There is one already: `nbkp chaos stop` removes it."
        case SetupErrorKind.NOT_STARTED:
            return "There is nothing to break yet: `nbkp chaos start` makes it."
        case SetupErrorKind.ALREADY_BROKEN:
            return "It is broken already: `nbkp chaos repair` undoes that."
        case SetupErrorKind.NOT_BROKEN:
            return "Nothing is broken."
        case SetupErrorKind.NEEDS_VM:
            return "This layout takes a kernel of its own: add `--on vm`."
        case SetupErrorKind.NOT_ENCRYPTED:
            return "This drive has no passphrase: start one with another --layout."
