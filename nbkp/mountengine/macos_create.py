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

# What diskutil and hdiutil call each filesystem, and what makes it in a VeraCrypt
# volume.
_DISKUTIL_NAMES = {APFS: "APFS", "exfat": "ExFAT"}
_HDIUTIL_NAMES = {APFS: "APFS", HFS: "Journaled HFS+", "exfat": "ExFAT"}
_NEWFS = {
    APFS: "newfs_apfs -v",
    HFS: "newfs_hfs -J -v",
    "exfat": "newfs_exfat -v",
}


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


@dataclass(frozen=True)
class NewMacImage:
    """A disk image or a VeraCrypt volume to create, with all that it is to hold."""

    path: str
    size_mib: int
    filesystem: str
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
    def has_container(self) -> bool:
        """Return whether its volumes are added one by one to an APFS container."""
        return len(self.volumes) > 1 or self.volumes[0].is_encrypted

    @property
    def newfs(self) -> str:  # noqa: DC08 -- read by the template
        """Return what formats a VeraCrypt volume, before its name and its disk."""
        return _NEWFS[self.filesystem]

    @property
    def create(self) -> str:
        """Return the command that creates it, before its path."""
        suffix = PurePath(self.path).suffix
        name = self.volumes[0].label
        # diskutil makes neither that kind of image nor that filesystem. hdiutil is
        # deprecated for the rest.
        if suffix == _SPARSE_IMAGE or self.filesystem == HFS:
            content = (
                ["-layout", "NONE"]
                if self.has_container
                else ["-fs", _HDIUTIL_NAMES[self.filesystem], "-volname", name]
            )
            return shlex.join(
                [
                    *("hdiutil", "create", "-type", IMAGE_TYPES[suffix]),
                    *(
                        ["-encryption", "AES-256", "-stdinpass"]
                        if self.is_encrypted
                        else []
                    ),
                    *("-size", f"{self.size_mib}m", *content),
                ],
            )
        content = (
            ["--fs", "None"]
            if self.has_container
            else ["--fs", _DISKUTIL_NAMES[self.filesystem], "--volumeName", name]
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
