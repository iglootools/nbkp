"""
udisks2 (``udisksctl``) command builders for mount/umount and LUKS unlock/lock.

All functions are pure — they receive devices and return command lists. No host
calls at this layer.

udisks is authorized purely by polkit (no ``sudo``).  ``--no-user-interaction``
makes every call non-interactive: polkit either grants via a pre-installed rule
or denies (no prompt).  The passphrase for ``unlock`` is piped to
``--key-file /dev/stdin`` and must be written **without a trailing newline**
(udisks reads the key file's raw bytes).
"""

import re

from nbkp.mountengine.udisks.device import (
    CleartextDevice,
    LogicalVolumeDevice,
    LoopDevice,
    MountableDevice,
    VolumeDevice,
)

# ``udisksctl unlock`` prints e.g. "Unlocked /dev/sdb1 as /dev/dm-0." — capture
# the cleartext device it created.
_UNLOCKED_AS_RE = re.compile(r"\bas\s+(/dev/\S+?)\.?\s*$", re.MULTILINE)


def parse_unlocked_device(stdout: str) -> CleartextDevice | None:
    """
    Extract the cleartext device from ``udisksctl unlock`` output.

    Returns the device udisks reported (e.g. ``/dev/dm-0``), or
    ``None`` if the output didn't match.  Reading udisks's own output is
    race-free, unlike re-probing with ``lsblk`` immediately after unlock —
    the cleartext device node and its sysfs entry appear asynchronously, so a
    prompt ``lsblk`` can miss the crypt child.
    """
    match = _UNLOCKED_AS_RE.search(stdout)
    return CleartextDevice(match.group(1)) if match else None


def cleartext_mapper_name(luks_uuid: str) -> str:
    """
    Fallback name udisks gives the unlocked device for a LUKS container.

    ``luks-<UUID>`` (lowercase) is only the default.  Two things override it:
    a **LUKS2 header label** (a container labelled ``seagate8tb-luks`` unlocks
    as ``/dev/mapper/seagate8tb-luks``) and an ``/etc/crypttab`` entry.  Used
    only where no unlocked device exists to inspect — fstab examples and auth
    docs; runtime detection discovers the actual device rather than assuming
    this name (see :func:`mountengine.udisks.detection.discover_cleartext_device`).
    """
    return f"luks-{luks_uuid.lower()}"


def build_attach_command(image: str) -> list[str]:
    """
    Build command to attach a disk image to a loop device via udisksctl.

    udisksctl opens the file itself, so with the permissions of the user nbkp runs as.

    Returns e.g.::

        ["udisksctl", "loop-setup", "--file", "/srv/docs.img",
         "--no-user-interaction"]
    """
    return ["udisksctl", "loop-setup", "--file", image, "--no-user-interaction"]


def build_detach_command(loop: LoopDevice) -> list[str]:
    """
    Build command to detach the disk image of a loop device via udisksctl.

    It succeeds on a device still in use, which is then only detached later.

    Returns e.g.::

        ["udisksctl", "loop-delete", "-b", "/dev/loop0", "--no-user-interaction"]
    """
    return ["udisksctl", "loop-delete", "-b", loop.path, "--no-user-interaction"]


def build_unlock_command(device: VolumeDevice) -> list[str]:
    """
    Build command to unlock the LUKS container on *device* via udisksctl.

    Passphrase is read from stdin (``--key-file /dev/stdin``).

    Returns e.g.::

        ["udisksctl", "unlock", "-b", "/dev/disk/by-uuid/5941f273-...",
         "--key-file", "/dev/stdin", "--no-user-interaction"]
    """
    return [
        "udisksctl",
        "unlock",
        "-b",
        device.path,
        "--key-file",
        "/dev/stdin",
        "--no-user-interaction",
    ]


