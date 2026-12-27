"""Finding, attaching and detaching a disk image."""

from dataclasses import dataclass

from nbkp.config import DiskImageMountConfig
from nbkp.mountengine.macos import (
    MacosEngine,
    RunFn,
    TargetState,
    read_attached_images,
    same_place,
)
from nbkp.mountengine.results import LifecycleFailure


@dataclass(frozen=True)
class DiskImage:
    """
    A disk image.

    Attaching an encrypted one unlocks it, and detaching it locks it: neither is a step
    of its own then.
    """

    config: DiskImageMountConfig

    @property
    def passphrase_id(self) -> str | None:
        """Return the id of the passphrase that unlocks it, ``None`` without one."""
        return self.config.passphrase_id

    @property
    def absent(self) -> LifecycleFailure:
        """Return the path that no image is at."""
        return LifecycleFailure(image=self.config.image)

    def read(self, run: RunFn) -> TargetState:
        """Return its state, from the list of attached images."""
        if run(["test", "-e", self.config.image]).returncode != 0:
            return TargetState(present=False)
        encrypted = self.config.passphrase_id is not None
        attached = next(
            (
                image
                for image in read_attached_images(run)
                if same_place(image.path, self.config.image)
            ),
            None,
        )
        if attached is None:
            return (
                TargetState(present=True, unlocked=False)
                if encrypted
                else TargetState(present=True, attached=False)
            )
        return TargetState(
            present=True,
            unlocked=True if encrypted else None,
            attached=None if encrypted else True,
            device=attached.volume,
            closable=attached.devices[0],
            mountpoint=attached.mountpoint,
            image_mountpoints=attached.mountpoints,
        )

    def open_command(self) -> list[str]:
        """Return the command that attaches it without mounting it."""
        return [
            *("diskutil", "image", "attach"),
            *("--stdinpassphrase", "--noMount", self.config.image),
        ]

    def close_command(self, closable: str) -> list[str]:
        """Return the command that detaches it."""
        return ["diskutil", "eject", closable]


def disk_image_engine(config: DiskImageMountConfig) -> MacosEngine:
    """Return the engine that mounts the image *config* names."""
    return MacosEngine(DiskImage(config))
