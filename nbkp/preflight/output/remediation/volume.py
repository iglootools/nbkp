"""
Fixes for volume errors.

Sentinels, devices, fstab, unlocking, mounting and polkit rules.
"""

import shlex
from pathlib import PurePosixPath
from typing import assert_never

from rich.console import RenderableType

from nbkp.config import (
    LOCAL_HOST_SLUG,
    ApfsMountConfig,
    CredentialId,
    DiskImageMountConfig,
    FscryptMountConfig,
    GocryptfsMountConfig,
    LocalVolume,
    MountConfig,
    RemoteVolume,
    UdisksMountConfig,
    VeraCryptEncryptionConfig,
    VeraCryptMountConfig,
    folder_of,
    holders,
    image_location,
    image_of,
    possible_holders,
)
from nbkp.config.output import host_label
from nbkp.disks import (
    POLKIT_RULES_PATH,
    TCRYPT_CONF,
    VERACRYPT,
    DriveCheck,
    LeftOver,
    LoopDevice,
    build_attach_command,
    build_detach_command,
    build_open_options,
    fixable,
    not_fixable,
)
from nbkp.disks.output import format_field_check
from nbkp.fsprotocol import (
    VOLUME_SENTINEL,
)
from nbkp.preflight.output.identity import volume_conflict_message
from nbkp.preflight.output.remediation.common import (
    FIX,
    STEP,
    Lines,
    TroubleshootContext,
    cleartext_device,
    credential_lines,
    device_path,
    format_command,
    format_line,
    fstab_line,
    id_conflict_fix,
    sentinel_fix,
    sentinel_unreadable_fix,
    volume_command,
)
from nbkp.preflight.status.volume import VolumeErrorKind, VolumeStatus
from nbkp.remote.ssh import (
    wrap_cmd,
)


def format_volume_error_fix(
    vol_status: VolumeStatus,
    error: VolumeErrorKind,
    ctx: TroubleshootContext,
) -> Lines:
    """Return the fix for the volume error *error* on the volume *vol_status*."""
    vol = vol_status.config
    match error:
        case VolumeErrorKind.SENTINEL_NOT_FOUND:
            return sentinel_fix(vol, vol.path or "<volume-path>", ctx)
        case VolumeErrorKind.SENTINEL_UNREADABLE:
            return sentinel_unreadable_fix(
                vol,
                vol.path or "<volume-path>",
                VOLUME_SENTINEL,
                ctx,
            )
        case VolumeErrorKind.ID_CONFLICT | VolumeErrorKind.ID_UNKNOWN:
            message = volume_conflict_message(ctx.identity, vol_status.slug)
            return id_conflict_fix(message)
        case VolumeErrorKind.VOLUME_NOT_MOUNTED:
            return [
                format_line(FIX, "Volume is not mounted. Mount it with:"),
                format_command(
                    ctx.invocation.command("disks", "mount", "-v", vol_status.slug),
                    STEP,
                ),
            ]
        case VolumeErrorKind.VOLUME_MOUNTED_ELSEWHERE:
            return _mounted_elsewhere_fix(vol_status, ctx)
        case VolumeErrorKind.DEVICE_NOT_PRESENT:
            return _device_not_present_fix(vol, ctx)
        case VolumeErrorKind.DRIVE_NOT_SET_UP:
            return _drive_not_set_up_fix(vol, ctx)
        case VolumeErrorKind.DRIVE_MISMATCH:
            return _drive_mismatch_fix(vol_status, ctx)
        case VolumeErrorKind.DRIVE_UNREADABLE:
            return _drive_unreadable_fix(vol_status, ctx)
        case VolumeErrorKind.IMAGE_NOT_FOUND:
            return _image_not_found_fix(vol, ctx)
        case VolumeErrorKind.IMAGE_NOT_ON_VOLUME:
            return _image_not_on_volume_fix(vol, ctx)
        case VolumeErrorKind.IMAGE_UNREADABLE:
            return _image_unreadable_fix(vol, ctx)
        case VolumeErrorKind.ATTACH_FAILED:
            return _attach_failed_fix(vol, ctx)
        case VolumeErrorKind.IMAGE_LEFT_OPEN:
            return _image_left_open_fix(vol, ctx)
        case VolumeErrorKind.IMAGE_MISMATCH:
            return _image_mismatch_fix(vol, ctx)
        case VolumeErrorKind.VOLUME_UUID_MISSING:
            return _volume_uuid_missing_fix(vol_status)
        case VolumeErrorKind.FSTAB_MOUNTPOINT_MISMATCH:
            return _fstab_mountpoint_mismatch_fix(vol_status, ctx)
        case VolumeErrorKind.POLKIT_RULES_MISSING:
            return _polkit_rules_missing_fix(vol, ctx)
        case VolumeErrorKind.PASSPHRASE_ID_MISSING:
            return _passphrase_id_missing_fix(vol_status, ctx)
        case VolumeErrorKind.PASSPHRASE_NOT_AVAILABLE:
            return _passphrase_not_available_fix(vol_status, ctx)
        case VolumeErrorKind.UNLOCK_FAILED:
            return _unlock_failed_fix(vol_status, ctx)
        case VolumeErrorKind.LOGICAL_VOLUME_NOT_FOUND:
            return _logical_volume_not_found_fix(vol, ctx)
        case VolumeErrorKind.PARTITION_NOT_FOUND:
            return _partition_not_found_fix(vol, ctx)
        case VolumeErrorKind.MOUNT_FAILED:
            return _mount_failed_fix(vol, vol.mount, ctx)
        case VolumeErrorKind.SSH_ENDPOINT_INACTIVE:
            return [format_line(FIX, "Fix the SSH endpoint errors reported above.")]


