"""
Fixes for source and destination endpoint errors and warnings.

Sentinels, directories, snapshot layouts and ``latest``.
"""

from nbkp.config import (
    InPlaceSnapshotsEndpoint,
    LocalVolume,
    RemoteVolume,
    SnapshotMode,
    SyncEndpoint,
    SyncEndpointSlug,
)
from nbkp.config.output import endpoint_path
from nbkp.fsprotocol import (
    DESTINATION_SENTINEL,
    LATEST_LINK,
    SNAPSHOTS_DIR,
    SOURCE_SENTINEL,
    STAGING_DIR,
)
from nbkp.preflight.output.identity import (
    endpoint_conflict_message,
    source_conflict_message,
)
from nbkp.preflight.output.remediation.common import (
    FIX,
    STEP,
    Lines,
    TroubleshootContext,
    chown_lines,
    format_command,
    format_line,
    id_conflict_fix,
    latest_unreadable_fix,
    mkdir_lines,
    reset_latest,
    sentinel_fix,
    sentinel_unreadable_fix,
    user_subvol_rm_fix,
    volume_command,
)
from nbkp.preflight.output.remediation.in_place_snapshots import (
    format_in_place_snapshots_fix,
    not_set_up_fix,
)
from nbkp.preflight.output.remediation.zfs import (
    zfs_allow_lines,
    zfs_create_lines,
    zfs_hide_lines,
)
from nbkp.preflight.status.endpoint import (
    DestinationEndpointErrorKind,
    DestinationEndpointStatus,
    DestinationEndpointWarningKind,
    SourceEndpointErrorKind,
)
from nbkp.remote.ssh import (
    wrap_cmd,
)
from nbkp.snapshotengine.common import zfs_snapshots_target


def format_source_endpoint_error_fix(
    error: SourceEndpointErrorKind,
    endpoint: SyncEndpoint,
    ctx: TroubleshootContext,
) -> Lines:
    """Return the fix for the error *error* on the source *endpoint*."""
    src_vol = ctx.config.volumes[endpoint.volume]
    path = endpoint_path(src_vol, endpoint.subdir)
    match error:
        case SourceEndpointErrorKind.SENTINEL_NOT_FOUND:
            return sentinel_fix(src_vol, path, ctx)
        case SourceEndpointErrorKind.SENTINEL_UNREADABLE:
            return sentinel_unreadable_fix(src_vol, path, SOURCE_SENTINEL, ctx)
        case SourceEndpointErrorKind.ID_CONFLICT:
            message = endpoint_conflict_message(ctx.identity, endpoint.slug)
            return id_conflict_fix(message)
        case SourceEndpointErrorKind.LATEST_SYMLINK_UNREADABLE:
            return latest_unreadable_fix(src_vol, path, ctx)
        case SourceEndpointErrorKind.LATEST_SYMLINK_NOT_FOUND:
            return [
                format_line(
                    FIX,
                    "Source has snapshots enabled but ",
                    f"{path}/{LATEST_LINK}",
                    " symlink does not exist. Create it:",
                ),
                *reset_latest(src_vol, path, endpoint.slug, ctx),
            ]
        case SourceEndpointErrorKind.LATEST_SYMLINK_INVALID:
            return [
                format_line(
                    FIX,
                    "Source ",
                    f"{path}/{LATEST_LINK}",
                    " symlink points to an invalid target. Ensure the upstream sync"
                    " has run at least once, or reset it:",
                ),
                *reset_latest(src_vol, path, endpoint.slug, ctx),
            ]
        case SourceEndpointErrorKind.SNAPSHOTS_DIR_NOT_FOUND:
            # Endpoint dir is expected to be user-writable by this point
            # (fixed via NOT_WRITABLE if needed), so a plain mkdir suffices
            # regardless of snapshot backend, except ZFS's, which is a link.
            match endpoint.snapshot_mode:
                case "zfs":
                    return _zfs_link_lines(endpoint, src_vol, path, ctx)
                case "btrfs" | "hard-link" | "reflink" | "none":
                    return mkdir_lines(src_vol, f"{path}/{SNAPSHOTS_DIR}", ctx)
        case SourceEndpointErrorKind.IN_PLACE_SNAPSHOTS_NOT_SET_UP:
            return not_set_up_fix(endpoint, ctx)
        case SourceEndpointErrorKind.VOLUME_INACTIVE:
            return [format_line(FIX, "Fix the volume errors reported above.")]


