"""What there is to say about creating one volume, of any kind."""

from dataclasses import dataclass
from enum import StrEnum, auto

from nbkp.config import VolumeSlug
from nbkp.disks.probing import ProbeProblem
from nbkp.mountengine.comparison import BlockDevice
from nbkp.mountengine.udisks.drive_layout import CreationProblem


class CreationKind(StrEnum):
    """Whether a drive can be created and, if not, why."""

    EXISTS = auto()
    READY = auto()
    """Its disk is attached, and holds nothing that is recognized."""
    UNFINISHED = auto()
    """The script was stopped before the drive was done, and starts it over."""
    HOLDS_DATA = auto()
    """Its disk holds something, and may be erased."""
    WOULD_DESTROY_DATA = auto()
    """Its disk holds something, and nobody said that it may be erased."""
    NOT_ALL_CHOSEN = auto()
    """Other volumes are on the same disk, and are to be created with it."""
    PARTLY_THERE = auto()
    """Other volumes on the same disk are there already."""
    INCOMPLETE = auto()
    """The config does not say all it takes."""
    NOT_ATTACHED = auto()
    """There is no such disk, or no folder to put the disk image in."""
    NOT_EMPTY = auto()
    """Files are where an encrypted folder, or what it shows, is to be."""
    NOT_READ = auto()


CREATABLE = frozenset(
    {CreationKind.READY, CreationKind.UNFINISHED, CreationKind.HOLDS_DATA},
)
"""The drives that the script creates."""


@dataclass(frozen=True)
class Creation:
    """What ``disks create-script`` would do about one volume."""

    volume_slug: VolumeSlug
    kind: CreationKind
    problem: CreationProblem | ProbeProblem | None = None
    """Why not, for ``INCOMPLETE`` and ``NOT_READ``."""
    contents: tuple[BlockDevice, ...] = ()
    """What the disk holds that is recognized."""
    others: tuple[str, ...] = ()
    """The other volumes on the same disk. For ``PARTLY_THERE``, those that are."""