def _drive_mismatch_fix(vol_status: VolumeStatus, ctx: TroubleshootContext) -> Lines:
    check = _drive_of(vol_status)
    if check is None:
        return []
    labels, others = fixable(check), not_fixable(check)
    return [
        *(format_field_check(field) for field in (*labels, *others)),
        *(
            [
                format_line(FIX, "If the config is right, give the drive its labels:"),
                format_command(
                    ctx.invocation.command(
                        "disks",
                        "fix-script",
                        "-v",
                        vol_status.slug,
                    ),
                    STEP,
                ),
            ]
            if labels
            else []
        ),
        *(
            [
                format_line(FIX, "If its disk is new, create the drive on it:"),
                format_command(
                    ctx.invocation.command(
                        "disks",
                        "create-script",
                        "-v",
                        vol_status.slug,
                    ),
                    STEP,
                ),
            ]
            if any(field.contents == () for field in others)
            else []
        ),
        format_line(
            FIX,
            "If the drive is the right one, correct its section of"
            f" {ctx.volume_paths.get(vol_status.slug, 'the config')}."
            " Otherwise, attach the one that the config describes.",
        ),
    ]


def _drive_unreadable_fix(
    vol_status: VolumeStatus,
    ctx: TroubleshootContext,
) -> Lines:
    check = _drive_of(vol_status)
    detail = check.detail if check is not None else None
    return [
        *([format_line(FIX, detail)] if detail is not None else []),
        format_line(FIX, "Once that works, compare the drive again:"),
        format_command(
            ctx.invocation.command("disks", "check", "-v", vol_status.slug),
            STEP,
        ),
    ]


def _drive_of(vol_status: VolumeStatus) -> DriveCheck | None:
    diagnostics = vol_status.diagnostics
    return diagnostics.drive if diagnostics is not None else None


def _device_not_present_fix(
    vol: LocalVolume | RemoteVolume,
    ctx: TroubleshootContext,
) -> Lines:
    mount = vol.mount
    match mount:
        case UdisksMountConfig():
            device = device_path(mount)
            return [
                format_line(FIX, "Plug in the drive and verify:"),
                format_command(shlex.join(["ls", "-la", device])),
                format_line(FIX, "Or with systemd:"),
                format_command(shlex.join(["udevadm", "info", device])),
            ]
        case ApfsMountConfig(volume_uuid=uuid):
            return [
                format_line(FIX, "Plug in the drive and verify:"),
                format_command(shlex.join(["diskutil", "info", uuid or _NO_UUID])),
                format_line(FIX, "List the APFS volumes and their UUIDs with:"),
                format_command("diskutil apfs list"),
            ]
        case (
            DiskImageMountConfig()
            | VeraCryptMountConfig()
            | GocryptfsMountConfig()
            | FscryptMountConfig()
        ):
            return _image_not_found_fix(vol, ctx)
        case None:
            return [format_line(FIX, "Plug in the drive.")]
        case _:
            assert_never(mount)


# For a command to copy when the config has none. A volume without one is reported as
# not set up, before anything that would name it.
_NO_UUID = "<volume-uuid>"


def _drive_not_set_up_fix(
    vol: LocalVolume | RemoteVolume,
    ctx: TroubleshootContext,
) -> Lines:
    def command(name: str) -> RenderableType:
        return format_command(
            ctx.invocation.command("disks", name, "-v", vol.slug),
            STEP,
        )

    if isinstance(vol.mount, ApfsMountConfig):
        return [
            format_line(FIX, "If the volume exists already, find its UUID with:"),
            format_command("diskutil apfs list", STEP),
            format_line(FIX, "For a new one, create it with:"),
            command("create-script"),
            format_line(FIX, "Then add its UUID to its `mount`, as `volume-uuid`."),
        ]
    return [
        format_line(FIX, "If the drive is formatted already, find its UUID with:"),
        command("detect"),
        format_line(FIX, "For a new drive, choose a device-uuid with `uuidgen`, then:"),
        command("create-script"),
    ]


def _image_not_found_fix(
    vol: LocalVolume | RemoteVolume,
    ctx: TroubleshootContext,
) -> Lines:
    return [
        *_where_it_is_missing(vol, ctx),
        *_left_over(vol, ctx),
        *_mounted_there(vol, ctx),
        *_mount_holder_fix(vol, ctx),
        *(
            [
                format_line(
                    FIX,
                    "Otherwise, correct the volume's"
                    f" {_folder_setting(vol)}, or restore the folder. To create a new"
                    " one:",
                ),
                format_command(
                    ctx.invocation.command("disks", "create-script", "-v", vol.slug),
                    STEP,
                ),
            ]
            if folder_of(vol) is not None
            else [
                format_line(
                    FIX,
                    "Otherwise, correct the volume's image, or restore the file.",
                ),
            ]
        ),
    ]