def format_destination_endpoint_error_fix(
    error: DestinationEndpointErrorKind,
    endpoint: SyncEndpoint,
    ctx: TroubleshootContext,
    *,
    status: DestinationEndpointStatus | None = None,
) -> Lines:
    """
    Return the fix for the error *error* on the destination *endpoint*.

    *status* is that endpoint's status, whose diagnostics say what a fix can suggest.
    """
    dst_vol = ctx.config.volumes[endpoint.volume]
    path = endpoint_path(dst_vol, endpoint.subdir)
    if isinstance(endpoint, InPlaceSnapshotsEndpoint):
        fix = format_in_place_snapshots_fix(error, endpoint, status, ctx)
        if fix is not None:
            return fix
    match error:
        case DestinationEndpointErrorKind.ID_CONFLICT:
            message = endpoint_conflict_message(ctx.identity, endpoint.slug)
            return id_conflict_fix(message)
        case DestinationEndpointErrorKind.SOURCE_CONFLICT:
            message = source_conflict_message(ctx.identity, endpoint.slug)
            return id_conflict_fix(message)
        case (
            DestinationEndpointErrorKind.SENTINEL_NOT_FOUND
            | DestinationEndpointErrorKind.SENTINEL_UNREADABLE
            | DestinationEndpointErrorKind.NOT_WRITABLE
            | DestinationEndpointErrorKind.SNAPSHOTS_DIR_NOT_FOUND
            | DestinationEndpointErrorKind.SNAPSHOTS_DIR_NOT_WRITABLE
            | DestinationEndpointErrorKind.LATEST_SYMLINK_NOT_FOUND
            | DestinationEndpointErrorKind.LATEST_SYMLINK_INVALID
            | DestinationEndpointErrorKind.LATEST_SYMLINK_UNREADABLE
            | DestinationEndpointErrorKind.VOLUME_INACTIVE
        ):
            return _destination_layout_fix(error, dst_vol, path, endpoint.slug, ctx)
        case (
            DestinationEndpointErrorKind.STAGING_NOT_ZFS_DATASET
            | DestinationEndpointErrorKind.ZFS_SNAPDIR_NOT_HIDDEN
            | DestinationEndpointErrorKind.ZFS_PERMISSIONS_MISSING
            | DestinationEndpointErrorKind.SNAPSHOTS_NOT_ZFS_LINK
        ):
            return _zfs_fix(error, endpoint, dst_vol, path, ctx)
        case DestinationEndpointErrorKind.STAGING_NOT_FOUND:
            return _staging_create_lines(dst_vol, path, endpoint.snapshot_mode, ctx)
        case _:
            return _destination_snapshot_backend_fix(
                error,
                dst_vol,
                path,
                ctx,
            )


def format_destination_endpoint_warning_fix(
    warning: DestinationEndpointWarningKind,
    endpoint: SyncEndpoint,
    status: DestinationEndpointStatus,
    ctx: TroubleshootContext,
) -> Lines:
    """
    Return the fix for the warning *warning* on the destination *endpoint*.

    *status* is that endpoint's status, whose diagnostics name the snapshot concerned.
    """
    dst_vol = ctx.config.volumes[endpoint.volume]
    match warning:
        case DestinationEndpointWarningKind.LATEST_SNAPSHOT_WRITABLE:
            latest = status.diagnostics.latest if status.diagnostics else None
            target = (
                latest.raw_target
                if latest is not None and latest.raw_target is not None
                else f"{SNAPSHOTS_DIR}/<snapshot>"
            )
            snapshot = f"{endpoint_path(dst_vol, endpoint.subdir)}/{target}"
            return [
                format_line(
                    FIX,
                    "The snapshot ",
                    snapshot,
                    " can be modified: a delete that failed after clearing its"
                    " read-only flag, or a manual change, left it writable."
                    " Make it read-only again:",
                ),
                format_command(
                    wrap_cmd(
                        ["btrfs", "property", "set", snapshot, "ro", "true"],
                        dst_vol,
                        ctx.resolved_endpoints,
                    ),
                ),
            ]
        case DestinationEndpointWarningKind.PERMISSIONS_NOT_KEPT:
            path = endpoint_path(dst_vol, endpoint.subdir)
            return _permissions_fix(dst_vol, path, ctx)
        case DestinationEndpointWarningKind.PERMISSIONS_IGNORED:
            path = endpoint_path(dst_vol, endpoint.subdir)
            return _ignored_permissions_fix(dst_vol, path, ctx)


