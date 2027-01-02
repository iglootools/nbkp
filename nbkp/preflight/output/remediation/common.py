"""
What every layer's remediation shares.

Nesting levels, line formatting, install recipes, and the fixes more than one
layer gives.

Every line goes through :func:`format_line` (or :func:`format_command` for
shell commands), so indentation and styling stay uniform across the layers.
"""

import shlex
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from textwrap import dedent
from typing import assert_never

from rich.console import RenderableType
from rich.padding import Padding
from rich.syntax import Syntax
from rich.text import Text

from nbkp.config import (
    ApfsMountConfig,
    Config,
    CredentialId,
    DiskImageMountConfig,
    FscryptMountConfig,
    GocryptfsMountConfig,
    LocalVolume,
    RemoteVolume,
    SecretFallback,
    SshEndpoint,
    SyncEndpointSlug,
    UdisksMountConfig,
    VeraCryptEncryptionConfig,
    VeraCryptMountConfig,
    VolumeSlug,
    passphrase_env_var,
)
from nbkp.disks import (
    TCRYPT_CONF,
    InnerPartition,
    LogicalVolumeDevice,
    cleartext_mapper_name,
    container_device,
)
from nbkp.fsprotocol import (
    DEVNULL_TARGET,
    LATEST_LINK,
    SNAPSHOTS_DIR,
)
from nbkp.identity.findings import IdentityFindings
from nbkp.preflight.issues import RemediationFacts
from nbkp.preflight.output.commands import SuggestedCommands
from nbkp.remote.endpoints import ResolvedEndpoint, ResolvedEndpoints
from nbkp.remote.resolution import resolve_proxy_chain
from nbkp.remote.ssh import (
    wrap_cmd,
)

Part = str | tuple[str, str] | Text
"""A line fragment: plain text, ``(text, style)``, or a ``Text``."""

type Lines = list[RenderableType]
"""Remediation lines, each already indented to its nesting level."""

_INDENT_WIDTH = 2

# Nesting levels: the error line sits at ERROR, its fix at FIX, numbered
# sub-steps at STEP and their commands at STEP_CMD.
HEADER, ERROR, FIX, STEP, STEP_CMD = range(5)


@dataclass(frozen=True)
class TroubleshootContext:
    """Everything the fixes need besides the error itself."""

    config: Config
    invocation: SuggestedCommands
    """Config path and endpoint flags, so suggested commands copy-paste."""
    resolved_endpoints: ResolvedEndpoints = field(
        default_factory=dict[VolumeSlug, ResolvedEndpoint],
    )
    volume_paths: Mapping[VolumeSlug, Path] = field(
        default_factory=dict[VolumeSlug, Path],
    )
    """The config file that defines each volume."""
    facts: RemediationFacts = field(default_factory=RemediationFacts)
    """Probed and generated facts, gathered beforehand by
    :func:`nbkp.preflight.troubleshoot.gather_remediation_facts`; a fact
    missing here is rendered as unknown."""
    identity: IdentityFindings | None = None
    """Which places were found, next to those that the lock has."""
    local_is_linux: bool = False
    """Whether nbkp can write a setup script for the machine it runs on."""


def format_line(level: int, *parts: Part) -> Padding:
    """One line at nesting *level*; *parts* are never parsed as markup."""
    return Padding(Text.assemble(*parts), (0, 0, 0, level * _INDENT_WIDTH))


def format_command(cmd: str, level: int = FIX) -> Padding:
    """Return the shell command *cmd*, bash-highlighted, at nesting *level*."""
    # Without word_wrap, rich drops what does not fit in the width of the terminal.
    syntax = Syntax(
        cmd,
        "bash",
        theme="monokai",
        background_color="default",
        word_wrap=True,
    )
    return Padding(syntax, (0, 0, 0, level * _INDENT_WIDTH))


def volume_command(
    args: Sequence[str],
    vol: LocalVolume | RemoteVolume,
    ctx: TroubleshootContext,
    level: int = FIX,
) -> Padding:
    """Return the command *args*, as somebody runs it to reach the host of *vol*."""
    return format_command(wrap_cmd(list(args), vol, ctx.resolved_endpoints), level)


def _format_lines(level: int, block: str) -> Lines:
    return [format_line(level, line) for line in block.splitlines()]


RSYNC_INSTALL = dedent("""\
    Ubuntu/Debian: sudo apt install rsync
    Fedora/RHEL:   sudo dnf install rsync
    macOS:         brew install rsync""")

