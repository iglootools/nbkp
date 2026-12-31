"""What probing observed about a volume's host and device: the mount capabilities."""

from pydantic import BaseModel, ConfigDict

from nbkp.mountengine.results import MountFailureKind


class MountToolCapabilities(BaseModel):
    """
    Mount management tool availability on a host.

    ``None`` when no engine used there needs to know.

    Probed once per SSH endpoint when any volume on that host has
    mount config.  Tool *availability* is host-level; tool *need*
    depends on volume config and is evaluated during error interpretation.
    """

    model_config = ConfigDict(frozen=True)

    has_udisksctl: bool | None = None
    udisksd_running: bool | None = None
    has_btrfs_module: bool | None = None
    has_lvm_module: bool | None = None
    """Whether udisks can open and close LVM logical volumes."""
    has_findmnt: bool | None = None
    has_lsblk: bool | None = None
    has_udevadm: bool | None = None
    has_stdio_bridge: bool | None = None
    has_python: bool | None = None
    """Whether the partitions inside an encrypted volume can be opened."""
    tcrypt_enabled: bool | None = None
    """Whether udisks was told to unlock VeraCrypt volumes."""

    has_gocryptfs: bool | None = None
    has_fusermount: bool | None = None
    """Whether a normal user can unmount what a FUSE program shows."""

    has_fscrypt: bool | None = None
    fscrypt_set_up: bool | None = None
    """Whether fscrypt has its settings, without which it does nothing."""

    has_diskutil: bool | None = None
    macos_version: str | None = None
    """As ``sw_vers`` prints it."""
    macos_supported: bool | None = None
    """Whether that version has every command the macOS engines run."""

    has_veracrypt: bool | None = None
    veracrypt_uses_fuse_t: bool | None = None
    """Whether it is the build that uses FUSE-T, and FUSE-T is there."""
    veracrypt_version: str | None = None
    veracrypt_supported: bool | None = None
    """Whether that version is recent enough."""


class MountCapabilities(BaseModel):
    """
    Volume-specific mount diagnostics (config checks + runtime state).

    Host-level tool availability (udisksctl, udisksd, etc.) lives on
    ``MountToolCapabilities`` at the SSH endpoint level.  This model captures
    only volume-specific config validation and runtime mount state.
    """

    model_config = ConfigDict(frozen=True)

    # fstab config check (only meaningful when ``volume.path`` is declared —
    # udisks needs an fstab entry mapping the device to that fixed path)
    has_fstab_entry: bool | None = None
    fstab_target: str | None = None  # noqa: DC06 -- in `nbkp preflight check -o json`
    """The mountpoint of the fstab entry for ``volume.path``, if any."""
    fstab_source: str | None = None
    """The device spec of that fstab entry (``UUID=…``, ``/dev/mapper/…``).
    ``has_fstab_entry`` is ``False`` when it names a different device."""

    # Runtime mount state (probed during observation)
    device_present: bool | None = None
    """Whether the drive is plugged in, or the disk image exists."""
    attached: bool | None = None
    """Whether the disk image is attached, for an engine that does so in a step of its
    own."""
    unlocked: bool | None = None
    mounted: bool | None = None
    cleartext_device: str | None = None
    effective_path: str | None = None
    image_mountpoints: tuple[str, ...] = ()
    """Where all that the disk image holds is mounted, this volume included."""
    container_mountpoints: tuple[str, ...] = ()
    """The same, for an encrypted volume or LVM that holds several."""
    mount_failure_reason: MountFailureKind | None = None
    """Why the lifecycle step failed, when it failed for a known cause.
    Used by preflight to upgrade the generic VOLUME_NOT_MOUNTED to a more
    specific error like POLKIT_RULES_MISSING."""
