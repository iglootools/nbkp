"""A disk that is plugged into a host, whichever engine read it."""

from collections.abc import Iterable
from dataclasses import dataclass

from nbkp.mountengine.comparison import BlockDevice

type Lineage = tuple[BlockDevice, ...]
"""A device, after those that hold it: the disk is first."""


@dataclass(frozen=True)
class AttachedDisk:
    """A disk that is plugged into a host, with what it holds."""

    links: tuple[str, ...]
    """Its lasting names, the one to prefer first."""
    devices: tuple[Lineage, ...]
    """The disk itself, then all that is on it."""

    @property
    def device(self) -> BlockDevice:
        """Return the disk itself."""
        return self.devices[0][0]

    @property
    def contents(self) -> tuple[BlockDevice, ...]:
        """Return what it holds that is recognized, and its partitions."""
        return recognized(d[-1] for d in self.devices)

    @property
    def holds_system(self) -> bool:
        """Return whether the host runs from it."""
        return any(
            d[-1].mountpoint is not None
            and (d[-1].mountpoint == "/" or d[-1].mountpoint.startswith("/boot"))
            for d in self.devices
        )


def recognized(devices: Iterable[BlockDevice]) -> tuple[BlockDevice, ...]:
    """Return those of *devices* that are a partition, or hold something known."""
    return tuple(d for d in devices if d.filesystem is not None or d.type == "part")
