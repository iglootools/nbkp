"""A virtual disk that Windows attaches to WSL2 and detaches, like a drive."""

import subprocess
import tempfile
import time
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

# Windows programs run from here too, with the rights of whoever started WSL: attaching
# a disk takes an administrator.
_SYSTEM = Path("/mnt/c/Windows/System32")
_WRITABLE_BY_ALL = Path("/mnt/c/Users/Public")
_SIZE_MB = 128
_APPEARS_WITHIN_SECONDS = 20


class NoNewDiskError(RuntimeError):
    """Windows attached the disk, and Linux does not see it."""


@dataclass(frozen=True)
class WindowsDisk:
    """A disk in an image file, on the Windows side."""

    image: str
    """Its Windows path."""

    def attach(self) -> str:
        """Plug the disk in, and return the device it gets here."""
        before = _disks()
        _run_windows("wsl.exe", "--mount", "--vhd", self.image, "--bare")
        deadline = time.monotonic() + _APPEARS_WITHIN_SECONDS
        while not (new := _disks() - before):
            if time.monotonic() > deadline:
                raise NoNewDiskError(self.image)
            time.sleep(0.2)
        subprocess.run(["sudo", "udevadm", "settle"], check=True)
        [device] = new
        return device

    def detach(self) -> None:
        """Pull the disk out."""
        _run_windows("wsl.exe", "--unmount", rf"\\?\{self.image}")
        subprocess.run(["sudo", "udevadm", "settle"], check=True)


@contextmanager
def open_windows_disk() -> Generator[WindowsDisk]:
    """Create an empty disk, detached, and delete it at the end."""
    with tempfile.TemporaryDirectory(dir=_WRITABLE_BY_ALL) as directory:
        folder = rf"C:\Users\Public\{Path(directory).name}"
        disk = WindowsDisk(rf"{folder}\disk.vhdx")
        (Path(directory) / "create.txt").write_text(
            f'create vdisk file="{disk.image}" maximum={_SIZE_MB} type=expandable\n',
        )
        _run_windows("diskpart.exe", "/s", rf"{folder}\create.txt")
        try:
            yield disk
        finally:
            # Windows keeps the image of an attached disk open. Detaching one that a
            # failed test left detached fails, which is fine.
            _run_windows("wsl.exe", "--unmount", rf"\\?\{disk.image}", check=False)


def _run_windows(program: str, *args: str, check: bool = True) -> None:
    subprocess.run([str(_SYSTEM / program), *args], check=check)


def _disks() -> set[str]:
    listed = subprocess.run(
        ["lsblk", "--nodeps", "--noheadings", "--output", "PATH"],
        check=True,
        stdout=subprocess.PIPE,
        text=True,
    ).stdout
    return set(listed.split())
