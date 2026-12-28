"""Render what ``disks fix-script`` would change, as text and JSON."""

from dataclasses import asdict
from pathlib import Path

from rich.text import Text

from nbkp.disks.check import DriveCheck, DriveCheckKind
from nbkp.disks.fix import fixable, not_fixable
from nbkp.disks.output.check import format_drive_check, format_field_check
from nbkp.kebab import kebab
from nbkp.mountengine.comparison import FieldCheck
from nbkp.mountengine.udisks.drive import UNFINISHED
from nbkp.policy import Severity
from nbkp.theme import severity_style, severity_symbol


def format_fix(check: DriveCheck, name: str, path: Path) -> Text:
    """
    Return the lines for one volume: its *name*, then what would be changed.

    *path* is the config file that defines it.
    """
    if check.kind is not DriveCheckKind.CHECKED:
        return format_drive_check(check, name)
    changes = [
        Text.assemble(
            "  ",
            _symbol(Severity.WARNING),
            f" would change {kebab(field.field)}:"
            f" {field.found or 'none'} to {field.expected}",
        )
        for field in fixable(check)
    ]
    # More than a name: the config is wrong, or the drive is not the one meant.
    others = [
        Text.assemble(format_field_check(field), _what_to_do(field, path))
        for field in not_fixable(check)
    ]
    nothing = Text.assemble("  ", _symbol(Severity.OK), " nothing to fix")
    return Text("\n").join(
        [Text(name, "bold"), *(changes + others or [nothing])],
    )


def _what_to_do(field: FieldCheck, path: Path) -> str:
    return (
        ". The drive is not finished: run the script of nbkp disks create-script again"
        if field.found == UNFINISHED
        else f". Correct {path}, or the drive"
    )


def fix_json(check: DriveCheck) -> dict[str, object]:
    """Return the ``-o json`` entry of one volume."""
    return {
        "volume": check.volume_slug,
        "status": check.kind,
        "detail": check.detail,
        "changes": [asdict(field) for field in fixable(check)],
        "not_fixable": [asdict(field) for field in not_fixable(check)],
    }


def _symbol(severity: Severity) -> tuple[str, str]:
    return severity_symbol(severity), severity_style(severity)
