"""
What a mount or umount pass produced: its results, failure kinds and steps.

Plain data and pure functions, which the reporting modules read without
depending on the engines, which run the steps.
"""

import enum
from collections.abc import Sequence
from dataclasses import dataclass

from nbkp.config import CredentialId, VolumeSlug
lazy from nbkp.config import LocalVolume, Volume
lazy from nbkp.credentials import CredentialError
lazy from nbkp.mountengine.restore import KeepReason


class MountFailureKind(enum.StrEnum):
    """
    How a mount lifecycle step failed.

    Lives here (not in an engine) so that ``MountCapabilities`` can carry it
    as a typed field and preflight can ``match`` on members instead of string
    literals.
    """

    DEVICE_NOT_PRESENT = enum.auto()
    DRIVE_NOT_SET_UP = enum.auto()
    """The config has no UUID to find the drive by yet."""
    IMAGE_UNREADABLE = enum.auto()
    """A directory on the path of the disk image cannot be searched, so nobody can tell
    whether the image is there."""
    ATTACH_FAILED = enum.auto()
    """The disk image could not be given a device."""
    IMAGE_LEFT_OPEN = enum.auto()
    """The drive of the disk image was pulled out and is back, but what that left of
    the image is still open."""
    IMAGE_MISMATCH = enum.auto()
    """The configured UUID is not the one of what the disk image holds."""
    VOLUME_UUID_MISSING = enum.auto()
    """The disk image holds several volumes, and the config does not say which."""
    PASSPHRASE_ID_MISSING = enum.auto()
    """The volume is encrypted, but its config names no passphrase."""
    PASSPHRASE_NOT_AVAILABLE = enum.auto()
    UNLOCK_FAILED = enum.auto()
    LOGICAL_VOLUME_NOT_FOUND = enum.auto()
    """Its device was opened, but does not hold that logical volume."""
    PARTITION_NOT_FOUND = enum.auto()
    """The volume was unlocked, but no partition in it has the configured UUID."""
    MOUNT_FAILED = enum.auto()
    NOT_AUTHORIZED = enum.auto()
    TOOL_NOT_AVAILABLE = enum.auto()
    MOUNTED_ELSEWHERE = enum.auto()
    """Mounted, but not at the volume's declared path."""
    PROBE_FAILED = enum.auto()
    """A read-only probe (e.g. ``lsblk``) failed, so the device state is
    unknown — distinct from "locked" or "not mounted"."""
    UNREACHABLE = enum.auto()


class UmountFailureKind(enum.StrEnum):
    """How an umount lifecycle step failed."""

    UNMOUNT_FAILED = enum.auto()
    LOCK_FAILED = enum.auto()
    """Unmounted (or not mounted) but still unlocked."""
    DETACH_FAILED = enum.auto()
    """Unmounted and locked, but the disk image is still attached."""
    IMAGE_LEFT_OPEN = enum.auto()
    """A device looks like what is left of the disk image, whose drive was pulled out,
    but nothing tells for sure, so nbkp left it alone."""
    NOT_AUTHORIZED = enum.auto()
    """polkit refused the unmount or lock: no rule grants it."""
    TOOL_NOT_AVAILABLE = enum.auto()
    PROBE_FAILED = enum.auto()
    UNREACHABLE = enum.auto()
    """The host stopped answering, so a drive may be left mounted or unlocked."""
    NOT_ATTEMPTED = enum.auto()
    """The host never answered while mounting, so there was nothing to undo."""


class CompactFailureKind(enum.StrEnum):
    """Why a disk image was not compacted."""

    NOT_COMPACTABLE = enum.auto()
    """Its format cannot shrink, as that of a ``.dmg``."""
    IMAGE_NOT_FOUND = enum.auto()
    ATTACHED = enum.auto()
    """It is in use, so changing it could damage it."""
    ON_BATTERY = enum.auto()
    """Losing power while it is compacted could damage it."""
    PASSPHRASE_ID_MISSING = enum.auto()
    PASSPHRASE_NOT_AVAILABLE = enum.auto()
    PASSPHRASE_REFUSED = enum.auto()
    TOOL_NOT_AVAILABLE = enum.auto()
    PROBE_FAILED = enum.auto()
    COMPACT_FAILED = enum.auto()