def _folder_setting(vol: LocalVolume | RemoteVolume) -> str:
    return "path" if isinstance(vol.mount, FscryptMountConfig) else "encrypted-dir"


def _what_holds(vol: LocalVolume | RemoteVolume) -> str:
    return "encrypted folder" if folder_of(vol) is not None else "disk image"


def _image_not_on_volume_fix(
    vol: LocalVolume | RemoteVolume,
    ctx: TroubleshootContext,
) -> Lines:
    names = " and ".join(f"'{s}'" for s in holders(ctx.config.volumes)[vol.slug])
    holder = f"Volume {names}" if names else "The volume it should be on"
    return [
        *_where_it_is_missing(vol, ctx),
        *_left_over(vol, ctx),
        format_line(
            FIX,
            f"{holder} is mounted,"
            f" so plugging in a drive does not help: the {_what_holds(vol)} was moved,"
            " renamed or deleted. Look for it:",
        ),
        volume_command(["ls", "-la", _nearest_directory(vol, ctx)], vol, ctx),
        format_line(FIX, "Then correct the config of the volume, or restore it."),
    ]


def _image_left_open_fix(
    vol: LocalVolume | RemoteVolume,
    ctx: TroubleshootContext,
) -> Lines:
    return [
        format_line(
            FIX,
            "The drive with the image was pulled out while the image was attached. What"
            " was open then cannot be relied on, even with the drive back. Close it:",
        ),
        _disks_umount(vol, ctx),
    ]


def _disks_umount(
    vol: LocalVolume | RemoteVolume,
    ctx: TroubleshootContext,
) -> RenderableType:
    return format_command(
        ctx.invocation.command("disks", "umount", "-v", vol.slug),
        STEP,
    )


def _left_over(vol: LocalVolume | RemoteVolume, ctx: TroubleshootContext) -> Lines:
    """Return how to close what a pulled out drive left of the disk image, if any."""
    match ctx.facts.left_over_images.get(vol.slug):
        case None:
            return []
        case LeftOver(is_certain=True, device=device):
            return [
                format_line(
                    FIX,
                    f"It is still open on {device}, from before its drive was pulled"
                    " out. Close it:",
                ),
                _disks_umount(vol, ctx),
            ]
        case LeftOver(device=device, closing_commands=commands):
            return [
                format_line(
                    FIX,
                    f"{device} looks like what is left of it since its drive was pulled"
                    " out, but nothing tells for sure. If it is, close it:",
                ),
                *(
                    format_command(
                        wrap_cmd(list(command), vol, ctx.resolved_endpoints),
                        STEP,
                    )
                    for command in commands
                ),
            ]


def _nearest_directory(
    vol: LocalVolume | RemoteVolume,
    ctx: TroubleshootContext,
) -> str:
    nearest = ctx.facts.nearest_directories.get(vol.slug)
    return (
        nearest.path
        if nearest is not None
        else str(PurePosixPath(_image_path(vol)).parent)
    )


def _where_it_is_missing(
    vol: LocalVolume | RemoteVolume,
    ctx: TroubleshootContext,
) -> Lines:
    """Return which part of the path of the disk image does not exist."""
    image = _image_path(vol)
    folder = str(PurePosixPath(image).parent)
    match ctx.facts.nearest_directories.get(vol.slug):
        case None:
            detail = []
        case nearest if nearest.path == folder:
            detail = [
                format_line(FIX, "The folder around it exists, but it is not there."),
            ]
        case nearest:
            detail = [
                format_line(
                    FIX,
                    *("Nor is there a folder ", folder, ", only ", nearest.path),
                ),
            ]
    return [
        format_line(FIX, f"There is no {_what_holds(vol)} at ", image, "."),
        *detail,
    ]


def _mounted_there(
    vol: LocalVolume | RemoteVolume,
    ctx: TroubleshootContext,
) -> Lines:
    """Return whether a drive is mounted where the disk image should be."""
    nearest = ctx.facts.nearest_directories.get(vol.slug)
    if nearest is None or nearest.mountpoint is None:
        return []
    elif nearest.is_on_system_disk:
        return [
            format_line(
                FIX,
                *("No drive is mounted there: ", nearest.path),
                " is on the system's own disk.",
            ),
        ]
    else:
        return [
            format_line(
                FIX,
                *("A filesystem is mounted at ", nearest.mountpoint),
                f", but the {_what_holds(vol)} is not on it. If that is the drive it"
                " should be on, it was moved, renamed or deleted.",
            ),
        ]