BTRFS_INSTALL = dedent("""\
    Ubuntu/Debian: sudo apt install btrfs-progs
    Fedora/RHEL:   sudo dnf install btrfs-progs""")

ZFS_INSTALL = dedent("""\
    Ubuntu:        sudo apt install zfsutils-linux
    Debian:        sudo apt install zfsutils-linux (in contrib)
    Others:        https://openzfs.github.io/openzfs-docs/Getting%20Started/""")

COREUTILS_INSTALL = dedent("""\
    Ubuntu/Debian: sudo apt install coreutils
    Fedora/RHEL:   sudo dnf install coreutils""")

UTIL_LINUX_INSTALL = dedent("""\
    Ubuntu/Debian: sudo apt install util-linux
    Fedora/RHEL:   sudo dnf install util-linux""")

UDISKSCTL_DETAILS = dedent("""\
    Mount management uses udisks2 (udisksctl).
    Install: sudo apt install udisks2
    (add udisks2-btrfs for btrfs volumes)
    Check: which udisksctl
    On a Mac, set the volume's engine to apfs, disk-image or veracrypt instead""")

UDISKSD_DETAILS = dedent("""\
    Mount management talks to udisksd over D-Bus.
    Start it: sudo systemctl enable --now udisks2
    On headless hosts ensure dbus and udisksd are up
    Check: systemctl status udisks2""")

VERACRYPT_INSTALL = dedent("""\
    brew install macos-fuse-t/homebrew-cask/fuse-t
    brew install --cask veracrypt-fuse-t""")

LSBLK_DETAILS = dedent("""\
    Needed to discover the unlocked device of encrypted volumes.
    Install: sudo apt install util-linux
    Check: which lsblk""")

UDEVADM_DETAILS = dedent("""\
    Needed to wait for a drive to appear before mounting it.
    Install: sudo apt install udev
    Check: which udevadm""")

STDIO_BRIDGE_DETAILS = dedent("""\
    Needed to unlock VeraCrypt volumes through udisks.
    Install: sudo apt install systemd
    Check: which systemd-stdio-bridge""")

TCRYPT_DETAILS = dedent(f"""\
    udisks only unlocks VeraCrypt volumes when this file exists as it starts.
    Create it: sudo touch {TCRYPT_CONF}
    Then restart udisks2: sudo systemctl restart udisks2""")

PYTHON_DETAILS = dedent("""\
    Needed to open the partitions inside an encrypted volume (volume-uuid).
    Ubuntu/Debian: sudo apt install python3
    Fedora/RHEL:   sudo dnf install python3""")

GOCRYPTFS_DETAILS = dedent("""\
    Needed to open the folders that gocryptfs encrypts.
    Ubuntu/Debian: sudo apt install gocryptfs fuse3
    Fedora/RHEL:   sudo dnf install gocryptfs fuse3
    nbkp opens them on Linux only. On a Mac, gocryptfs needs macFUSE, a kernel
    extension, which nbkp does not use.""")

FSCRYPT_DETAILS = dedent("""\
    Needed to unlock the folders that fscrypt encrypts, on Linux only.
    Ubuntu/Debian: sudo apt install fscrypt
    Fedora/RHEL:   sudo dnf install fscrypt
    Then set it up: sudo fscrypt setup""")

UDISKS_LVM_DETAILS = dedent("""\
    Needed to open and close LVM logical volumes through udisks.
    Ubuntu/Debian: sudo apt install udisks2-lvm2
    Fedora/RHEL:   sudo dnf install udisks2-lvm2""")

UDISKS_BTRFS_DETAILS = dedent("""\
    Recommended to mount btrfs volumes via udisks.
    Install: sudo apt install udisks2-btrfs
    Then restart udisks2: sudo systemctl restart udisks2""")

_UDISKS_MOUNT_OPTIONS = dedent("""\
    [defaults]
    btrfs_allow=user_subvol_rm_allowed
    btrfs_defaults=user_subvol_rm_allowed""")


def titled_lines(title: Part, details: str) -> Lines:
    """Return *title* as a fix line, then *details* as indented steps."""
    return [format_line(FIX, title), *_format_lines(STEP, details)]


def install_lines(what: str, host: str, recipe: str) -> Lines:
    """Return the lines telling to install *what* on *host*, with its *recipe*."""
    return [
        format_line(FIX, f"Install {what} on ", host, ":"),
        format_command(recipe, STEP),
    ]