class LifecycleStep(enum.StrEnum):
    """A step of the mount lifecycle."""

    COMPACT = enum.auto()
    """Of a disk image, before attaching it."""
    ATTACH = enum.auto()
    UNLOCK = enum.auto()
    ACTIVATE = enum.auto()
    """Of the logical volume in the device."""
    MOUNT = enum.auto()
    UMOUNT = enum.auto()
    DEACTIVATE = enum.auto()
    LOCK = enum.auto()
    DETACH = enum.auto()


@dataclass(frozen=True)
class ImageVolume:
    """A volume that a disk image holds."""

    name: str
    uuid: str | None


@dataclass(frozen=True)
class LifecycleFailure:
    """
    The facts behind a failed mount or umount; the reason is on the result.

    Each field is set only when it applies, and holds data, not prose: the
    message users see is rendered by ``nbkp.disks.output``.
    """

    step: LifecycleStep | None = None
    """The step that failed."""
    exit_code: int | None = None
    """Exit status of the failed command."""
    message: str | None = None
    """The failed command's stderr, or the error's first line."""
    command: str | None = None
    """A probe that failed (``lsblk``, ``findmnt``), or a tool not installed."""
    tool: str | None = None
    """What the engine mounts with, when the host lacks a part of it."""
    device_uuid: str | None = None
    volume_uuid: str | None = None
    """The one that no partition has (``PARTITION_NOT_FOUND``)."""
    partition_uuid: str | None = None
    image: str | None = None
    """The disk image that does not exist (``DEVICE_NOT_PRESENT``), or that lacks the
    configured UUID (``IMAGE_MISMATCH``)."""
    folder: str | None = None
    """The encrypted folder that does not exist, or that nobody can tell of."""
    directory: str | None = None
    """The one that cannot be searched (``IMAGE_UNREADABLE``)."""
    other_device: str | None = None
    """The device that has that UUID instead, if any (``IMAGE_MISMATCH``,
    ``PARTITION_NOT_FOUND``)."""
    left_over: str | None = None
    """The device that is, or looks like, what a pulled out drive left of the disk
    image (``IMAGE_LEFT_OPEN``, ``DEVICE_NOT_PRESENT``)."""
    closing_commands: tuple[str, ...] | None = None
    """What closes it by hand (``IMAGE_LEFT_OPEN``)."""
    image_volumes: tuple[ImageVolume, ...] | None = None
    """What the disk image holds (``IMAGE_MISMATCH``, ``VOLUME_UUID_MISSING``)."""
    logical_volume: str | None = None
    """The one that was not found (``LOGICAL_VOLUME_NOT_FOUND``)."""
    logical_volumes: tuple[str, ...] | None = None
    """The active ones of the container (``LOGICAL_VOLUME_NOT_FOUND``)."""
    mounted_at: str | None = None
    """Where the volume is mounted (``MOUNTED_ELSEWHERE``)."""
    timed_out: bool | None = None
    """The command was stopped because it took too long."""
    passphrase_id: CredentialId | None = None
    passphrase_key: str | None = None
    """The config key that would name the passphrase (``PASSPHRASE_ID_MISSING``)."""
    credential_error: CredentialError | None = None
    """Why the passphrase could not be retrieved (``PASSPHRASE_NOT_AVAILABLE``)."""


# Partition of MountFailureKind by lifecycle stage.  Consumed by
# ``nbkp.disks.output`` to disambiguate "real failure at this stage" (✗)
# from "no action attempted" (⚠).  ``NOT_AUTHORIZED`` appears in both
# because polkit can refuse at either the unlock or the mount step, and
# ``PASSPHRASE_ID_MISSING`` because an image has no unlock step then; the
# column that is actually ``False`` is the one that failed, so including it
# in both colours only the failed cell.
UNLOCK_STAGE_FAILURES: frozenset[MountFailureKind] = frozenset(
    {
        MountFailureKind.PASSPHRASE_ID_MISSING,
        MountFailureKind.PASSPHRASE_NOT_AVAILABLE,
        MountFailureKind.UNLOCK_FAILED,
        MountFailureKind.NOT_AUTHORIZED,
    },
)


