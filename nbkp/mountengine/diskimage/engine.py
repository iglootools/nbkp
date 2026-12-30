"""Finding, attaching and detaching a disk image, and unlocking a volume in it."""

from dataclasses import dataclass
from functools import partial

from nbkp.config import DiskImageMountConfig
from nbkp.mountengine.comparison import DriveField, FieldCheck, same
from nbkp.mountengine.diskimage.compaction import compact_image
from nbkp.mountengine.macos import (
    CloseStep,
    MacosEngine,
    OpenStep,
    RunFn,
    TargetState,
    VolumeProblem,
    compare_encryption,
    left_open,
    lock_apfs_step,
    read_image_absence,
    same_place,
    unlock_apfs_step,
)
from nbkp.mountengine.macos_images import (
    AttachedImage,
    AttachedVolume,
    compare_uuid,
    find_volume,
    read_attached_images,
)
from nbkp.mountengine.results import LifecycleFailure, LifecycleStep


@dataclass(frozen=True)
class DiskImage:
    """
    A volume of a disk image.

    Attaching an encrypted image unlocks it, and detaching it locks it: neither is a
    step of its own then. It is one again when the volume in it is encrypted too, which
    is unlocked after attaching the image, and locked before detaching it.
    """

    config: DiskImageMountConfig

    @property
    def encrypted(self) -> bool:
        """Return whether its config names a passphrase."""
        return bool(self.config.unlock_passphrase_ids)

    @property
    def absent(self) -> LifecycleFailure:
        """Return the path that no image is at."""
        return LifecycleFailure(image=self.config.image)

    def read(self, run: RunFn) -> TargetState:
        """Return its state, from the list of attached images."""
        absence = read_image_absence(self.config.image, run)
        attached = self._find_attached(run)
        if absence is not None:
            return (
                left_open(self._read_attached(attached, run), absence)
                if attached is not None
                else absence
            )
        return (
            self._read_attached(attached, run)
            if attached is not None
            else self._detached()
        )

    def compare(self, run: RunFn) -> tuple[FieldCheck, ...] | None:
        """Compare the image, and the volume in it, with the config."""
        image = self._find_attached(run)
        if image is None:
            return None
        config = self.config
        volume = find_volume(image, config.image, config.volume_uuid, run)
        # Without a passphrase, the config says nothing of an encryption.
        return (
            same(DriveField.IMAGE, config.image, config.image),
            *(
                (compare_encryption(DriveField.ENCRYPTION, found=image.encrypted),)
                if config.passphrase_id is not None
                else ()
            ),
            *(
                (compare_uuid(volume, config.volume_uuid),)
                if config.volume_uuid is not None
                else ()
            ),
            *(
                (
                    compare_encryption(
                        DriveField.VOLUME_ENCRYPTION,
                        found=volume.encrypted,
                    ),
                )
                if config.volume_passphrase_id is not None
                and isinstance(volume, AttachedVolume)
                else ()
            ),
        )

    def _find_attached(self, run: RunFn) -> AttachedImage | None:
        return next(
            (
                image
                for image in read_attached_images(run)
                if same_place(image.path, self.config.image)
            ),
            None,
        )

    @property
    def _unlocked_by_attaching(self) -> bool:
        return (
            self.config.passphrase_id is not None
            and self.config.volume_passphrase_id is None
        )

    def _detached(self) -> TargetState:
        by_attaching = self._unlocked_by_attaching
        return TargetState(
            present=True,
            unlocked=False if self.encrypted else None,
            attached=None if by_attaching else False,
            opening=OpenStep(
                LifecycleStep.UNLOCK if by_attaching else LifecycleStep.ATTACH,
                [
                    *("diskutil", "image", "attach"),
                    *("--stdinpassphrase", "--noMount", self.config.image),
                ],
                self.config.passphrase_id,
            ),
        )

    def _read_attached(self, image: AttachedImage, run: RunFn) -> TargetState:
        found = find_volume(image, self.config.image, self.config.volume_uuid, run)
        problem = found if isinstance(found, VolumeProblem) else None
        volume = None if isinstance(found, VolumeProblem) else found
        # Locked also when the config says nothing of an encryption.
        locked = volume is not None and volume.locked
        by_attaching = self._unlocked_by_attaching and not locked
        nested = self.config.volume_passphrase_id is not None
        device = volume.device if volume is not None and not locked else None
        detach = CloseStep(
            LifecycleStep.LOCK if by_attaching else LifecycleStep.DETACH,
            ["diskutil", "eject", image.devices[0]],
            detaches_image=True,
        )
        return TargetState(
            present=True,
            unlocked=not locked if nested or locked else True if by_attaching else None,
            attached=None if by_attaching else True,
            device=device,
            mountpoint=volume.mountpoint if volume is not None else None,
            image_disk=image.devices[0],
            image_mountpoints=tuple(image.mountpoints.values()),
            opening=unlock_apfs_step(
                volume.device,
                self.config.volume_passphrase_id,
                "volume-passphrase-id",
            )
            if volume is not None and locked
            else None,
            closings=(
                *((lock_apfs_step(device),) if nested and device is not None else ()),
                detach,
            ),
            problem=problem,
        )


def disk_image_engine(config: DiskImageMountConfig) -> MacosEngine:
    """Return the engine that mounts the image *config* names."""
    return MacosEngine(
        DiskImage(config),
        compact=partial(compact_image, config)
        if config.compacts_before_mount
        else None,
    )
