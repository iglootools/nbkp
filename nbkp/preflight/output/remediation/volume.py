"""
Fixes for volume errors.

Sentinels, devices, fstab, LUKS unlock, udisks mounts and polkit rules.
"""

import shlex

from nbkp.config import (
    LocalVolume,
    MountConfig,
    RemoteVolume,
    passphrase_env_var,
)
from nbkp.config.output import host_label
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
        case VolumeErrorKind.DEVICE_NOT_PRESENT:
            return _device_not_present_fix(vol.mount)
        case VolumeErrorKind.FSTAB_MOUNTPOINT_MISMATCH:
            return _fstab_mountpoint_mismatch_fix(vol_status, ctx)
        case VolumeErrorKind.POLKIT_RULES_MISSING:
            return _polkit_rules_missing_fix(vol, ctx)
        case VolumeErrorKind.PASSPHRASE_NOT_AVAILABLE:
            return _passphrase_not_available_fix(vol.mount, ctx)
        case VolumeErrorKind.UNLOCK_FAILED:
            return _unlock_failed_fix(vol.mount, ctx)
        case VolumeErrorKind.MOUNT_FAILED:
            return _mount_failed_fix(vol, vol.mount, ctx)
        case VolumeErrorKind.SSH_ENDPOINT_INACTIVE:
            return [format_line(FIX, "Fix the SSH endpoint errors reported above.")]


def _device_not_present_fix(mount: MountConfig | None) -> Lines:
    uuid = mount.device_uuid if mount else "<uuid>"
    return [
        format_line(FIX, "Plug in the drive and verify:"),
        format_command(shlex.join(["ls", "-la", f"/dev/disk/by-uuid/{uuid}"])),
        format_line(FIX, "Or with systemd:"),
        format_command(shlex.join(["udevadm", "info", f"/dev/disk/by-uuid/{uuid}"])),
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
            vol.mount,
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
    return (
        mount.encryption.passphrase_id
        if mount and mount.encryption
        else "<passphrase-id>"
    )


def _passphrase_not_available_fix(
    mount: MountConfig | None,
    ctx: TroubleshootContext,
) -> Lines:
    pid = _passphrase_id(mount)
    return [
        format_line(
            FIX,
            "The drive is plugged in but its passphrase could not be retrieved.",
        ),
        format_line(FIX, "Check credential status:"),
        format_command(
            ctx.invocation.command(
                "credentials",
                "keyring-status",
                endpoint_flags=False,
            ),
            STEP,
        ),
        format_line(
            FIX,
            "Configure it for your credential provider (",
            ctx.config.credential_provider.value,
            "):",
        ),
        format_line(STEP, "keyring: ", shlex.join(["keyring", "set", "nbkp", pid])),
        format_line(STEP, "env: export ", passphrase_env_var(pid), "=..."),
        format_line(
            STEP,
            "command: ensure the credential-command prints it for id ",
            pid,
        ),
    ]


def _unlock_failed_fix(
    mount: MountConfig | None,
    ctx: TroubleshootContext,
) -> Lines:
    uuid = mount.device_uuid if mount else "<uuid>"
    return [
        format_line(FIX, "udisksctl failed to unlock the LUKS container."),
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
        format_line(FIX, "Confirm the device is a LUKS container:"),
        format_command(
            shlex.join(["sudo", "cryptsetup", "isLuks", f"/dev/disk/by-uuid/{uuid}"]),
            STEP,
        ),
        format_line(FIX, "Try unlocking manually to see the error:"),
        format_command(
            shlex.join(["udisksctl", "unlock", "-b", f"/dev/disk/by-uuid/{uuid}"]),
            STEP,
        ),
    ]


def _mount_failed_fix(
    vol: LocalVolume | RemoteVolume,
    mount: MountConfig | None,
    ctx: TroubleshootContext,
) -> Lines:
    match mount:
        case MountConfig(encryption=None):
            device = f"/dev/disk/by-uuid/{mount.device_uuid}"
        case MountConfig():
            device, _ = cleartext_device(vol, mount, ctx.facts)
        case None:
            device = "<device>"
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
