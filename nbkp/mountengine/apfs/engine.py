"""Finding, unlocking and locking an encrypted APFS volume."""

from dataclasses import dataclass

from nbkp.config import ApfsMountConfig
from nbkp.mountengine.errors import DeviceProbeError
from nbkp.mountengine.macos import MacosEngine, RunFn, TargetState, read_plist
from nbkp.mountengine.results import LifecycleFailure

_INFO = "diskutil info"

# diskutil's answer for a UUID that no attached drive has.
_NOT_FOUND = "could not find disk"


@dataclass(frozen=True)
class ApfsVolume:
    """An encrypted APFS volume, found by its UUID."""

    config: ApfsMountConfig

    @property
    def passphrase_id(self) -> str:
        """Return the id of the passphrase that unlocks it."""
        return self.config.passphrase_id

    @property
    def absent(self) -> LifecycleFailure:
        """Return the UUID that no drive has."""
        return LifecycleFailure(device_uuid=self.config.volume_uuid)

    def read(self, run: RunFn) -> TargetState:
        """Return its state, from ``diskutil info``."""
        info = read_plist(["diskutil", "info", "-plist", self.config.volume_uuid], run)
        if info.get("Error"):
            message = str(info.get("ErrorMessage", ""))
            if _NOT_FOUND in message.lower():
                return TargetState(present=False)
            raise DeviceProbeError(command=_INFO, returncode=1, stderr=message)
        unlocked = info.get("Locked") is not True
        device = str(info["DeviceIdentifier"]) if unlocked else None
        return TargetState(
            present=True,
            unlocked=unlocked,
            device=device,
            lockable=device,
            # Empty when it is not mounted.
            mountpoint=str(info.get("MountPoint") or "") or None,
        )

    def unlock_command(self) -> list[str]:
        """Return the command that unlocks it without mounting it."""
        return [
            *("diskutil", "apfs", "unlockVolume", self.config.volume_uuid),
            *("-stdinpassphrase", "-nomount"),
        ]

    def lock_command(self, lockable: str) -> list[str]:
        """Return the command that locks it."""
        return ["diskutil", "apfs", "lockVolume", lockable]


def apfs_engine(config: ApfsMountConfig) -> MacosEngine:
    """Return the engine that mounts the APFS volume *config* names."""
    return MacosEngine(ApfsVolume(config))
