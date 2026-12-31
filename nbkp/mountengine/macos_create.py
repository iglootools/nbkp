"""
The script that creates disk images, VeraCrypt volumes and APFS volumes on a Mac.

It takes no root, but asks for passphrases and can erase a drive, so nbkp never runs it:
somebody reads it and runs it.

An image has another name until it is done. macOS chooses the UUID of each volume, so
the script prints those that the config needs.
"""

import shlex
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import PurePath

from nbkp.mountengine.veracrypt.checks import VERACRYPT
from nbkp.shelltemplate import render

_NEW = ".nbkp-new"

_SPARSE_IMAGE = ".sparseimage"

IMAGE_TYPES = {".dmg": "UDIF", ".sparsebundle": "SPARSEBUNDLE", _SPARSE_IMAGE: "SPARSE"}
"""The suffixes of the images that nbkp creates, with what ``hdiutil`` calls each."""

APFS = "apfs"
HFS = "hfs+"

# What diskutil calls each filesystem that it makes in a new image, and what makes it in
# a partition, a VeraCrypt volume or a blank image. The serial number becomes the UUID
# of an exFAT volume. Left to newfs_exfat, it is the time, so two volumes made in the
# same second share theirs.
_DISKUTIL_NAMES = {APFS: "APFS", "exfat": "ExFAT"}
_NEWFS = {
    APFS: "newfs_apfs -v",
    HFS: "newfs_hfs -J -v",
    "exfat": 'newfs_exfat -I "$(new_serial)" -v',
}

# The type of the partition that each is on. That of APFS becomes a container.
_PARTITION_TYPES = {
    APFS: "%Apple_HFS%",
    HFS: "%Apple_HFS%",
    "exfat": "%Microsoft Basic Data%",
}

# What diskutil takes of a disk: a little at both ends, a partition for EFI on one of
# more than 2 GiB, and the end of each Apple_HFS partition of more than 1 GiB.
_ENDS_MIB = 4
_EFI_MIB = 200
_EFI_FROM_MIB = 2048
_GAP_MIB = 128
_GAP_FROM_MIB = 1024

# An APFS container takes one volume for each 512 MiB, the last of which can be partial.
_APFS_VOLUME_MIB = 512


@dataclass(frozen=True)
class NewMacVolume:
    """A volume to create."""

    name: str
    label: str
    """What macOS shows, and names its mountpoint after."""
    is_encrypted: bool
    """Whether the volume itself is, whatever its image is."""
    destroy_data: bool = False
    """Whether to erase the drive that it is to be on."""
    filesystem: str = APFS
    size_mib: int = 0
    """The size of its partition, or what it adds to that of the APFS volumes."""


@dataclass(frozen=True)
class _Partition:
    filesystem: str
    size_mib: int

    @property
    def taken_mib(self) -> int:
        """Return what to ask diskutil for, to get at least the size."""
        loses = "HFS" in _PARTITION_TYPES[self.filesystem]
        return self.size_mib + (
            _GAP_MIB if loses and self.size_mib >= _GAP_FROM_MIB else 0
        )


