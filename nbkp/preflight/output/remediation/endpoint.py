"""
Fixes for source and destination endpoint errors and warnings.

Sentinels, directories, snapshot layouts and ``latest``.
"""

from nbkp.config import (
    LocalVolume,
    RemoteVolume,
    SnapshotMode,
    SyncEndpoint,
)
from nbkp.config.output import endpoint_path
from nbkp.fsprotocol import (
    DESTINATION_SENTINEL,
    LATEST_LINK,
    SNAPSHOTS_DIR,
    SOURCE_SENTINEL,
    STAGING_DIR,
)
from nbkp.preflight.output.remediation.common import (
    FIX,
    STEP,
    Lines,
    TroubleshootContext,
    chown_lines,
    format_command,
    format_line,
    latest_unreadable_fix,
    mkdir_lines,
    reset_latest,
    sentinel_fix,
    sentinel_unreadable_fix,
    user_subvol_rm_fix,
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
            return sentinel_fix(src_vol, path, SOURCE_SENTINEL, ctx)
        case SourceEndpointErrorKind.SENTINEL_UNREADABLE:
            return sentinel_unreadable_fix(src_vol, path, SOURCE_SENTINEL, ctx)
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
            # regardless of snapshot backend.
            return mkdir_lines(src_vol, f"{path}/{SNAPSHOTS_DIR}", ctx)
        case SourceEndpointErrorKind.VOLUME_INACTIVE:
            return [format_line(FIX, "Fix the volume errors reported above.")]


def format_destination_endpoint_error_fix(
    error: DestinationEndpointErrorKind,
    endpoint: SyncEndpoint,
    ctx: TroubleshootContext,
) -> Lines:
    """Return the fix for the error *error* on the destination *endpoint*."""
    dst_vol = ctx.config.volumes[endpoint.volume]
    path = endpoint_path(dst_vol, endpoint.subdir)
    match error:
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
        case _:
            return _destination_snapshot_backend_fix(
                error,
                dst_vol,
                path,
                endpoint.snapshot_mode,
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


def _destination_layout_fix(
    error: DestinationEndpointErrorKind,
    vol: LocalVolume | RemoteVolume,
    path: str,
    endpoint_slug: str,
    ctx: TroubleshootContext,
) -> Lines:
    """Return the fixes for the directory layout shared by every destination."""
    snapshots = f"{path}/{SNAPSHOTS_DIR}"
    latest = f"{path}/{LATEST_LINK}"
    match error:
        case DestinationEndpointErrorKind.SENTINEL_NOT_FOUND:
            return sentinel_fix(vol, path, DESTINATION_SENTINEL, ctx)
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


def _destination_snapshot_backend_fix(
    error: DestinationEndpointErrorKind,
    vol: LocalVolume | RemoteVolume,
    path: str,
    snapshot_mode: SnapshotMode,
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
        case DestinationEndpointErrorKind.STAGING_NOT_FOUND if snapshot_mode != "btrfs":
            return mkdir_lines(vol, staging, ctx)
        case DestinationEndpointErrorKind.STAGING_NOT_FOUND:
            # Endpoint dir is expected to be user-writable by this point
            # (fixed via NOT_WRITABLE if needed), so subvolume create runs
            # without sudo (kernel 5.8+).
            return [
                format_command(
                    wrap_cmd(
                        ["btrfs", "subvolume", "create", staging],
                        vol,
                        ctx.resolved_endpoints,
                    ),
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
