"""
The shell script that prepares a volume, on the host of the volume.

The same script says what is there and, when told to apply, creates what is missing and
writes the markers it is given, so that what was shown is what is done. It enters the
volume before anything else, checks where that is, and then only uses paths relative to
it: a drive that goes away meanwhile takes the script with it, and nothing is written
where it was mounted.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from enum import StrEnum, auto

from nbkp.config import SnapshotMode, SyncEndpoint
from nbkp.fsprotocol import (
    DESTINATION_SENTINEL,
    DEVNULL_TARGET,
    LATEST_LINK,
    SNAPSHOTS_DIR,
    SOURCE_SENTINEL,
    STAGING_DIR,
    VOLUME_SENTINEL,
)
from nbkp.shelltemplate import render
from nbkp.snapshotengine.common import zfs_snapshots_target

WRONG_PLACE_EXIT = 4
"""Exit status when the volume is not where it was a moment ago."""


NAMES_SHOWN = 5
"""How many files of a destination are named: enough to tell which folder it is."""


class StepKind(StrEnum):
    """What a volume needs for its syncs."""

    VOLUME_MARKER = auto()
    FOLDER = auto()
    SOURCE_MARKER = auto()
    DESTINATION_MARKER = auto()
    STAGING = auto()
    SNAPSHOTS = auto()
    LATEST = auto()


class StepOutcome(StrEnum):
    """What there was to do about a step."""

    THERE = auto()
    MISSING = auto()
    """It would be created."""
    CREATED = auto()
    STALE = auto()
    """It is there, and would be written again."""
    UPDATED = auto()
    NO_FOLDER = auto()
    """The folder to back up does not exist, and nbkp does not make one up."""
    EMPTY = auto()
    """The folder to back up is empty: a mirror of it would delete the backup."""
    HAS_SNAPSHOTS = auto()
    """``latest`` is gone but the snapshots are there. Only a person can say which one
    is complete, and with ``/dev/null`` the next sync would delete them all."""
    NEEDS_ROOT = auto()
    """Only root can create it: a ZFS dataset."""
    FAILED = auto()


@dataclass(frozen=True)
class Step:
    """One thing that a volume needs, at a path relative to the volume."""

    kind: StepKind
    path: str
    command: tuple[str, ...]
    """The function of the script that sees to it, with its arguments."""

    @property
    def is_marker(self) -> bool:
        """Return whether it is a sentinel, which says something."""
        return self.kind in _MARKERS

    def saying(self, text: str) -> Step:
        """Return the step that writes *text* to this marker."""
        return replace(self, command=(*self.command, text))


_MARKERS = frozenset(
    {StepKind.VOLUME_MARKER, StepKind.SOURCE_MARKER, StepKind.DESTINATION_MARKER},
)


def volume_step() -> Step:
    """Return the step for the marker of the volume."""
    return Step(
        StepKind.VOLUME_MARKER,
        VOLUME_SENTINEL,
        ("marker", f"./{VOLUME_SENTINEL}"),
    )


def source_steps(folder: str) -> list[Step]:
    """Return the step for a folder that is read, and must hold something."""
    path = _join(folder, SOURCE_SENTINEL)
    marker = ("source_marker", f"./{folder}", f"./{path}")
    return [Step(StepKind.SOURCE_MARKER, path, marker)]


def destination_steps(
    endpoint: SyncEndpoint,
    *,
    is_source: bool,
    keeps_files: bool = False,
    captured_by: SnapshotMode = "none",
) -> list[Step]:
    """
    Return the steps for the folder of *endpoint*, which is written.

    When a sync also reads it (*is_source*), it may be empty: another sync fills it.
    With *keeps_files*, its syncs delete nothing there, so what it has is not looked at.
    *captured_by* is the engine of its in-place snapshots, which says what it has to be.
    """
    folder = endpoint.subdir or "."

    def step(kind: StepKind, name: str, function: str, *args: str) -> Step:
        path = _join(folder, name)
        return Step(kind, path, (function, f"./{path}", *args))

    marker = _join(folder, DESTINATION_SENTINEL)
    latest = step(
        StepKind.LATEST,
        LATEST_LINK,
        "latest",
        DEVNULL_TARGET,
        f"./{_join(folder, SNAPSHOTS_DIR)}",
    )
    snapshots = step(StepKind.SNAPSHOTS, SNAPSHOTS_DIR, "folder")
    match captured_by:
        case "btrfs":
            make_folder = "subvolume"
        case "zfs":
            make_folder = "dataset"
        case "reflink" | "hard-link" | "none":
            make_folder = "folder"
    match endpoint.snapshot_mode:
        case "hard-link":
            staging, layout = [], [snapshots, latest]
        case "reflink":
            staging = [step(StepKind.STAGING, STAGING_DIR, "folder")]
            layout = [snapshots, latest]
        case "btrfs":
            staging = [step(StepKind.STAGING, STAGING_DIR, "subvolume")]
            layout = [snapshots, latest]
        case "zfs":
            staging = [step(StepKind.STAGING, STAGING_DIR, "dataset")]
            target = zfs_snapshots_target(endpoint)
            layout = [step(StepKind.SNAPSHOTS, SNAPSHOTS_DIR, "link", target), latest]
        case "none":
            staging, layout = [], []
    return [
        *(
            [Step(StepKind.FOLDER, folder, (make_folder, f"./{folder}"))]
            if folder != "."
            else []
        ),
        *(staging if endpoint.has_staging else []),
        *layout,
        *(
            [step(StepKind.SOURCE_MARKER, SOURCE_SENTINEL, "marker")]
            if is_source
            else []
        ),
        # Last: it says that all the rest is there.
        Step(
            StepKind.DESTINATION_MARKER,
            marker,
            ("marker", f"./{marker}")
            if keeps_files
            else ("destination_marker", f"./{folder}", f"./{marker}"),
        ),
    ]


def _join(folder: str, name: str) -> str:
    return name if folder == "." else f"{folder}/{name}"


FOLDERS_SHOWN = 5
"""How many folders of a volume are named, for a person to recognize it by."""


def describe_script() -> str:
    """
    Return the script to run as ``sh -c SCRIPT sh <path>`` to describe a volume.

    It prints where the path is, as :func:`locate_script` does, then the size and the
    free space there, then the names of the first folders, and of one more than are
    shown.
    """
    return render(
        "nbkp.identity",
        "describe-volume.sh.j2",
        names_shown=FOLDERS_SHOWN,
    )


def locate_script() -> str:
    """
    Return the script to run as ``sh -c SCRIPT sh <path>`` before the other one.

    It prints the real path of the volume, where that, the system and the home directory
    are, and whether the marker of the volume has an id. It exits with status 3 when
    there is no such directory.
    """
    return render(
        "nbkp.identity",
        "locate-volume.sh.j2",
        volume_marker=VOLUME_SENTINEL,
    )


def generate_script(
    path: str,
    location: str,
    steps: Sequence[Step],
    *,
    apply: bool,
) -> str:
    """
    Return the script that sees to *steps* on the volume mounted at *path*.

    *location* is what :func:`locate_script` said of it. When that changed, the script
    does nothing and exits with :data:`WRONG_PLACE_EXIT`.
    """
    return render(
        "nbkp.identity",
        "prepare-volume.sh.j2",
        path=path,
        location=location,
        steps=steps,
        apply=apply,
        wrong_place=WRONG_PLACE_EXIT,
        no_snapshot=DEVNULL_TARGET,
        names_shown=NAMES_SHOWN,
    )
