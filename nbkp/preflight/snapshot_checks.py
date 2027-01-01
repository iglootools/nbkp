"""Probes of the filesystem features snapshots rely on."""

import re

from nbkp.config import (
    InPlaceSnapshotsEndpoint,
    LocalVolume,
    Volume,
    resolve_endpoint_path,
)
from nbkp.fsprotocol import (
    COLON_REFUSING_FILESYSTEMS,
    NO_HARDLINK_FILESYSTEMS,
    REFLINK_FILESYSTEMS,
    SNAPSHOT_NAMES_REFUSED_EXIT,
    SNAPSHOT_NAMES_REFUSED_SCRIPT,
    XFS_REFLINK_DISABLED_SCRIPT,
    ZFS_PERMISSIONS_MISSING_SCRIPT,
)
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.snapshotengine.common import build_other_filesystems_args, is_macos_local


def probe_filesystem_type(
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    *,
    platform: str,
    run: VolumeCommandRunner = run_on_volume,
) -> str | None:
    """
    Return the type of the filesystem holding the volume root, ``None`` when unknown.

    GNU ``stat -f``'s ``%T`` names it, but BSD ``stat`` has no such format: on a local
    volume under macOS (*platform* is ``sys.platform``), the type is read from the
    ``mount`` line of the mount point ``df`` reports instead (``apfs``, ``msdos``,
    ``exfat``). A remote host is taken to run GNU ``stat``, as it is for snapshot
    names; when it does not, the type is unknown and reported as such.

    Probed once per volume: the btrfs, hard-link and reflink checks all
    derive from it, and on a remote volume each probe is an SSH round-trip.
    """
    path = resolve_endpoint_path(volume, None)
    if isinstance(volume, LocalVolume) and platform == "darwin":
        return _probe_macos_filesystem_type(volume, path, resolved_endpoints, run=run)
    result = run(
        ["stat", "-f", "-c", "%T", path],
        volume,
        resolved_endpoints,
        idempotent=True,
    )
    return (result.stdout.strip() or None) if result.returncode == 0 else None


