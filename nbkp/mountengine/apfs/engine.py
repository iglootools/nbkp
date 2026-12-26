"""Finding, unlocking and locking an APFS volume."""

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
    """An APFS volume, found by its UUID."""

    config: ApfsMountConfig

    @property
    def passphrase_id(self) -> str | None:
        """Return the id of the passphrase that unlocks it, ``None`` without one."""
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
        locked = info.get("Locked") is True
        encrypted = self.config.passphrase_id is not None
        device = None if locked else str(info["DeviceIdentifier"])
        return TargetState(
            present=True,
            # Locked also when the config says nothing of an encryption.
            unlocked=not locked if encrypted or locked else None,
            device=device,
            closable=device if encrypted else None,
            # Empty when it is not mounted.
            mountpoint=str(info.get("MountPoint") or "") or None,
        )

    def open_command(self) -> list[str]:
        """Return the command that unlocks it without mounting it."""
        return [
            *("diskutil", "apfs", "unlockVolume", self.config.volume_uuid),
            *("-stdinpassphrase", "-nomount"),
        ]

    def close_command(self, closable: str) -> list[str]:
        """Return the command that locks it."""
        return ["diskutil", "apfs", "lockVolume", closable]


def apfs_engine(config: ApfsMountConfig) -> MacosEngine:
    """Return the engine that mounts the APFS volume *config* names."""
    return MacosEngine(ApfsVolume(config))