def _mount_holder_fix(
    vol: LocalVolume | RemoteVolume,
    ctx: TroubleshootContext,
) -> Lines:
    volumes = ctx.config.volumes
    known = holders(volumes)[vol.slug]
    possible = possible_holders(volumes)[vol.slug]
    names = " or ".join(f"'{slug}'" for slug in known or possible)
    if known:
        return [
            format_line(FIX, f"It is on volume {names}. Plug in the drive, then:"),
            format_command(
                ctx.invocation.command(
                    "disks",
                    "mount",
                    "-v",
                    vol.slug,
                    "--mount-deps",
                ),
                STEP,
            ),
        ]
    else:
        return [
            format_line(
                FIX,
                "If it is on a removable drive, plug in and mount the drive.",
            ),
            *(
                [
                    format_line(
                        FIX,
                        f"If it is on volume {names}, say so in the config with"
                        " on-volume.",
                    ),
                ]
                if possible
                else []
            ),
        ]


def _image_unreadable_fix(
    vol: LocalVolume | RemoteVolume,
    ctx: TroubleshootContext,
) -> Lines:
    image = _image_path(vol)
    what = "an encrypted folder" if folder_of(vol) is not None else "a disk image"
    return [
        format_line(
            FIX,
            f"Cannot tell whether there is {what} at ",
            image,
            ": a directory on its path is not searchable by the user nbkp runs as."
            " Find it with:",
        ),
        volume_command(["ls", "-ld", str(PurePosixPath(image).parent)], vol, ctx),
        format_line(
            FIX,
            "Then give that user access to it, or move what it hides to a directory"
            " the user can search.",
        ),
    ]


def _image_path(vol: LocalVolume | RemoteVolume) -> str:
    image = image_location(vol)
    return image.path if image is not None else "<image>"


def _attach_by_hand(
    vol: LocalVolume | RemoteVolume,
    mount: UdisksMountConfig,
    ctx: TroubleshootContext,
) -> Lines:
    """
    Return how to attach the disk image by hand, as nbkp detached it again.

    Empty for a drive.
    """
    if mount.image is None:
        return []
    attach = build_attach_command(mount.image)[:-1]
    return [
        format_line(FIX, "Attach the disk image, unless it still is:"),
        format_command(wrap_cmd(attach, vol, ctx.resolved_endpoints), STEP),
    ]


def _attach_failed_fix(
    vol: LocalVolume | RemoteVolume,
    ctx: TroubleshootContext,
) -> Lines:
    image = (image_of(vol.mount) if vol.mount is not None else None) or "<image>"
    if isinstance(vol.mount, DiskImageMountConfig):
        return [
            format_line(FIX, "macOS failed to attach the disk image."),
            format_line(FIX, "Try attaching it manually to see the error:"),
            format_command(
                shlex.join(["diskutil", "image", "attach", image]),
                STEP,
            ),
        ]
    return [
        format_line(FIX, "udisksctl failed to attach the disk image."),
        format_line(FIX, "The user nbkp runs as there must be able to write to it:"),
        format_command(
            wrap_cmd(["ls", "-l", image], vol, ctx.resolved_endpoints),
            STEP,
        ),
        *(
            _attach_by_hand(vol, vol.mount, ctx)
            if isinstance(vol.mount, UdisksMountConfig)
            else []
        ),
    ]


def _image_mismatch_fix(
    vol: LocalVolume | RemoteVolume,
    ctx: TroubleshootContext,
) -> Lines:
    if not isinstance(vol.mount, UdisksMountConfig) or vol.mount.image is None:
        return [
            format_line(FIX, "Correct the volume's image or its volume-uuid."),
            *_read_uuids_on_macos(vol.mount),
        ]
    device = device_path(vol.mount)
    return [
        format_line(
            FIX,
            "The volume's UUID must be the one of what the image holds, or of what one"
            " of its partitions does. Attach the image, which prints its device, to"
            " read them:",
        ),
        format_command(
            wrap_cmd(
                build_attach_command(vol.mount.image)[:-1],
                vol,
                ctx.resolved_endpoints,
            ),
            STEP,
        ),
        format_command(
            wrap_cmd(
                ["lsblk", "-o", "NAME,FSTYPE,LABEL,UUID,PARTUUID", "/dev/loopN"],
                vol,
                ctx.resolved_endpoints,
            ),
            STEP,
        ),
        format_line(STEP, "Then detach it, with the same device:"),
        format_command(
            wrap_cmd(
                build_detach_command(LoopDevice("/dev/loopN"))[:-1],
                vol,
                ctx.resolved_endpoints,
            ),
            STEP,
        ),
        format_line(
            FIX,
            "If it is, another device has the same UUID, such as a copy of the image."
            " Find it, then detach or unplug it:",
        ),
        format_command(
            wrap_cmd(["ls", "-l", device], vol, ctx.resolved_endpoints),
            STEP,
        ),
        format_command(
            wrap_cmd(["/usr/sbin/losetup", "--list"], vol, ctx.resolved_endpoints),
            STEP,
        ),
    ]


def _read_uuids_on_macos(mount: MountConfig | None) -> Lines:
    """Return how to read the UUIDs of the volumes in a disk image on this Mac."""
    attach = (
        [VERACRYPT, "--text", "--filesystem=none", "--mount", mount.image]
        if isinstance(mount, VeraCryptMountConfig)
        else [
            *("diskutil", "image", "attach", "--noMount"),
            (image_of(mount) if mount is not None else None) or "<image>",
        ]
    )
    detach = (
        [VERACRYPT, "--text", "--dismount", mount.image]
        if isinstance(mount, VeraCryptMountConfig)
        else ["diskutil", "eject", "diskN"]
    )
    return [
        format_line(FIX, "Attach the image, and list what it holds:"),
        format_command(shlex.join(attach), STEP),
        format_command("diskutil list", STEP),
        format_line(STEP, "Read the UUID of a volume, then detach the image:"),
        format_command("diskutil info diskNsM | grep 'Volume UUID'", STEP),
        format_command(shlex.join(detach), STEP),
    ]