_WSL_METADATA = (
    'Windows drive in WSL2: set options = "metadata" under [automount]'
    " in /etc/wsl.conf, then run wsl --shutdown in PowerShell"
)


def _clear_executable(
    dst_vol: LocalVolume | RemoteVolume,
    sentinel_path: str,
    ctx: TroubleshootContext,
) -> Lines:
    return [
        format_line(FIX, "Then clear the flag, which existing files may keep:"),
        format_command(
            wrap_cmd(["chmod", "a-x", sentinel_path], dst_vol, ctx.resolved_endpoints),
        ),
    ]


def _ignored_permissions_fix(
    dst_vol: LocalVolume | RemoteVolume,
    path: str,
    ctx: TroubleshootContext,
) -> Lines:
    return [
        format_line(
            FIX,
            "Snapshots share their unchanged files, but restored files will not have"
            " their permissions. To keep them, mount the drive with permissions:",
        ),
        format_line(STEP, _WSL_METADATA),
        *_clear_executable(dst_vol, f"{path}/{DESTINATION_SENTINEL}", ctx),
        format_line(
            FIX,
            "To do without them and stop this warning, add --no-perms to the"
            " extra-options of the sync's rsync-options. --perms there makes nbkp"
            " compare them again, and each snapshot a full copy.",
        ),
    ]


def _permissions_fix(
    dst_vol: LocalVolume | RemoteVolume,
    path: str,
    ctx: TroubleshootContext,
) -> Lines:
    sentinel_path = f"{path}/{DESTINATION_SENTINEL}"
    return [
        format_line(
            FIX,
            sentinel_path,
            " is executable, as every file is on a filesystem that keeps no"
            " permissions. rsync then takes all files as changed, and each"
            " snapshot takes the space of a full copy.",
        ),
        format_line(FIX, "Mount the filesystem with permissions:"),
        format_line(STEP, _WSL_METADATA),
        format_line(STEP, "NTFS with ntfs-3g: add the mount option permissions"),
        *_clear_executable(dst_vol, sentinel_path, ctx),
        format_line(
            FIX,
            "Or do without permissions: add --no-perms to the extra-options of"
            " the sync's rsync-options.",
        ),
    ]


def _destination_layout_fix(
    error: DestinationEndpointErrorKind,
    vol: LocalVolume | RemoteVolume,
    path: str,
    endpoint_slug: SyncEndpointSlug,
    ctx: TroubleshootContext,
) -> Lines:
    """Return the fixes for the directory layout shared by every destination."""
    snapshots = f"{path}/{SNAPSHOTS_DIR}"
    latest = f"{path}/{LATEST_LINK}"
    match error:
        case DestinationEndpointErrorKind.SENTINEL_NOT_FOUND:
            return sentinel_fix(vol, path, ctx)
        case DestinationEndpointErrorKind.SENTINEL_UNREADABLE:
            return sentinel_unreadable_fix(vol, path, DESTINATION_SENTINEL, ctx)
        case DestinationEndpointErrorKind.NOT_WRITABLE:
            return [
                format_line(
                    FIX,
                    "The destination endpoint directory ",
                    f"{path}/",
                    " is not writable. Fix permissions:",
                ),
                *chown_lines(vol, path, ctx),
            ]
        case DestinationEndpointErrorKind.SNAPSHOTS_DIR_NOT_FOUND:
            # Endpoint dir is expected to be user-writable by this point
            # (fixed via NOT_WRITABLE if needed), so a plain mkdir suffices
            # regardless of snapshot backend.
            return mkdir_lines(vol, snapshots, ctx)
        case DestinationEndpointErrorKind.SNAPSHOTS_DIR_NOT_WRITABLE:
            return [
                format_line(
                    FIX,
                    f"The destination {SNAPSHOTS_DIR}/ directory (",
                    snapshots,
                    ") is not writable. Fix permissions:",
                ),
                *chown_lines(vol, snapshots, ctx),
            ]
        case DestinationEndpointErrorKind.LATEST_SYMLINK_NOT_FOUND:
            return [
                format_line(
                    FIX,
                    "Destination has snapshots enabled but ",
                    latest,
                    " symlink does not exist. Create it:",
                ),
                *reset_latest(vol, path, endpoint_slug, ctx),
            ]
        case DestinationEndpointErrorKind.LATEST_SYMLINK_INVALID:
            return [
                format_line(
                    FIX,
                    "Destination ",
                    latest,
                    " symlink points to an invalid target. Reset it:",
                ),
                *reset_latest(vol, path, endpoint_slug, ctx),
            ]
        case DestinationEndpointErrorKind.LATEST_SYMLINK_UNREADABLE:
            return latest_unreadable_fix(vol, path, ctx)
        case _:
            return [format_line(FIX, "Fix the volume errors reported above.")]


