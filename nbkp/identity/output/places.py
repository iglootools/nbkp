"""What ``nbkp init`` and ``nbkp lock`` both say of a volume or a folder."""

from typing import Protocol

from rich.text import Text

from nbkp.fsprotocol import DESTINATION_SENTINEL, SOURCE_SENTINEL
from nbkp.identity.look import VolumeLookKind
from nbkp.identity.places import FoundPlace, PlaceStatus
from nbkp.policy import Severity
from nbkp.theme import severity_style, severity_symbol


def titled(title: str, lines: list[Text]) -> Text:
    """Return *lines* below *title*."""
    return Text("\n").join([Text(title, "bold"), *lines])


def line(severity: Severity, text: str) -> Text:
    """Return one line of a list, with the symbol of its *severity*."""
    symbol = (severity_symbol(severity), severity_style(severity))
    return Text.assemble("  ", symbol, f" {text}")


def place_label(name: str, path: str, *, is_volume: bool) -> str:
    """Return how to call a place, next to the name of its volume."""
    return "this volume" if is_volume else f"{name} ({path})"


def place_problem(found: FoundPlace, what: str, full_path: str) -> str:
    """Return why *what* may not be the place of the config, empty when it can be."""
    match found.status:
        case PlaceStatus.ANOTHER:
            return (
                f"{what} is not the one that the lock has: its id is {found.found_id}."
                " Mount the right drive, or correct the config. If it is meant to be"
                " another one now, accept it with nbkp lock and --volume or --sync"
            )
        case PlaceStatus.OF_ANOTHER_NAME:
            return (
                f"{what} is {found.other_name}, by its id. Correct the config, or mount"
                f" the right drive. If it is a copy of {found.other_name}, delete its"
                f" .nbkp-* files in {full_path}"
            )
        case PlaceStatus.TWO_IDS:
            return (
                f"{what} has one id in {SOURCE_SENTINEL} and another one in"
                f" {DESTINATION_SENTINEL}: delete the one that was copied there from"
                f" elsewhere, in {full_path}"
            )
        case PlaceStatus.UNREADABLE:
            return f"the sentinel of {what} cannot be read, in {full_path}"
        case (
            PlaceStatus.LOCKED
            | PlaceStatus.NOT_LOCKED
            | PlaceStatus.WITHOUT_ID
            | PlaceStatus.LOST_ID
            | PlaceStatus.NOT_UNDERSTOOD
        ):
            return ""


class _Looked(Protocol):
    """What was found on a volume."""

    @property
    def volume_slug(self) -> str: ...
    @property
    def path(self) -> str | None: ...
    @property
    def detail(self) -> str | None: ...


def look_refusal(kind: VolumeLookKind, looked: _Looked) -> str:
    """Return why a volume was not looked at, empty when it was."""
    slug, path, detail = looked.volume_slug, looked.path, looked.detail
    match kind:
        case VolumeLookKind.READY:
            return ""
        case VolumeLookKind.NOT_MOUNTED:
            return "skipped: it is not mounted"
        case VolumeLookKind.UNREACHABLE:
            return f"skipped: its host is out of reach ({detail})"
        case VolumeLookKind.WRONG_DRIVE:
            return (
                f"its drive is not what the config says: see nbkp disks check -v {slug}"
            )
        case VolumeLookKind.NO_FOLDER:
            return f"{path} is not a folder that nbkp can open"
        case VolumeLookKind.ON_SYSTEM_DISK:
            return (
                f"{path} is on the disk of the system. If a drive belongs there, mount"
                " it first. If that is where the volume is meant to be, prepare it with"
                f" nbkp init --volume {slug} --allow-system-disk {slug}"
            )
        case VolumeLookKind.MOVED:
            return f"another disk is now at {path}: nothing was written. Try again"
        case VolumeLookKind.FAILED:
            return f"could not look at it: {detail or 'unknown error'}"