def _volume_uuid_missing_fix(vol_status: VolumeStatus) -> Lines:
    return [
        format_line(
            FIX,
            "The disk image holds several volumes. Say which one in the config:",
        ),
        *_mount_key(vol_status, "volume-uuid", "<UUID>"),
        *_read_uuids_on_macos(vol_status.config.mount),
        format_line(
            FIX,
            "To back up the others too, add an nbkp volume for each: same image, its"
            " own volume-uuid.",
        ),
    ]


def _mount_key(vol_status: VolumeStatus, key: str, value: str) -> Lines:
    """Return the part of the config that sets *key* on the volume's mount."""
    return [
        format_line(STEP, "volumes:"),
        format_line(STEP, "  ", vol_status.slug, ":"),
        format_line(STEP, "    mount:"),
        format_line(STEP, "      ", key, ": ", value),
    ]


def _mounted_elsewhere_fix(vol_status: VolumeStatus, ctx: TroubleshootContext) -> Lines:
    vol = vol_status.config
    is_folder = folder_of(vol) is not None
    caps = vol_status.diagnostics.capabilities if vol_status.diagnostics else None
    found = caps.mount.effective_path if caps and caps.mount else None
    return [
        format_line(
            FIX,
            "The volume's path is ",
            vol.path or "<volume-path>",
            *([", but it is mounted at ", found] if found is not None else []),
            ".",
        ),
        format_line(
            FIX,
            "Close it, for nbkp to open it at its path:"
            if is_folder
            else "Remove 'path' from the volume config to use the volume wherever macOS"
            " mounts it. Or unmount it, for nbkp to mount it at its path:",
        ),
        format_command(
            ctx.invocation.command("disks", "umount", "-v", vol_status.slug),
            STEP,
        ),
        *(
            []
            if is_folder
            else [
                format_line(
                    STEP,
                    "In /Volumes, macOS names the directory after the volume, and adds"
                    " a number when another one has that name. Elsewhere, the"
                    " directory must exist.",
                ),
            ]
        ),
    ]


def _fstab_mountpoint_mismatch_fix(
    vol_status: VolumeStatus,
    ctx: TroubleshootContext,
) -> Lines:
    """
    Fix a declared ``path`` that no ``/etc/fstab`` entry maps the device to.

    The volume declares a fixed ``path`` but no ``/etc/fstab`` entry maps the
    device to that path (none at all, or one naming another device), so
    udisks would mount it at its own ``/run/media/<user>/<label>`` location
    instead.  Two remediations: add/fix the fstab entry, or drop ``path``.
    """
    vol = vol_status.config
    host = host_label(vol, ctx.resolved_endpoints)
    path = vol.path or "<volume-path>"
    caps = vol_status.diagnostics.capabilities if vol_status.diagnostics else None
    other_source = caps.mount.fstab_source if caps and caps.mount else None
    return [
        format_line(
            FIX,
            "No /etc/fstab entry maps the device to ",
            path,
            " on ",
            host,
            ".",
        ),
        *(
            [
                format_line(
                    FIX,
                    "The entry for ",
                    path,
                    " mounts ",
                    other_source,
                    ", a different device.",
                ),
            ]
            if other_source is not None
            else []
        ),
        format_line(
            FIX,
            "With a fixed 'path', udisks must mount the device there; without a"
            " matching fstab entry it would mount at /run/media/<user>/<label>.",
        ),
        format_line(FIX, "Option A — add an /etc/fstab entry (no crypttab needed):"),
        *fstab_line(
            vol,
            vol.mount if isinstance(vol.mount, UdisksMountConfig) else None,
            path,
            "<FS>  noauto,nofail,x-udisks-auth  0 0",
            ctx,
        ),
        format_line(
            STEP,
            "Replace <FS> with the volume's filesystem type (e.g. btrfs, ext4);"
            " for btrfs also add user_subvol_rm_allowed to the options.",
        ),
        format_line(
            FIX,
            "Option B — remove 'path' from the volume config to use the mountpoint"
            " udisks discovers (/run/media/<user>/<label>).",
        ),
    ]


def _image_is_attached(vol_status: VolumeStatus) -> bool:
    """Return whether what is still locked is the volume in the disk image."""
    caps = vol_status.diagnostics.capabilities if vol_status.diagnostics else None
    return caps is not None and caps.mount is not None and caps.mount.attached is True


def _passphrase(vol_status: VolumeStatus) -> tuple[str, CredentialId]:
    """Return the config key and the id of the passphrase that is asked for next."""
    match vol_status.config.mount:
        case DiskImageMountConfig(volume_passphrase_id=str() as volume_id) if (
            _image_is_attached(vol_status)
        ):
            return "volume-passphrase-id", volume_id
        case None:
            return "passphrase-id", CredentialId("<passphrase-id>")
        case mount:
            return "passphrase-id", next(
                iter(mount.unlock_passphrase_ids),
                CredentialId("<passphrase-id>"),
            )