MOUNT_STAGE_FAILURES: frozenset[MountFailureKind] = frozenset(
    {
        MountFailureKind.IMAGE_UNREADABLE,
        MountFailureKind.ATTACH_FAILED,
        MountFailureKind.IMAGE_LEFT_OPEN,
        MountFailureKind.IMAGE_MISMATCH,
        MountFailureKind.VOLUME_UUID_MISSING,
        MountFailureKind.PASSPHRASE_ID_MISSING,
        MountFailureKind.LOGICAL_VOLUME_NOT_FOUND,
        MountFailureKind.PARTITION_NOT_FOUND,
        MountFailureKind.MOUNT_FAILED,
        MountFailureKind.MOUNTED_ELSEWHERE,
        MountFailureKind.NOT_AUTHORIZED,
    },
)


def missing_local_tool(volume: Volume, error: BaseException) -> str | None:
    """
    Return the tool an error caught as a connection failure says is not installed.

    Locally, a ``FileNotFoundError`` means ``udisksctl``, ``lsblk`` or
    ``findmnt`` is not installed; it is only a connection failure for a
    remote volume.
    """
    match volume, error:
        case LocalVolume(), FileNotFoundError(filename=str() as tool):
            return tool
        case _:
            return None


@dataclass(frozen=True)
class CompactResult:
    """Result of compacting a disk image, or of finding out that it cannot be."""

    image: str
    reclaimed: str | None = None
    """How much smaller it is, as ``hdiutil`` says it, such as ``754.6 MB``."""
    failure_reason: CompactFailureKind | None = None
    failure: LifecycleFailure | None = None

    @property
    def success(self) -> bool:
        """Return whether nothing kept it from being compacted."""
        return self.failure_reason is None


@dataclass(frozen=True)
class MountResult:
    """
    Result of attempting to mount a single volume.

    Carries the runtime state observed during the lifecycle so that
    ``build_mount_observations`` can reuse it without re-probing, and so the
    effective mountpoint (declared or discovered) can be plumbed downstream.
    """

    volume_slug: VolumeSlug
    success: bool
    failure_reason: MountFailureKind | None = None
    failure: LifecycleFailure | None = None
    device_present: bool | None = None
    attached: bool | None = None
    unlocked: bool | None = None
    mounted: bool | None = None
    cleartext_device: str | None = None
    effective_path: str | None = None
    host_answered: bool = True
    """Whether the volume's host ran any command. If not, the drive is as it was."""
    image_loops: tuple[str, ...] = ()
    """The loop devices its disk image is attached to."""
    compaction: CompactResult | None = None
    """What came of compacting its disk image first. It never fails the mount."""


@dataclass(frozen=True)
class UmountResult:
    """Result of attempting to unmount (and lock) a single volume."""

    volume_slug: VolumeSlug
    success: bool
    failure_reason: UmountFailureKind | None = None
    failure: LifecycleFailure | None = None
    kept: KeepReason | None = None
    """Why the volume was left mounted or unlocked, on a success."""


def any_failed(results: Sequence[MountResult | UmountResult]) -> bool:
    """
    Return whether a mount or umount pass left a volume short of its target state.

    Such a pass fails a command whose purpose it was. For one that mounts drives to do
    something else, :func:`nbkp.disks.severity.any_umount_fatal` decides.
    """
    return any(not r.success for r in results)


def refused_by_polkit(results: Sequence[MountResult | UmountResult]) -> bool:
    """
    Return whether udisks refused a lifecycle step for want of a polkit rule.

    That is the failure ``hosts setup`` fixes, for an unlock or mount as for
    an unmount or lock.
    """
    return any(
        r.failure_reason
        in (MountFailureKind.NOT_AUTHORIZED, UmountFailureKind.NOT_AUTHORIZED)
        for r in results
    )