def sentinel_fix(
    vol: LocalVolume | RemoteVolume,
    path: str,
    ctx: TroubleshootContext,
) -> Lines:
    """Return the command that gives *path*, on *vol*, its sentinel."""
    return [
        format_line(
            FIX,
            "If ",
            path,
            " is the right folder, and on the right drive, have nbkp give it"
            " its id and create what is missing:",
        ),
        format_command(ctx.invocation.command("init", "--volume", vol.slug), STEP),
    ]


def id_conflict_fix(message: str) -> Lines:
    """Return *message*, which says why an id is not as expected, and what follows."""
    return [
        format_line(FIX, f"{message}."),
        format_line(
            FIX,
            "Until then, `nbkp run` skips the syncs that use it, and fails once the"
            " others have run.",
        ),
    ]


def sentinel_unreadable_fix(
    vol: LocalVolume | RemoteVolume,
    path: str,
    sentinel_name: str,
    ctx: TroubleshootContext,
) -> Lines:
    """
    Explain a sentinel hidden behind a directory nbkp cannot search.

    Not a missing sentinel: creating one could shadow a sentinel that is
    already there, so the fix is access, not ``touch``.
    """
    return [
        format_line(
            FIX,
            "Cannot tell whether ",
            f"{path}/{sentinel_name}",
            " exists: a directory on its path is not searchable by the user nbkp"
            " runs as. Find it with:",
        ),
        format_command(wrap_cmd(["ls", "-ld", path], vol, ctx.resolved_endpoints)),
        format_line(FIX, "Then give that user access to it, for instance:"),
        *chown_lines(vol, path, ctx),
    ]


def latest_unreadable_fix(
    vol: LocalVolume | RemoteVolume,
    path: str,
    ctx: TroubleshootContext,
) -> Lines:
    """
    Explain a ``latest`` symlink that is there but could not be read.

    Not a missing one: resetting it blindly could point it away from the
    snapshot it names, so the fix starts by looking at it.
    """
    latest = f"{path}/{LATEST_LINK}"
    return [
        format_line(
            FIX,
            "The ",
            latest,
            " symlink exists but its target could not be read. Inspect it:",
        ),
        format_command(wrap_cmd(["ls", "-l", latest], vol, ctx.resolved_endpoints)),
        format_line(
            FIX,
            "Then make it readable by the user nbkp runs as, or replace it"
            " with a symlink to the newest snapshot.",
        ),
    ]


_NEWEST_SNAPSHOT_PLACEHOLDER = "<newest-snapshot>"


def reset_latest(
    vol: LocalVolume | RemoteVolume,
    path: str,
    endpoint_slug: SyncEndpointSlug,
    ctx: TroubleshootContext,
) -> Lines:
    """
    Point ``latest`` at the newest snapshot, or at ``/dev/null`` when there is none.

    Only when there is none: a hard-link sync deletes every snapshot as a leftover of a
    failed run while ``latest`` points to ``/dev/null``.
    """
    newest_snapshots = ctx.facts.newest_snapshots
    known = endpoint_slug in newest_snapshots
    newest = newest_snapshots.get(endpoint_slug)
    target = (
        DEVNULL_TARGET
        if known and newest is None
        else f"{SNAPSHOTS_DIR}/{newest or _NEWEST_SNAPSHOT_PLACEHOLDER}"
    )
    command = format_command(
        wrap_cmd(
            ["ln", "-sfn", target, f"{path}/{LATEST_LINK}"],
            vol,
            ctx.resolved_endpoints,
        ),
    )
    snapshots = f"{path}/{SNAPSHOTS_DIR}/"
    match (known, newest):
        case (True, None):
            return [
                command,
                format_line(FIX, snapshots, " holds no snapshot yet, hence /dev/null."),
            ]
        case (True, str() as name):
            return [
                command,
                format_line(
                    FIX,
                    name,
                    " is the newest snapshot in ",
                    snapshots,
                    ". If a run was interrupted while writing it, pick the one before.",
                ),
            ]
        case _:
            return [
                command,
                format_line(
                    FIX,
                    f"Replace {_NEWEST_SNAPSHOT_PLACEHOLDER} with the newest"
                    " snapshot in ",
                    snapshots,
                    ". Use /dev/null only if it holds none: while latest points"
                    " to /dev/null, the next hard-link sync deletes every"
                    " snapshot there as a leftover of a failed run.",
                ),
            ]