def _passphrase_id_missing_fix(
    vol_status: VolumeStatus,
    ctx: TroubleshootContext,
) -> Lines:
    in_image = isinstance(
        vol_status.config.mount,
        DiskImageMountConfig,
    ) and _image_is_attached(vol_status)
    passphrase_id = CredentialId(vol_status.slug)
    return [
        format_line(
            FIX,
            "The volume in the disk image is encrypted itself."
            if in_image
            else "The volume is encrypted.",
            " Name its passphrase in the config:",
        ),
        *_mount_key(
            vol_status,
            "volume-passphrase-id" if in_image else "passphrase-id",
            passphrase_id,
        ),
        *credential_lines((passphrase_id,), ctx),
    ]


def _passphrase_not_available_fix(
    vol_status: VolumeStatus,
    ctx: TroubleshootContext,
) -> Lines:
    _, passphrase_id = _passphrase(vol_status)
    return [
        format_line(
            FIX,
            "The volume is there but its passphrase could not be retrieved.",
        ),
        *credential_lines((passphrase_id,), ctx),
    ]


def _unlock_failed_fix(vol_status: VolumeStatus, ctx: TroubleshootContext) -> Lines:
    vol = vol_status.config
    key, passphrase_id = _passphrase(vol_status)
    return [
        format_line(FIX, "The volume could not be unlocked."),
        format_line(
            FIX,
            "Verify the passphrase from your credential provider (",
            key,
            " '",
            passphrase_id,
            "') is correct:",
        ),
        format_command(
            ctx.invocation.command(
                "credentials",
                "keyring-status",
                endpoint_flags=False,
            ),
            STEP,
        ),
        *_unlock_by_hand(vol, vol.mount, ctx),
    ]


def _unlock_by_hand(
    vol: LocalVolume | RemoteVolume,
    mount: MountConfig | None,
    ctx: TroubleshootContext,
) -> Lines:
    """Return how to unlock the volume without nbkp, to see the whole error."""
    by_hand = format_line(FIX, "Try unlocking manually to see the error:")
    match mount:
        case None:
            return []
        case UdisksMountConfig(encryption=VeraCryptEncryptionConfig(pim=pim)):
            return _unlock_veracrypt_by_hand(vol, mount, pim, ctx)
        case UdisksMountConfig():
            device = device_path(mount)
            return [
                *_attach_by_hand(vol, mount, ctx),
                format_line(FIX, "Confirm the device is a LUKS container:"),
                format_command(
                    shlex.join(["sudo", "cryptsetup", "isLuks", device]),
                    STEP,
                ),
                by_hand,
                format_command(
                    shlex.join(["udisksctl", "unlock", "-b", device]),
                    STEP,
                ),
            ]
        case ApfsMountConfig(volume_uuid=uuid):
            return [
                by_hand,
                format_command(
                    shlex.join(["diskutil", "apfs", "unlockVolume", uuid or _NO_UUID]),
                    STEP,
                ),
            ]
        case DiskImageMountConfig(image=image):
            return [
                by_hand,
                format_command(
                    shlex.join(["diskutil", "image", "attach", image]),
                    STEP,
                ),
                *(
                    [
                        format_command(
                            shlex.join(
                                [
                                    *("diskutil", "apfs", "unlockVolume"),
                                    mount.volume_uuid or "diskNsM",
                                ],
                            ),
                            STEP,
                        ),
                    ]
                    if mount.volume_passphrase_id is not None
                    else []
                ),
            ]
        case VeraCryptMountConfig(pim=pim):
            return [
                *_wrong_pim(pim),
                format_line(
                    FIX,
                    "If it took too long, macOS may have asked whether VeraCrypt may"
                    " access network volumes, which FUSE-T needs. Allow it in System"
                    " Settings, Privacy & Security, Files & Folders.",
                ),
                by_hand,
                format_command(shlex.join(_veracrypt_by_hand(mount)), STEP),
            ]
        case GocryptfsMountConfig():
            return [by_hand, _gocryptfs_by_hand(vol, mount, ctx)]
        case FscryptMountConfig():
            return [by_hand, _fscrypt_by_hand(vol, ctx)]
        case _:
            assert_never(mount)


def _logical_volume_not_found_fix(
    vol: LocalVolume | RemoteVolume,
    ctx: TroubleshootContext,
) -> Lines:
    if not isinstance(vol.mount, UdisksMountConfig):
        return [format_line(FIX, "Correct the volume's logical-volume.")]
    device = device_path(vol.mount)
    unlock, lock = _open_and_close(vol.mount, device)
    return [
        format_line(
            FIX,
            "There is no logical volume ",
            vol.mount.logical_volume or "<volume group>/<logical volume>",
            " in it. Open it by hand, and list what it holds:",
        ),
        *_attach_by_hand(vol, vol.mount, ctx),
        *(
            format_command(wrap_cmd(command, vol, ctx.resolved_endpoints), STEP)
            for command in (
                *unlock,
                ["sudo", "lvs", "-o", "vg_name,lv_name,lv_active,devices"],
            )
        ),
        format_line(
            FIX,
            "Then correct the volume's logical-volume, and close it with:",
        ),
        *(
            format_command(wrap_cmd(command, vol, ctx.resolved_endpoints), STEP)
            for command in (
                ["sudo", "vgchange", "-an", "<volume group>"],
                *lock,
            )
        ),
    ]