def _zfs_fix(
    error: DestinationEndpointErrorKind,
    endpoint: SyncEndpoint,
    vol: LocalVolume | RemoteVolume,
    path: str,
    ctx: TroubleshootContext,
) -> Lines:
    """Return the fixes for a destination with ZFS snapshots."""
    staging = f"{path}/{STAGING_DIR}"
    match error:
        case DestinationEndpointErrorKind.STAGING_NOT_ZFS_DATASET:
            return [
                format_line(
                    FIX,
                    f"No ZFS dataset is mounted at the destination {STAGING_DIR}/ (",
                    staging,
                    "). If it has one, mount it: its pool may not be imported, or its"
                    " encryption key not loaded. Otherwise, move the directory aside"
                    " and create the dataset:",
                ),
                volume_command(["mv", staging, f"{staging}.old"], vol, ctx),
                *zfs_create_lines(vol, staging, ctx),
                format_line(
                    FIX,
                    "On another filesystem, set another `engine` in the endpoint's"
                    " `snapshots`.",
                ),
            ]
        case DestinationEndpointErrorKind.ZFS_SNAPDIR_NOT_HIDDEN:
            return [
                format_line(
                    FIX,
                    "ZFS must keep the .zfs directory of ",
                    staging,
                    " hidden: visible, a sync would try to delete it, and disabled,"
                    " nobody could read the snapshots. Hide it:",
                ),
                *zfs_hide_lines(vol, staging, ctx),
            ]
        case DestinationEndpointErrorKind.ZFS_PERMISSIONS_MISSING:
            return [
                format_line(
                    FIX,
                    "The user nbkp runs as may not snapshot the dataset at ",
                    staging,
                    ", or not delete its snapshots. Allow it to:",
                ),
                *zfs_allow_lines(vol, staging, ctx),
            ]
        case _:
            return _zfs_link_lines(endpoint, vol, path, ctx)


def _zfs_link_lines(
    endpoint: SyncEndpoint,
    vol: LocalVolume | RemoteVolume,
    path: str,
    ctx: TroubleshootContext,
) -> Lines:
    snapshots = f"{path}/{SNAPSHOTS_DIR}"
    return [
        format_line(
            FIX,
            "With ZFS snapshots, ",
            snapshots,
            " is a symlink to where ZFS shows them. If it is a directory, move it"
            " aside first. Create the link:",
        ),
        volume_command(
            ["ln", "-sfn", zfs_snapshots_target(endpoint), snapshots],
            vol,
            ctx,
        ),
    ]


def _staging_create_lines(
    vol: LocalVolume | RemoteVolume,
    path: str,
    mode: SnapshotMode,
    ctx: TroubleshootContext,
) -> Lines:
    """Return how to create the ``staging/`` that *mode* takes snapshots of."""
    staging = f"{path}/{STAGING_DIR}"
    match mode:
        case "btrfs":
            # Endpoint dir is expected to be user-writable by this point
            # (fixed via NOT_WRITABLE if needed), so subvolume create runs
            # without sudo (kernel 5.8+).
            return [
                volume_command(["btrfs", "subvolume", "create", staging], vol, ctx),
            ]
        case "zfs":
            return zfs_create_lines(vol, staging, ctx)
        # The last two have no staging/, so it is never missing.
        case "reflink" | "hard-link" | "none":
            return mkdir_lines(vol, staging, ctx)