def chown_lines(
    vol: LocalVolume | RemoteVolume,
    path: str,
    ctx: TroubleshootContext,
) -> Lines:
    """Return the command handing *path* over to the user nbkp runs as."""
    return [
        format_command(
            wrap_cmd(
                ["sudo", "chown", "<user>:<group>", path],
                vol,
                ctx.resolved_endpoints,
            ),
        ),
    ]


def mkdir_lines(
    vol: LocalVolume | RemoteVolume,
    path: str,
    ctx: TroubleshootContext,
) -> Lines:
    """Return the command that creates the directory *path*."""
    return [
        format_command(wrap_cmd(["mkdir", "-p", path], vol, ctx.resolved_endpoints)),
    ]


def endpoint_proxy_chain(
    config: Config,
    server: SshEndpoint,
) -> list[SshEndpoint] | None:
    """Return the proxy hops that reach *server*, or ``None`` for a direct one."""
    return resolve_proxy_chain(config, server) or None


def device_path(mount: UdisksMountConfig) -> str:
    """
    Return the path of the device that holds the volume.

    With a placeholder for the loop device of an image that has no UUID.
    """
    device = container_device(mount)
    return device.path if device is not None else "/dev/loopN"


def cleartext_device(
    vol: LocalVolume | RemoteVolume,
    mount: UdisksMountConfig,
    facts: RemediationFacts,
) -> tuple[str, bool]:
    """
    Cleartext device path to show in a fix, and whether it was discovered.

    ``luks-<uuid>`` is only udisks's default: a LUKS2 header label or an
    ``/etc/crypttab`` entry renames the mapper, so deriving the name from the
    container UUID produces an fstab line that never matches on such a host.
    Prefer the device udisks actually created (gathered into *facts* when the
    container is unlocked); fall back to the derived default otherwise, and
    let the caller say so. What names a logical volume, or a partition inside the
    volume, does not change.
    """
    inner = LogicalVolumeDevice.of(mount) or InnerPartition.of(mount)
    if inner is not None:
        return inner.path, True
    discovered = facts.cleartext_devices.get(vol.slug)
    default = (
        cleartext_mapper_name(mount.device_uuid)
        if mount.device_uuid is not None
        # A VeraCrypt volume, whose name comes from its device's number.
        else "tcrypt-N"
    )
    return (
        (discovered, True)
        if discovered is not None
        else (f"/dev/mapper/{default}", False)
    )


def mapper_name_caveat(level: int) -> Lines:
    """Return the warning that a locked container's device name is a default."""
    return [
        format_line(
            level,
            "The container is locked, so the device above is udisks's default name."
            "  A LUKS2 header label or crypttab entry renames it — unlock the volume"
            " and check `lsblk` before writing it into fstab.",
        ),
    ]


def _filesystem_spec(mount: UdisksMountConfig) -> str:
    """Return how fstab names the filesystem of a volume without encryption."""
    return (
        f"PARTUUID={mount.partition_uuid.lower()}"
        if mount.partition_uuid is not None
        else f"UUID={mount.device_uuid or '<fs-uuid>'}"
    )


def fstab_line(
    vol: LocalVolume | RemoteVolume,
    mount: UdisksMountConfig | None,
    path: str,
    fs_and_options: str,
    ctx: TroubleshootContext,
) -> Lines:
    """Return the fstab line that mounts *vol* at *path*, for its kind of device."""
    match mount:
        case UdisksMountConfig(encryption=None, logical_volume=None):
            return [
                format_command(
                    f"{_filesystem_spec(mount)}  {path}  {fs_and_options}",
                    STEP,
                ),
            ]
        case UdisksMountConfig(encryption=VeraCryptEncryptionConfig()):
            device, _ = cleartext_device(vol, mount, ctx.facts)
            return [
                format_command(f"UUID=<fs-uuid>  {path}  {fs_and_options}", STEP),
                format_line(
                    STEP,
                    "Replace <fs-uuid> with the UUID of the filesystem in the volume,"
                    " which you can read once it is unlocked:",
                ),
                format_command(
                    wrap_cmd(
                        ["lsblk", "-no", "UUID", device],
                        vol,
                        ctx.resolved_endpoints,
                    ),
                    STEP,
                ),
            ]
        case UdisksMountConfig():
            device, discovered = cleartext_device(vol, mount, ctx.facts)
            return [
                format_command(f"{device}  {path}  {fs_and_options}", STEP),
                *([] if discovered else mapper_name_caveat(STEP)),
            ]
        case None:
            return [format_command(f"UUID=<fs-uuid>  {path}  {fs_and_options}", STEP)]