def _partition_not_found_fix(
    vol: LocalVolume | RemoteVolume,
    ctx: TroubleshootContext,
) -> Lines:
    if not isinstance(vol.mount, UdisksMountConfig):
        return [format_line(FIX, "Correct the volume's volume-uuid.")]
    unlock, lock = _open_and_close(vol.mount, device_path(vol.mount))
    loop = "/dev/loopN"

    def commands(*lines: list[str]) -> Lines:
        return [
            format_command(wrap_cmd(line, vol, ctx.resolved_endpoints), STEP)
            for line in lines
        ]

    return [
        format_line(
            FIX,
            "No partition in it has a filesystem with the UUID ",
            vol.mount.volume_uuid or "<volume-uuid>",
            ". Unlock it by hand, and list the partitions of the device it gives:",
        ),
        *_attach_by_hand(vol, vol.mount, ctx),
        *commands(
            *unlock,
            ["sudo", "losetup", "--find", "--show", "--partscan", "/dev/dm-N"],
            ["lsblk", "-o", "NAME,FSTYPE,LABEL,UUID", loop],
        ),
        format_line(FIX, "Then correct the volume's volume-uuid, and close it with:"),
        *commands(["sudo", "losetup", "--detach", loop], *lock),
        format_line(
            FIX,
            "When the UUID is right and lsblk -o NAME,LOG-SEC shows sectors of 4096"
            " bytes, udisks is too old to open these partitions: nbkp needs 2.11.",
        ),
    ]


def _open_and_close(
    mount: UdisksMountConfig,
    device: str,
) -> tuple[list[list[str]], list[list[str]]]:
    """Return the commands that unlock and lock *device*, none without encryption."""
    match mount.encryption:
        case None:
            return [], []
        case VeraCryptEncryptionConfig(pim=pim):
            # udisksctl has no option for a PIM.
            options = [f"--veracrypt-pim={pim}"] if pim is not None else []
            opened = ["cryptsetup", "open", "--type=tcrypt", "--veracrypt", *options]
            return (
                [["sudo", *opened, device, "nbkp-check"]],
                [["sudo", "cryptsetup", "close", "nbkp-check"]],
            )
        case _:
            return (
                [["udisksctl", "unlock", "-b", device]],
                [["udisksctl", "lock", "-b", device]],
            )


def _wrong_pim(pim: int | None) -> Lines:
    return [
        format_line(
            FIX,
            "The error is the same when the PIM is wrong. The config ",
            f"has pim: {pim}" if pim is not None else "has none",
            ", and must have the one the volume was created with, if any.",
        ),
    ]


def _veracrypt_by_hand(mount: VeraCryptMountConfig) -> list[str]:
    """Return the command that opens and mounts it, asking for the password."""
    options = build_open_options(mount.pim)
    return [VERACRYPT, "--text", *options, "--mount", mount.image]


def _unlock_veracrypt_by_hand(
    vol: LocalVolume | RemoteVolume,
    mount: UdisksMountConfig,
    pim: int | None,
    ctx: TroubleshootContext,
) -> Lines:
    """
    Return what else can be wrong, and how to unlock the volume without nbkp.

    With cryptsetup, which udisks itself uses: udisksctl cannot unlock one.
    """
    pim_option = ["--veracrypt-pim", str(pim)] if pim is not None else []
    return [
        *_wrong_pim(pim),
        format_line(
            FIX,
            "It is also the same for a volume whose key derivation is Argon2id, which"
            " udisks does not support: change it to SHA-512 in VeraCrypt.",
        ),
        *_attach_by_hand(vol, mount, ctx),
        format_line(FIX, "Try unlocking manually, then lock it again:"),
        *(
            format_command(wrap_cmd(command, vol, ctx.resolved_endpoints), STEP)
            for command in (
                [
                    *("sudo", "cryptsetup", "open", "--type", "tcrypt", *pim_option),
                    *(device_path(mount), "nbkp-try"),
                ],
                ["sudo", "cryptsetup", "close", "nbkp-try"],
            )
        ),
        format_line(
            FIX,
            "If that works, restart udisks2: it only unlocks VeraCrypt volumes when"
            f" {TCRYPT_CONF} existed as it started.",
        ),
        format_command(
            wrap_cmd(
                ["sudo", "systemctl", "restart", "udisks2"],
                vol,
                ctx.resolved_endpoints,
            ),
            STEP,
        ),
    ]


