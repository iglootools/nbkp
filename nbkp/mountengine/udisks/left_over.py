"""
What is left of a disk image whose drive was pulled out while it was attached.

Its loop device stays, with all that is unlocked and mounted on it, but the kernel no
longer gives the path of the image: only the one from the root of the drive, which
another drive can have too. udisks still knows the whole path, but forgets it at the
next change that the kernel reports on the device. So nbkp closes such a device only
when something else tells that it is the volume's. See "A drive pulled out with an image
on it attached" in docs/internals.md.
"""

from dataclasses import dataclass
from typing import Self

from nbkp.config import UdisksMountConfig, Volume
from nbkp.mountengine.udisks.commands import (
    build_detach_command,
    build_lock_command,
    build_unmount_command,
)
from nbkp.mountengine.udisks.device import LogicalVolumeDevice, LoopDevice


@dataclass(frozen=True)
class HeldDevice:
    """A device on a loop device, or that one itself, as ``lsblk`` lists it."""

    kind: str
    """Its type, such as ``crypt`` or ``lvm``."""
    path: str
    mountpoint: str | None = None


@dataclass(frozen=True)
class OpenLoop:
    """A loop device, and all that is on it, itself included, outermost first."""

    device: LoopDevice
    held: tuple[HeldDevice, ...] = ()
    is_from_image: bool = False
    """Whether udisks still knows that the image was attached to it, by its whole
    path."""

    @property
    def has_lvm(self) -> bool:
        """Return whether a logical volume on it is active."""
        return any(held.kind == "lvm" for held in self.held)

    @property
    def closing_commands(self) -> tuple[tuple[str, ...], ...]:
        """Return what somebody runs to close it by hand, in order, without LVM."""
        steps: list[list[str]] = []
        loop = self.device
        # A loop: what is encrypted is locked by the loop device that it is on.
        for held in self.held:
            if held.kind == "loop":
                loop = LoopDevice(held.path)
                steps.append(build_detach_command(loop))
            if held.kind == "crypt":
                steps.append(build_lock_command(loop))
            if held.mountpoint is not None:
                steps.append(build_unmount_command(held.path))
        # The last argument of each keeps udisks from asking anything. A cascade of
        # ciphers is one device each, locked in one go.
        by_hand = [tuple(step[:-1]) for step in reversed(steps)]
        detach = tuple(build_detach_command(self.device)[:-1])
        return tuple(dict.fromkeys([*by_hand, detach]))


@dataclass(frozen=True)
class OwnershipSigns:
    """What tells that a loop device is a volume's, besides the UUID in its config."""

    loops: tuple[LoopDevice, ...] = ()
    """Those known to be: nbkp attached the image to them, or has recognized them."""
    logical_volume: LogicalVolumeDevice | None = None
    path: str | None = None
    """Where the volume is mounted, as the config says or as nbkp mounted it."""

    @classmethod
    def of(
        cls,
        volume: Volume,
        mount: UdisksMountConfig,
        loops: tuple[LoopDevice, ...] = (),
    ) -> Self:
        """Return those of *volume*, and *loops*, known to be its."""
        return cls(loops, LogicalVolumeDevice.of(mount), volume.path)

    def are_on(self, loop: OpenLoop) -> bool:
        """Return whether *loop* has one of them."""
        return loop.device in self.loops or any(
            self._is_in_group(held)
            or (held.mountpoint is not None and held.mountpoint == self.path)
            for held in loop.held
        )

    def _is_in_group(self, held: HeldDevice) -> bool:
        # The others of its group too: LVM opens no two groups of the same name.
        if held.kind != "lvm" or self.logical_volume is None:
            return False
        found = LogicalVolumeDevice.from_mapper_name(
            held.path.removeprefix("/dev/mapper/"),
        )
        return found is not None and found.group == self.logical_volume.group


@dataclass(frozen=True)
class LeftOver:
    """What a drive that was pulled out left of a disk image, or looks like it."""

    device: str
    is_certain: bool
    """Whether nbkp can tell that it is the volume's, and so closes it itself."""
    closing_commands: tuple[tuple[str, ...], ...] = ()
    """What closes it by hand."""