def user_subvol_rm_fix(
    vol: LocalVolume | RemoteVolume,
    ctx: TroubleshootContext,
) -> Lines:
    """
    Fix a mount missing the ``user_subvol_rm_allowed`` option.

    The option is required for snapshot pruning.  nbkp does not pass it to
    udisks at mount time — udisks rejects any non-allowlisted mount option
    (``OptionNotPermitted``), which would fail the mount — so the option must
    come from operator config: ``/etc/fstab`` (udisks honors fstab verbatim) or,
    for the discovered ``/run/media`` model, the udisks mount-options allowlist.
    """
    path = vol.path or "<volume-path>"
    return [
        format_line(
            FIX,
            "The btrfs volume must be mounted with user_subvol_rm_allowed"
            " (needed for snapshot pruning).  Remount now (ephemeral):",
        ),
        format_command(
            wrap_cmd(
                ["sudo", "mount", "-o", "remount,user_subvol_rm_allowed", path],
                vol,
                ctx.resolved_endpoints,
            ),
        ),
        *_user_subvol_rm_persistence(vol, path, ctx),
    ]


def _user_subvol_rm_persistence(
    vol: LocalVolume | RemoteVolume,
    path: str,
    ctx: TroubleshootContext,
) -> Lines:
    match vol.mount:
        case None:
            # Externally-mounted volume: fstab is the only persistence mechanism.
            return [
                format_line(
                    FIX,
                    "To persist, add user_subvol_rm_allowed to the /etc/fstab"
                    " options for ",
                    path,
                    ".",
                ),
            ]
        case UdisksMountConfig() as mount:
            return _udisks_persistence(vol, mount, path, ctx)
        case ApfsMountConfig() | DiskImageMountConfig() | VeraCryptMountConfig():
            # macOS has no btrfs.
            return []
        case GocryptfsMountConfig():
            # Nor does gocryptfs show one, even of a folder on btrfs.
            return []
        case FscryptMountConfig():
            # Nor does btrfs have what fscrypt needs.
            return []
        case _:
            assert_never(vol.mount)


def _udisks_persistence(
    vol: LocalVolume | RemoteVolume,
    mount: UdisksMountConfig,
    path: str,
    ctx: TroubleshootContext,
) -> Lines:
    return [
        format_line(FIX, "To persist (udisks-managed volume), use ONE of:"),
        format_line(FIX, "Option A — /etc/fstab (udisks honors fstab options):"),
        *fstab_line(
            vol,
            mount,
            path,
            "btrfs  noauto,nofail,x-udisks-auth,user_subvol_rm_allowed  0 0",
            ctx,
        ),
        format_line(
            FIX,
            "Option B — /etc/udisks2/mount_options.conf, then restart udisksd"
            " (for the discovered /run/media mountpoint):",
        ),
        format_command(_UDISKS_MOUNT_OPTIONS, STEP),
        format_line(
            STEP,
            "Both keys are required: btrfs_allow permits the option, btrfs_defaults"
            " applies it.  Scope to one device with a [/dev/disk/by-uuid/<uuid>]"
            " section (the unlocked cleartext device for encrypted volumes);"
            " see man udisks2.conf.",
        ),
    ]


def credential_lines(
    credential_ids: Sequence[CredentialId],
    ctx: TroubleshootContext,
) -> Lines:
    """Return how to see which credentials are missing, and to add *credential_ids*."""
    fallbacks = ctx.config.secret_fallbacks()
    return [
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
        *(
            line
            for credential_id in credential_ids
            for line in (
                format_line(
                    STEP,
                    "keyring: ",
                    shlex.join(["keyring", "set", "nbkp", credential_id]),
                ),
                format_line(
                    STEP,
                    "env: export ",
                    passphrase_env_var(credential_id),
                    "=...",
                ),
                format_line(
                    STEP,
                    "command: ensure the credential-command prints it for id ",
                    credential_id,
                ),
                *fallback_lines(fallbacks.get(credential_id)),
            )
        ),
    ]


def fallback_lines(fallback: SecretFallback | None) -> Lines:
    """Return how to give a secret through *fallback*, whatever the provider."""
    return (
        [
            format_line(
                STEP,
                "any provider: when it has none, nbkp reads ",
                " or ".join(fallback.variables),
                " in the environment, or what this signs in to: ",
                shlex.join(fallback.sign_in),
            ),
        ]
        if fallback is not None
        else []
    )
