"""Render what ``disks check`` found, as text and JSON."""

from dataclasses import asdict

from rich.text import Text

from nbkp.disks.check import DriveCheck, DriveCheckKind
from nbkp.disks.probing import ProbeProblem, ProbeProblemKind
from nbkp.kebab import kebab
from nbkp.mountengine.comparison import (
    BlockDevice,
    CheckOutcome,
    DriveField,
    FieldCheck,
    NotCheckedReason,
)
from nbkp.policy import Severity
from nbkp.theme import severity_style, severity_symbol

_NOT_CHECKED = ("—", "dim")


def format_drive_check(check: DriveCheck, name: str) -> Text:
    """Return the lines for one volume: its *name*, then one line per thing checked."""
    match check.kind:
        case DriveCheckKind.CHECKED:
            return Text("\n").join(
                [Text(name, "bold"), *map(format_field_check, check.fields)],
            )
        case DriveCheckKind.PROBE_FAILED | DriveCheckKind.TOOL_NOT_INSTALLED:
            return Text.assemble(
                (name, "bold"),
                "\n  ",
                _symbol(CheckOutcome.MISMATCH),
                f" {_unchecked(check)}",
            )
        case _:
            return Text.assemble(
                (name, "bold"),
                "\n  ",
                _NOT_CHECKED,
                f" not checked: {_unchecked(check)}",
            )


def drive_check_json(check: DriveCheck) -> dict[str, object]:
    """Return the ``-o json`` entry of one volume."""
    return {
        "volume": check.volume_slug,
        "status": check.kind,
        "detail": check.detail,
        "fields": [_without_none(asdict(field)) for field in check.fields],
    }


def _without_none(field: dict[str, object]) -> dict[str, object]:
    # What was found is there even when it is nothing.
    always = {"field", "outcome", "expected", "found"}
    return {k: v for k, v in field.items() if k in always or v is not None}


def _unchecked(check: DriveCheck) -> str:
    match check.kind:
        case DriveCheckKind.CHECKED:
            return ""
        case DriveCheckKind.NOT_ATTACHED:
            return "it is not attached"
        case DriveCheckKind.NOT_SET_UP:
            return (
                "it has no device-uuid yet. `nbkp disks detect` finds the one of a"
                " drive that is formatted, and `nbkp disks create-script` is for a new"
                " one"
            )
        case _:
            kind = ProbeProblemKind(check.kind)
            return describe_problem(ProbeProblem(kind, check.detail or ""))


def describe_problem(problem: ProbeProblem) -> str:
    """Return why a drive could not be read, as one line."""
    match problem.kind:
        case ProbeProblemKind.UNREACHABLE:
            return f"unreachable: {problem.detail}"
        case ProbeProblemKind.TOOL_NOT_INSTALLED:
            return f"{problem.detail} not installed"
        case ProbeProblemKind.PROBE_FAILED:
            return f"the drive could not be read: {problem.detail}"


def _symbol(outcome: CheckOutcome) -> tuple[str, str]:
    match outcome:
        case CheckOutcome.NOT_CHECKED:
            return _NOT_CHECKED
        case CheckOutcome.OK | CheckOutcome.MISMATCH:
            severity = Severity.OK if outcome is CheckOutcome.OK else Severity.ERROR
            return severity_symbol(severity), severity_style(severity)


def format_field_check(check: FieldCheck) -> Text:
    """Return the line for one thing checked."""
    return Text.assemble(
        "  ",
        _symbol(check.outcome),
        f" {kebab(check.field)}: {_field_detail(check)}",
    )


def _field_detail(check: FieldCheck) -> str:
    match check:
        case FieldCheck(outcome=CheckOutcome.OK):
            return check.expected or "none"
        case FieldCheck(reason=NotCheckedReason() as reason):
            return f"{check.expected} (not checked: {_reason(reason)})"
        case FieldCheck(contents=tuple() as contents):
            held = describe_contents(contents)
            return f"expected {check.expected}, but the disk holds {held}"
        case FieldCheck(field=DriveField.DEVICE_UUID | DriveField.PARTITION_UUID):
            return (
                f"{check.expected} is on several devices, so one is a copy of the"
                f" other: {check.found}. Detach one, or give it a UUID of its own"
            )
        case _:
            links = f" ({', '.join(check.links)})" if check.links else ""
            return (
                f"expected {check.expected or 'none'},"
                f" found {check.found or 'none'}{links}"
            )


def _reason(reason: NotCheckedReason) -> str:
    match reason:
        case NotCheckedReason.LOCKED:
            return "the volume is locked"
        case NotCheckedReason.NOT_VISIBLE:
            return "it does not show in the unlocked volume"
        case NotCheckedReason.NOT_RECOGNIZABLE:
            return "a VeraCrypt volume looks like random data"


def describe_contents(contents: tuple[BlockDevice, ...]) -> str:
    """Return what a disk holds, as one line."""
    return (
        ", ".join(
            f"{device.path} ({' '.join(p for p in _content(device) if p is not None)})"
            for device in contents
        )
        or "nothing that nbkp recognizes"
    )


def _content(device: BlockDevice) -> tuple[str | None, ...]:
    return (
        (device.filesystem, device.uuid, device.label)
        if device.filesystem is not None
        else ("a partition with nothing recognized",)
    )