def build_lock_command(device: VolumeDevice) -> list[str]:
    """
    Build command to lock the encrypted *device* via udisksctl.

    Returns e.g.::

        ["udisksctl", "lock", "-b", "/dev/disk/by-uuid/5941f273-...",
         "--no-user-interaction"]
    """
    return [
        "udisksctl",
        "lock",
        "-b",
        device.path,
        "--no-user-interaction",
    ]


UDISKS = "org.freedesktop.UDisks2"
UDISKS_PATH = "/org/freedesktop/UDisks2"

# udisksctl has no command for these. This one never asks for an authorization either.
_CALL_UDISKS = [
    "busctl",
    "--system",
    "--allow-interactive-authorization=no",
    "call",
    UDISKS,
]


def build_enable_lvm_command() -> list[str]:
    """
    Build command to have udisks load its LVM module, which it does on demand only.

    It succeeds when the module is loaded already.
    """
    return [
        *_CALL_UDISKS,
        f"{UDISKS_PATH}/Manager",
        f"{UDISKS}.Manager",
        *("EnableModule", "sb", "lvm2", "true"),
    ]


def build_activate_command(device: LogicalVolumeDevice) -> list[str]:
    """Build command to give a logical volume its device."""
    return _call_logical_volume(device, "Activate")


def build_deactivate_command(device: LogicalVolumeDevice) -> list[str]:
    """Build command to remove the device of a logical volume, which frees LUKS."""
    return _call_logical_volume(device, "Deactivate")


def _call_logical_volume(device: LogicalVolumeDevice, method: str) -> list[str]:
    path = "/".join(map(object_name, (device.group, device.name)))
    return [
        *_CALL_UDISKS,
        f"{UDISKS_PATH}/lvm/{path}",
        f"{UDISKS}.LogicalVolume",
        *(method, "a{sv}", "1", "auth.no_user_interaction", "b", "true"),
    ]


def build_rescan_command(loop: LoopDevice) -> list[str]:
    """Build command to have the kernel read the partition table of *loop* again."""
    return [
        *_CALL_UDISKS,
        f"{UDISKS_PATH}/block_devices/{object_name(loop.path.rpartition('/')[2])}",
        f"{UDISKS}.Block",
        *("Rescan", "a{sv}", "1", "auth.no_user_interaction", "b", "true"),
    ]


def object_name(name: str) -> str:
    """Return *name* as udisks writes it in an object path: "dm-0" is "dm_2d0"."""
    return re.sub(r"[^A-Za-z0-9_]", lambda char: f"_{ord(char[0]):02x}", name)


def build_mount_command(device: MountableDevice) -> list[str]:
    """
    Build command to mount a block device via udisksctl.

    ``device`` is the *discovered* cleartext mapper for encrypted volumes
    (``/dev/mapper/luks-<uuid>``, or the LUKS2 header label / crypttab name
    when either is set), or ``/dev/disk/by-uuid/<fs-uuid>`` for unencrypted
    ones.  With a matching ``/etc/fstab`` entry udisks mounts at the declared
    path; otherwise at ``/run/media/<user>/<label>``.

    No ``-o`` is passed: nbkp never injects mount options.  udisks rejects any
    option not on its allowlist (``OptionNotPermitted``), so injecting e.g.
    ``user_subvol_rm_allowed`` would fail the mount on a host that hasn't
    allowlisted it.  Mount options must instead come from ``/etc/fstab`` or
    ``/etc/udisks2/mount_options.conf`` (see the mount-management internals
    docs); preflight then verifies the resulting live mount.

    Returns e.g.::

        ["udisksctl", "mount", "-b", "/dev/mapper/luks-5941f273-...",
         "--no-user-interaction"]
    """
    return ["udisksctl", "mount", "-b", device.path, "--no-user-interaction"]


def build_unmount_command(device: str) -> list[str]:
    """
    Build command to unmount *device*, as the kernel names it, via udisksctl.

    Returns e.g.::

        ["udisksctl", "unmount", "-b", "/dev/mapper/luks-5941f273-...",
         "--no-user-interaction"]
    """
    return ["udisksctl", "unmount", "-b", device, "--no-user-interaction"]