def _destination_snapshot_backend_fix(
    error: DestinationEndpointErrorKind,
    vol: LocalVolume | RemoteVolume,
    path: str,
    ctx: TroubleshootContext,
) -> Lines:
    staging = f"{path}/{STAGING_DIR}"
    snapshots = f"{path}/{SNAPSHOTS_DIR}"
    match error:
        case DestinationEndpointErrorKind.STAGING_NOT_BTRFS_SUBVOLUME:
            # staging/ exists as a plain directory, so `subvolume create` on its
            # path fails until the directory is moved out of the way.
            staging_aside = f"{staging}.old"
            return [
                format_line(
                    FIX,
                    f"The destination {STAGING_DIR}/ directory (",
                    staging,
                    ") is a plain directory, not a btrfs subvolume."
                    " Move it aside and create the subvolume in its place:",
                ),
                *[
                    format_command(wrap_cmd(cmd, vol, ctx.resolved_endpoints))
                    for cmd in (
                        ["sudo", "mv", staging, staging_aside],
                        ["sudo", "btrfs", "subvolume", "create", staging],
                        ["sudo", "mkdir", "-p", snapshots],
                        ["sudo", "chown", "<user>:<group>", staging, snapshots],
                    )
                ],
                format_line(
                    FIX,
                    "Remove ",
                    staging_aside,
                    " once the next sync has succeeded.",
                ),
            ]
        case DestinationEndpointErrorKind.STAGING_NOT_WRITABLE:
            return [
                format_line(
                    FIX,
                    f"The destination {STAGING_DIR}/ directory (",
                    staging,
                    ") is not writable. Fix permissions:",
                ),
                *chown_lines(vol, staging, ctx),
            ]
        case DestinationEndpointErrorKind.VOL_NOT_BTRFS:
            return [
                format_line(FIX, "The destination is not on a btrfs filesystem."),
                format_line(
                    FIX,
                    "Move it to a btrfs volume, or set `engine: hard-link` in its"
                    " `snapshots` instead.",
                ),
            ]
        case DestinationEndpointErrorKind.VOL_FS_TYPE_UNKNOWN:
            return [
                format_line(
                    FIX,
                    "The volume's filesystem type could not be read (`stat -f`, or"
                    " `df -P` and `mount` for a local volume on macOS).",
                ),
                format_line(FIX, "Check that the volume path exists and is readable:"),
                format_command(
                    wrap_cmd(
                        ["stat", "-f", "-c", "%T", vol.path or "<volume-path>"],
                        vol,
                        ctx.resolved_endpoints,
                    ),
                    STEP,
                ),
            ]
        case DestinationEndpointErrorKind.VOL_NOT_MOUNTED_USER_SUBVOL_RM:
            return user_subvol_rm_fix(vol, ctx)
        case DestinationEndpointErrorKind.VOL_NO_HARDLINK_SUPPORT:
            return [
                format_line(
                    FIX,
                    "The destination filesystem does not support hard links (e.g."
                    " FAT/exFAT). Use a filesystem like ext4, xfs, or btrfs, or use"
                    " `engine: btrfs` in its `snapshots` on a btrfs volume.",
                ),
            ]
        case DestinationEndpointErrorKind.VOL_REFUSES_SNAPSHOT_NAMES:
            return [
                format_line(
                    FIX,
                    "The destination refuses names with a colon, which those of"
                    " snapshots have. NTFS does when it is mounted with"
                    " windows_names, as udisks does, and some versions of the ntfs3"
                    " driver always do.",
                ),
                format_line(
                    FIX,
                    "nbkp does not support NTFS on Linux yet. Use a filesystem like"
                    " ext4, xfs, or btrfs, or remove `snapshots` from the sync"
                    " endpoint to keep a plain copy.",
                ),
            ]
        case DestinationEndpointErrorKind.VOL_NO_REFLINK_SUPPORT:
            return [
                format_line(
                    FIX,
                    "Files cannot be cloned on the destination filesystem. nbkp takes"
                    " reflink snapshots on XFS, btrfs and APFS (local volumes on a Mac"
                    " only). An XFS filesystem formatted without reflinks has to be"
                    " reformatted to gain them.",
                ),
                format_line(
                    FIX,
                    "Move the destination to such a volume, or set"
                    " `engine: hard-link` in its `snapshots` instead.",
                ),
            ]
        case _:
            return []