@dataclass(frozen=True)
class NewMacImage:
    """A disk image or a VeraCrypt volume to create, with all that it is to hold."""

    path: str
    volumes: tuple[NewMacVolume, ...]
    is_encrypted: bool
    is_veracrypt: bool = False
    pim: int = 0

    @property
    def name(self) -> str:
        """Return the names of its volumes."""
        return " ".join(volume.name for volume in self.volumes)

    @property
    def new_path(self) -> str:  # noqa: DC08 -- read by the template
        """Return its path until it is done. The suffix says which kind it is."""
        return new_path_of(self.path)

    @property
    def has_partitions(self) -> bool:
        """Return whether it holds partitions, and not one filesystem alone."""
        return len(self.volumes) > 1 or self.volumes[0].is_encrypted

    @property
    def _is_sparse_image(self) -> bool:
        return PurePath(self.path).suffix == _SPARSE_IMAGE

    @property
    def is_created_blank(self) -> bool:
        """
        Return whether the script formats it, once it is created.

        diskutil formats the others as it creates them. hdiutil could too, but closes
        the image itself then, and fails when something still looks at it.
        """
        return (
            self.has_partitions
            or self.is_veracrypt
            or self._is_sparse_image
            or self.volumes[0].filesystem not in _DISKUTIL_NAMES
        )

    @property
    def on_partitions(self) -> tuple[NewMacVolume, ...]:
        """Return the volumes that have a partition of their own, in its order."""
        return tuple(v for v in self.volumes if v.filesystem != APFS)

    @property
    def in_container(self) -> tuple[NewMacVolume, ...]:
        """Return the volumes that share an APFS container, on the last partition."""
        return tuple(v for v in self.volumes if v.filesystem == APFS)

    @property
    def _partitions(self) -> tuple[_Partition, ...]:
        own = tuple(_Partition(v.filesystem, v.size_mib) for v in self.on_partitions)
        if not self.in_container:
            return own
        shared = sum(volume.size_mib for volume in self.in_container)
        return (*own, _Partition(APFS, max(shared, self._least_container_mib)))

    @property
    def _least_container_mib(self) -> int:
        """Return what macOS needs to put all the APFS volumes in one container."""
        others = len(self.in_container) - 1
        return others * _APFS_VOLUME_MIB + 1 if others > 0 else 0

    @property
    def partition_count(self) -> int:  # noqa: DC08 -- read by the template
        """Return how many partitions the script asks for."""
        return len(self._partitions)

    @property
    def partitions(self) -> str:  # noqa: DC08 -- read by the template
        """Return the partitions, as ``diskutil partitionDisk`` takes them."""
        *first, last = self._partitions
        return shlex.join(
            [
                *(
                    argument
                    for partition in first
                    for argument in (
                        _PARTITION_TYPES[partition.filesystem],
                        "%noformat%",
                        f"{partition.taken_mib}MiB",
                    )
                ),
                # The last one takes the rest.
                *(_PARTITION_TYPES[last.filesystem], "%noformat%", "R"),
            ],
        )

    @property
    def size_mib(self) -> int:
        """Return its size, with room for what diskutil takes of it."""
        if self.on_partitions and self.has_partitions:
            return _with_overhead(self._partitions)
        # APFS volumes alone share what they ask for, and lose what diskutil takes.
        asked = sum(volume.size_mib for volume in self.volumes)
        least = self._least_container_mib
        return max(asked, _with_overhead([_Partition(APFS, least)]) if least else 0)

    def newfs(self, volume: NewMacVolume) -> str:  # noqa: DC04 -- called by the template
        """Return what formats *volume*, before its name and its disk."""
        return _NEWFS[volume.filesystem]

    @property
    def create(self) -> str:
        """Return the command that creates it, before its path."""
        # diskutil does not make that kind of image. hdiutil is deprecated for the rest.
        if self._is_sparse_image:
            return shlex.join(
                [
                    *("hdiutil", "create", "-type", IMAGE_TYPES[_SPARSE_IMAGE]),
                    *(
                        ["-encryption", "AES-256", "-stdinpass"]
                        if self.is_encrypted
                        else []
                    ),
                    *("-size", f"{self.size_mib}m", "-layout", "NONE"),
                ],
            )
        content = (
            ["--fs", "None"]
            if self.is_created_blank
            else [
                *("--fs", _DISKUTIL_NAMES[self.volumes[0].filesystem]),
                *("--volumeName", self.volumes[0].label),
            ]
        )
        return shlex.join(
            [
                *("diskutil", "image", "create", "blank"),
                *(["--encrypt", "--stdinpassphrase"] if self.is_encrypted else []),
                *("--size", str(self.size_mib * 1024 * 1024), *content),
            ],
        )

    def passphrase_number(  # noqa: DC04 -- called by the template
        self,
        volume: NewMacVolume,
    ) -> int:
        """Return which of the passphrases of its volumes is that of *volume*."""
        return [v for v in self.volumes if v.is_encrypted].index(volume) + 1


def _with_overhead(partitions: Sequence[_Partition]) -> int:
    """Return the size of a disk that has room for *partitions*."""
    size = _ENDS_MIB + sum(partition.taken_mib for partition in partitions)
    return size + (_EFI_MIB if size >= _EFI_FROM_MIB else 0)


def new_path_of(image: str) -> str:
    """Return where the script makes *image*, which it renames once it is done."""
    path = PurePath(image)
    return str(path.with_name(f"{path.stem}{_NEW}{path.suffix}"))


def generate_mac_create_script(
    images: Sequence[NewMacImage],
    volumes: Sequence[NewMacVolume],
) -> str:
    """Return the script that creates *images*, and *volumes* on drives."""
    return render(
        "nbkp.mountengine",
        "create-on-mac.sh.j2",
        images=images,
        volumes=volumes,
        uses_veracrypt=any(image.is_veracrypt for image in images),
        veracrypt=VERACRYPT,
    )
