"""Finding, unlocking and locking an APFS volume."""

from dataclasses import dataclass
from typing import Any

from nbkp.config import ApfsMountConfig
from nbkp.mountengine.comparison import DriveField, FieldCheck, same
from nbkp.mountengine.errors import DeviceProbeError
from nbkp.mountengine.macos import (
    MacosEngine,
    RunFn,
    TargetState,
    VolumeProblem,
    compare_encryption,
    is_encrypted,
    lock_apfs_step,
    read_plist,
    unlock_apfs_step,
)
from nbkp.mountengine.results import LifecycleFailure, MountFailureKind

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
        uuid = self.config.volume_uuid
        if uuid is None:
            return TargetState(
                present=False,
                problem=VolumeProblem(
                    MountFailureKind.DRIVE_NOT_SET_UP,
                    LifecycleFailure(),
                ),
            )
        info = self._read_info(uuid, run)
        if info is None:
            return TargetState(present=False)
        locked = info.get("Locked") is True
        device = None if locked else str(info["DeviceIdentifier"])
        return TargetState(
            present=True,
            # Locked also when the config says nothing of an encryption.
            unlocked=not locked if self.encrypted or locked else None,
            device=device,
            # Empty when it is not mounted.
            mountpoint=str(info.get("MountPoint") or "") or None,
            opening=unlock_apfs_step(uuid, self.config.passphrase_id)
            if locked
            else None,
            closings=(lock_apfs_step(device),)
            if self.encrypted and device is not None
            else (),
        )

    def compare(self, run: RunFn) -> tuple[FieldCheck, ...] | None:
        """Compare what ``diskutil info`` says with the config."""
        uuid = self.config.volume_uuid
        info = self._read_info(uuid, run) if uuid is not None else None
        if uuid is None or info is None:
            return None
        return (
            same(DriveField.VOLUME_UUID, uuid, uuid),
            # Without a passphrase, the config says nothing of an encryption.
            *(
                (compare_encryption(DriveField.ENCRYPTION, found=is_encrypted(info)),)
                if self.encrypted
                else ()
            ),
        )

    def _read_info(self, uuid: str, run: RunFn) -> dict[str, Any] | None:
        """Return what ``diskutil`` says of it, ``None`` when no drive has it."""
        info = read_plist(["diskutil", "info", "-plist", uuid], run)
        if not info.get("Error"):
            return info
        message = str(info.get("ErrorMessage", ""))
        if _NOT_FOUND in message.lower():
            return None
        raise DeviceProbeError(command=_INFO, returncode=1, stderr=message)


def apfs_engine(config: ApfsMountConfig) -> MacosEngine:
    """Return the engine that mounts the APFS volume *config* names."""
    return MacosEngine(ApfsVolume(config))
