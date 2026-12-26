"""Finding, attaching and detaching an encrypted disk image."""

import os
from dataclasses import dataclass

from nbkp.config import DiskImageMountConfig
from nbkp.mountengine.macos import MacosEngine, RunFn, TargetState, read_plist
from nbkp.mountengine.results import LifecycleFailure


@dataclass(frozen=True)
class DiskImage:
    """An encrypted disk image: attaching it unlocks it, and detaching it locks it."""

    config: DiskImageMountConfig

    @property
    def passphrase_id(self) -> str:
        """Return the id of the passphrase that unlocks it."""
        return self.config.passphrase_id

    @property
    def absent(self) -> LifecycleFailure:
        """Return the path that no image is at."""
        return LifecycleFailure(image=self.config.image)

    def read(self, run: RunFn) -> TargetState:
        """
        Return its state, from the list of attached images.

        Never from ``diskutil image info``, which opens the image, and so asks for its
        passphrase in a dialog.
        """
        if run(["test", "-e", self.config.image]).returncode != 0:
            return TargetState(present=False)
        attached = read_plist(["hdiutil", "info", "-plist"], run)
        path = os.path.realpath(self.config.image)
        entities = next(
            (
                image["system-entities"]
                for image in attached.get("images", [])
                if os.path.realpath(image.get("image-path", "")) == path
            ),
            [],
        )
        if not entities:
            return TargetState(present=True)
        # The whole disk comes first, and its volume last, after its partitions and
        # the APFS container.
        volume = next((e for e in entities if e.get("mount-point")), entities[-1])
        return TargetState(
            present=True,
            unlocked=True,
            device=volume["dev-entry"],
            lockable=entities[0]["dev-entry"],
            mountpoint=volume.get("mount-point") or None,
        )

    def unlock_command(self) -> list[str]:
        """Return the command that attaches it without mounting it."""
        return [
            *("diskutil", "image", "attach"),
            *("--stdinpassphrase", "--noMount", self.config.image),
        ]

    def lock_command(self, lockable: str) -> list[str]:
        """Return the command that detaches it."""
        return ["diskutil", "eject", lockable]


def disk_image_engine(config: DiskImageMountConfig) -> MacosEngine:
    """Return the engine that mounts the image *config* names."""
    return MacosEngine(DiskImage(config))