def _probe_macos_filesystem_type(
    volume: Volume,
    path: str,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> str | None:
    df = run(["df", "-P", path], volume, resolved_endpoints, idempotent=True)
    mount_point = parse_df_mount_point(df.stdout) if df.returncode == 0 else None
    if mount_point is None:
        return None
    mounts = run(["mount"], volume, resolved_endpoints, idempotent=True)
    return (
        parse_mount_filesystem_type(mounts.stdout, mount_point)
        if mounts.returncode == 0
        else None
    )


_DF_ROW = re.compile(r"^\S+\s+\d+\s+\d+\s+\d+\s+\d+%\s+(?P<mount_point>.+)$")


def parse_df_mount_point(output: str) -> str | None:
    """
    Return the mount point in ``df -P``'s output for a single path.

    The last column of the second line; it may hold spaces (``/Volumes/My Drive``).
    ``None`` when the output does not have that shape.
    """
    rows = output.splitlines()[1:2]
    match = _DF_ROW.match(rows[0]) if rows else None
    return str(match.group("mount_point")) if match else None


def parse_mount_filesystem_type(output: str, mount_point: str) -> str | None:
    """
    Return the filesystem type of *mount_point* in macOS ``mount``'s output.

    Each line reads ``<device> on <mount point> (<type>, <option>, ...)``.
    """
    marker = f" on {mount_point} ("
    return next(
        (
            str(re.split(r"[,)]", line.split(marker, 1)[1], maxsplit=1)[0]).strip()
            or None
            for line in output.splitlines()
            if marker in line
        ),
        None,
    )


def is_btrfs_filesystem(fs_type: str | None) -> bool | None:
    """
    Return whether *fs_type* is btrfs, ``None`` when it is unknown.

    Unknown is not the same as "not btrfs" (that would send the operator off to reformat
    a volume that may be fine).
    """
    return fs_type == "btrfs" if fs_type is not None else None


def supports_hard_links(fs_type: str | None) -> bool | None:
    """
    Return whether *fs_type* supports hard links, ``None`` when it is unknown.

    Unknown is not assumed fine: a hard-link sync onto FAT/exFAT would fail.
    """
    return fs_type not in NO_HARDLINK_FILESYSTEMS if fs_type is not None else None


def may_refuse_colons(volume: Volume, fs_type: str | None, *, platform: str) -> bool:
    """
    Return whether *fs_type* may refuse the colons in the names of snapshots.

    Never on a local volume under macOS (*platform* is ``sys.platform``), where the
    names have none.
    """
    return fs_type in COLON_REFUSING_FILESYSTEMS and not is_macos_local(
        volume,
        platform,
    )


def probe_snapshot_names_refused(
    volume: Volume,
    path: str,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> bool:
    """
    Return whether the directory at *path* refuses the names of snapshots.

    Creates an empty directory there and removes it: no driver of NTFS refuses to look
    such a name up, and not all show the mount option that forbids it.
    """
    result = run(
        ["sh", "-c", SNAPSHOT_NAMES_REFUSED_SCRIPT, "sh", path],
        volume,
        resolved_endpoints,
        idempotent=True,
    )
    return result.returncode == SNAPSHOT_NAMES_REFUSED_EXIT


def probe_reflink_support(
    volume: Volume,
    fs_type: str | None,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> bool | None:
    """
    Return whether files of *volume* can be cloned, ``None`` when that is unknown.

    *fs_type* tells, except on XFS, which can be formatted without reflinks. When
    ``xfs_info`` is not there to say so, it is taken to have them, as it does by default
    since 2019: were that wrong, the snapshot would fail, and no data would be lost.
    """
    match fs_type:
        case None:
            return None
        case "xfs":
            path = resolve_endpoint_path(volume, None)
            disabled = run(
                ["sh", "-c", XFS_REFLINK_DISABLED_SCRIPT, "sh", path],
                volume,
                resolved_endpoints,
                idempotent=True,
            )
            return disabled.returncode != 0
        case _:
            return fs_type in REFLINK_FILESYSTEMS


def probe_zfs_dataset(
    volume: Volume,
    path: str,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> tuple[str, str] | None:
    """
    Return the dataset that holds *path* and its ``snapdir``, ``None`` off ZFS.

    The dataset may be mounted above *path*: ``zfs list`` does not say.
    """
    result = run(
        ["zfs", "list", "-H", "-o", "name,snapdir", path],
        volume,
        resolved_endpoints,
        idempotent=True,
    )
    name, _, snapdir = result.stdout.strip().partition("\t")
    return (name, snapdir) if result.returncode == 0 and name else None


def probe_zfs_permissions_missing(
    volume: Volume,
    path: str,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> bool:
    """
    Return whether the user is known to lack a permission on the dataset at *path*.

    ``False`` when that cannot be told: the snapshot then fails with ZFS's own message.
    """
    result = run(
        ["sh", "-c", ZFS_PERMISSIONS_MISSING_SCRIPT, "sh", path],
        volume,
        resolved_endpoints,
        idempotent=True,
    )
    return result.returncode == 0


def check_owned_by_user(
    volume: Volume,
    path: str,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> bool:
    """Return whether the user nbkp runs as owns the directory at *path*."""
    result = run(["test", "-O", path], volume, resolved_endpoints, idempotent=True)
    return result.returncode == 0


def probe_other_filesystems(
    endpoint: InPlaceSnapshotsEndpoint,
    volume: Volume,
    path: str,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> tuple[str, ...]:
    """
    Return where other filesystems are in *path*, which *endpoint* takes snapshots of.

    A snapshot leaves them empty.
    """
    result = run(
        build_other_filesystems_args(endpoint, path),
        volume,
        resolved_endpoints,
        idempotent=True,
    )
    return tuple(result.stdout.splitlines()) if result.returncode == 0 else ()


def check_btrfs_subvolume(
    volume: Volume,
    subdir: str | None,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> bool:
    """On btrfs, subvolumes always have inode number 256."""
    path = resolve_endpoint_path(volume, subdir)
    result = run(
        ["stat", "-c", "%i", path],
        volume,
        resolved_endpoints,
        idempotent=True,
    )
    return result.returncode == 0 and result.stdout.strip() == "256"


def probe_btrfs_readonly(
    volume: Volume,
    path: str,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> bool | None:
    """
    Return whether the subvolume at *path* is read-only.

    ``btrfs property get`` prints ``ro=true`` or ``ro=false``; ``None`` when that cannot
    be told.
    """
    result = run(
        ["btrfs", "property", "get", path, "ro"],
        volume,
        resolved_endpoints,
        idempotent=True,
    )
    match result.stdout.strip() if result.returncode == 0 else None:
        case "ro=true":
            return True
        case "ro=false":
            return False
        case _:
            return None


def check_btrfs_mount_option(
    volume: Volume,
    option: str,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> bool:
    """
    Return whether the volume's filesystem is mounted with the option *option*.

    Reads the live mount options with ``findmnt``; ``False`` when it fails.
    """
    # The live options, which udisks cannot report, so the option is found
    # whether fstab or mount_options.conf supplied it.
    # See "Why findmnt for every mount query, not udisks" in docs/internals.md.
    result = run(
        ["findmnt", "-T", resolve_endpoint_path(volume, None), "-n", "-o", "OPTIONS"],
        volume,
        resolved_endpoints,
        idempotent=True,
    )
    return result.returncode == 0 and option in result.stdout.strip().split(",")
