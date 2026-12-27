"""Finding, unlocking and locking an APFS volume."""

from dataclasses import dataclass

from nbkp.config import ApfsMountConfig
from nbkp.mountengine.errors import DeviceProbeError
from nbkp.mountengine.macos import (
    MacosEngine,
    RunFn,
    TargetState,
    lock_apfs_step,
    read_plist,
    unlock_apfs_step,
)
from nbkp.mountengine.results import LifecycleFailure

_INFO = "diskutil info"

# diskutil's answer for a UUID that no attached drive has.
_NOT_FOUND = "could not find disk"


@dataclass(frozen=True)
class ApfsVolume:
    """An APFS volume, found by its UUID."""

    config: ApfsMountConfig

    @property
    def encrypted(self) -> bool:
        """Return whether its config names a passphrase."""
        return self.config.passphrase_id is not None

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
        locked = info.get("Locked") is True
        device = None if locked else str(info["DeviceIdentifier"])
        return TargetState(
            present=True,
            # Locked also when the config says nothing of an encryption.
            unlocked=not locked if self.encrypted or locked else None,
            device=device,
            # Empty when it is not mounted.
            mountpoint=str(info.get("MountPoint") or "") or None,
            opening=unlock_apfs_step(self.config.volume_uuid, self.config.passphrase_id)
            if locked
            else None,
            closings=(lock_apfs_step(device),)
            if self.encrypted and device is not None
            else (),
        )


def apfs_engine(config: ApfsMountConfig) -> MacosEngine:
    """Return the engine that mounts the APFS volume *config* names."""
    return MacosEngine(ApfsVolume(config))
