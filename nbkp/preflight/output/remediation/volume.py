"""
Fixes for volume errors.

Sentinels, devices, fstab, unlocking, mounting and polkit rules.
"""

import shlex
from typing import assert_never

from nbkp.config import (
    ApfsMountConfig,
    DiskImageMountConfig,
    LocalVolume,
    MountConfig,
    RemoteVolume,
    UdisksMountConfig,
    VeraCryptEncryptionConfig,
    VeraCryptMountConfig,
    image_of,
)
from nbkp.config.output import host_label
from nbkp.disks import (
    TCRYPT_CONF,
    VERACRYPT,
    LoopDevice,
    build_attach_command,
    build_detach_command,
    build_open_options,
)
from nbkp.fsprotocol import (
    VOLUME_SENTINEL,
)
from nbkp.preflight.issues import polkit_user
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
    sentinel_fix,
    sentinel_unreadable_fix,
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
            return sentinel_fix(vol, vol.path or "<volume-path>", VOLUME_SENTINEL, ctx)
        case VolumeErrorKind.SENTINEL_UNREADABLE:
            return sentinel_unreadable_fix(
                vol,
                vol.path or "<volume-path>",
                VOLUME_SENTINEL,
                ctx,
            )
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
            return _device_not_present_fix(vol.mount)
        case VolumeErrorKind.IMAGE_NOT_FOUND:
            return _image_not_found_fix(vol.mount)
        case VolumeErrorKind.ATTACH_FAILED:
            return _attach_failed_fix(vol, ctx)
        case VolumeErrorKind.IMAGE_MISMATCH:
            return _image_mismatch_fix(vol, ctx)
        case VolumeErrorKind.FSTAB_MOUNTPOINT_MISMATCH:
            return _fstab_mountpoint_mismatch_fix(vol_status, ctx)
        case VolumeErrorKind.POLKIT_RULES_MISSING:
            return _polkit_rules_missing_fix(vol, ctx)
        case VolumeErrorKind.PASSPHRASE_ID_MISSING:
            return _passphrase_id_missing_fix(vol_status, ctx)
        case VolumeErrorKind.PASSPHRASE_NOT_AVAILABLE:
            return _passphrase_not_available_fix(vol.mount, ctx)
        case VolumeErrorKind.UNLOCK_FAILED:
            return _unlock_failed_fix(vol, vol.mount, ctx)
        case VolumeErrorKind.MOUNT_FAILED:
            return _mount_failed_fix(vol, vol.mount, ctx)
        case VolumeErrorKind.SSH_ENDPOINT_INACTIVE:
            return [format_line(FIX, "Fix the SSH endpoint errors reported above.")]


def _device_not_present_fix(mount: MountConfig | None) -> Lines:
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
                format_command(shlex.join(["diskutil", "info", uuid])),
                format_line(FIX, "List the APFS volumes and their UUIDs with:"),
                format_command("diskutil apfs list"),
            ]
        case DiskImageMountConfig() | VeraCryptMountConfig():
            return _image_not_found_fix(mount)
        case None:
            return [format_line(FIX, "Plug in the drive.")]
        case _:
            assert_never(mount)


def _image_not_found_fix(mount: MountConfig | None) -> Lines:
    image = image_of(mount) if mount is not None else None
    return [
        format_line(FIX, "There is no disk image at ", image or "<image>", "."),
        format_line(FIX, "Correct the volume's image, or restore the file."),
    ]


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
        return [format_line(FIX, "Correct the volume's image or its UUID.")]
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


def _mounted_elsewhere_fix(vol_status: VolumeStatus, ctx: TroubleshootContext) -> Lines:
    vol = vol_status.config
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
            "Remove 'path' from the volume config to use the volume wherever macOS"
            " mounts it. Or unmount it, for nbkp to mount it at its path:",
        ),
        format_command(
            ctx.invocation.command("disks", "umount", "-v", vol_status.slug),
            STEP,
        ),
        format_line(
            STEP,
            "In /Volumes, macOS names the directory after the volume, and adds a number"
            " when another one has that name. Elsewhere, the directory must exist.",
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


def _passphrase_id(mount: MountConfig | None) -> str:
    passphrase_id = mount.unlock_passphrase_id if mount is not None else None
    return passphrase_id if passphrase_id is not None else "<passphrase-id>"


def _passphrase_id_missing_fix(
    vol_status: VolumeStatus,
    ctx: TroubleshootContext,
) -> Lines:
    return [
        format_line(FIX, "The volume is encrypted. Name its passphrase in the config:"),
        format_line(STEP, "volumes:"),
        format_line(STEP, "  ", vol_status.slug, ":"),
        format_line(STEP, "    mount:"),
        format_line(STEP, "      passphrase-id: ", vol_status.slug),
        *credential_lines((vol_status.slug,), ctx),
    ]


def _passphrase_not_available_fix(
    mount: MountConfig | None,
    ctx: TroubleshootContext,
) -> Lines:
    return [
        format_line(
            FIX,
            "The volume is there but its passphrase could not be retrieved.",
        ),
        *credential_lines((_passphrase_id(mount),), ctx),
    ]


def _unlock_failed_fix(
    vol: LocalVolume | RemoteVolume,
    mount: MountConfig | None,
    ctx: TroubleshootContext,
) -> Lines:
    return [
        format_line(FIX, "The volume could not be unlocked."),
        format_line(
            FIX,
            "Verify the passphrase from your credential provider (passphrase-id '",
            _passphrase_id(mount),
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
        *_unlock_by_hand(vol, mount, ctx),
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
                    shlex.join(["diskutil", "apfs", "unlockVolume", uuid]),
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
        case _:
            assert_never(mount)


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
            return _macos_mount_failed_fix(vol, ["diskutil", "mount", uuid])
        case DiskImageMountConfig(image=image):
            return _macos_mount_failed_fix(vol, ["diskutil", "image", "attach", image])
        case VeraCryptMountConfig():
            return _macos_mount_failed_fix(vol, _veracrypt_by_hand(mount))
        case None:
            return [format_line(FIX, "The volume could not be mounted.")]
        case _:
            assert_never(mount)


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
        if mount.encryption is None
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
    user = polkit_user(vol, ctx.resolved_endpoints, ctx.local_user)
    block = ctx.facts.polkit_rules.get(user)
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
        *(
            [
                format_line(FIX, block.install_hint),
                format_command(block.content.rstrip(), STEP),
            ]
            if block is not None
            else []
        ),
        format_line(FIX, "Or generate it with:"),
        format_command(
            ctx.invocation.command(
                "disks",
                "setup-auth",
                "-u",
                user,
                endpoint_flags=False,
            ),
            STEP,
        ),
    ]