def _mount_failed_fix(
    vol: LocalVolume | RemoteVolume,
    mount: MountConfig | None,
    ctx: TroubleshootContext,
) -> Lines:
    match mount:
        case UdisksMountConfig():
            return _udisks_mount_failed_fix(vol, mount, ctx)
        case ApfsMountConfig(volume_uuid=uuid):
            return _macos_mount_failed_fix(vol, ["diskutil", "mount", uuid or _NO_UUID])
        case DiskImageMountConfig(image=image):
            return _macos_mount_failed_fix(vol, ["diskutil", "image", "attach", image])
        case VeraCryptMountConfig():
            return _macos_mount_failed_fix(vol, _veracrypt_by_hand(mount))
        case GocryptfsMountConfig():
            return _gocryptfs_mount_failed_fix(vol, mount, ctx)
        case FscryptMountConfig():
            return [
                format_line(
                    FIX,
                    "fscrypt failed to unlock the folder. Try it manually to see the"
                    " error:",
                ),
                _fscrypt_by_hand(vol, ctx),
            ]
        case None:
            return [format_line(FIX, "The volume could not be mounted.")]
        case _:
            assert_never(mount)


def _fscrypt_by_hand(
    vol: LocalVolume | RemoteVolume,
    ctx: TroubleshootContext,
) -> RenderableType:
    return volume_command(["fscrypt", "unlock", vol.path or "<volume-path>"], vol, ctx)


def _gocryptfs_by_hand(
    vol: LocalVolume | RemoteVolume,
    mount: GocryptfsMountConfig,
    ctx: TroubleshootContext,
) -> RenderableType:
    return volume_command(
        ["gocryptfs", "--", mount.encrypted_dir, vol.path or "<volume-path>"],
        vol,
        ctx,
    )


def _gocryptfs_mount_failed_fix(
    vol: LocalVolume | RemoteVolume,
    mount: GocryptfsMountConfig,
    ctx: TroubleshootContext,
) -> Lines:
    return [
        format_line(
            FIX,
            "gocryptfs failed to open the folder. The volume's path must be an empty"
            " directory that belongs to the user nbkp runs as:",
        ),
        volume_command(["ls", "-la", vol.path or "<volume-path>"], vol, ctx),
        format_line(FIX, "Try opening it manually to see the error:"),
        _gocryptfs_by_hand(vol, mount, ctx),
        format_line(
            FIX,
            "If it says 'Permission denied', move the volume's path: Ubuntu only lets"
            " gocryptfs show files in /mnt, /media and home folders.",
        ),
    ]


def _macos_mount_failed_fix(
    vol: LocalVolume | RemoteVolume,
    by_hand: list[str],
) -> Lines:
    return [
        format_line(FIX, "macOS failed to mount the volume."),
        *(
            [
                format_line(
                    FIX,
                    "Unless it is in /Volumes, the volume's path must be a directory"
                    " that exists:",
                ),
                format_command(shlex.join(["ls", "-ld", vol.path]), STEP),
            ]
            if vol.path is not None
            else []
        ),
        format_line(FIX, "Try mounting manually to see the error:"),
        format_command(shlex.join(by_hand), STEP),
        format_line(FIX, "Disk Utility's First Aid repairs a damaged filesystem."),
    ]


def _udisks_mount_failed_fix(
    vol: LocalVolume | RemoteVolume,
    mount: UdisksMountConfig,
    ctx: TroubleshootContext,
) -> Lines:
    device = (
        device_path(mount)
        if mount.encryption is None and mount.logical_volume is None
        else cleartext_device(vol, mount, ctx.facts)[0]
    )
    return [
        format_line(FIX, "udisksctl failed to mount the volume."),
        format_line(
            FIX,
            "Check the filesystem and, for a fixed 'path', that an /etc/fstab entry"
            " maps the device there (otherwise udisks mounts at"
            " /run/media/<user>/<label>).",
        ),
        format_line(
            FIX,
            "Ensure the polkit rule is installed (see polkit rules not configured);"
            " without it udisks denies the mount over SSH.",
        ),
        *_attach_by_hand(vol, mount, ctx),
        format_line(FIX, "Try mounting manually to see the error:"),
        format_command(
            wrap_cmd(["udisksctl", "mount", "-b", device], vol, ctx.resolved_endpoints),
            STEP,
        ),
    ]


def _polkit_rules_missing_fix(
    vol: LocalVolume | RemoteVolume,
    ctx: TroubleshootContext,
) -> Lines:
    host = vol.ssh_endpoint if isinstance(vol, RemoteVolume) else LOCAL_HOST_SLUG
    return [
        format_line(
            FIX,
            "polkit rules not configured on ",
            host_label(vol, ctx.resolved_endpoints),
            ".",
        ),
        format_line(
            FIX,
            "Required so udisks authorizes unlock/mount/unmount/lock without an"
            " interactive prompt (nbkp runs over SSH / in inactive sessions).",
        ),
        format_line(
            FIX,
            "polkit itself must be installed, or udisks refuses every action:",
        ),
        format_command("sudo apt install polkitd", STEP),
        format_line(FIX, "See how to set up that host:"),
        format_command(
            ctx.invocation.command(
                "hosts",
                "setup",
                "--host",
                host,
                endpoint_flags=False,
            ),
            STEP,
        ),
        format_line(FIX, f"The rule it shows goes to {POLKIT_RULES_PATH}"),
    ]
