"""
Observe sync endpoints, without interpreting what is an error.

No ``SyncErrorKind`` interpretation happens here: the sync layer translates diagnostics
and capabilities into errors.

``VolumeCapabilities`` is accepted to decide *which* checks to run
(e.g. btrfs subvolume only when the filesystem is btrfs), avoiding
wasteful remote commands.
"""

from typing import assert_never

from nbkp.config import (
    InPlaceSnapshotsEndpoint,
    SnapshotMode,
    SyncEndpoint,
    Volume,
    resolve_endpoint_path,
)
from nbkp.fsprotocol import (
    DESTINATION_SENTINEL,
    DEVNULL_TARGET,
    LATEST_LINK,
    SNAPSHOTS_DIR,
    SOURCE_SENTINEL,
    STAGING_DIR,
    ZFS_SNAPSHOTS_SUBDIR,
    Snapshot,
)
from nbkp.hostengine.engines import KEEPS_NO_PERMISSIONS_SCRIPT
from nbkp.preflight.snapshot_checks import (
    check_btrfs_subvolume,
    check_owned_by_user,
    probe_btrfs_readonly,
    probe_other_filesystems,
    probe_snapshot_names_refused,
    probe_zfs_dataset,
    probe_zfs_permissions_missing,
)
from nbkp.preflight.status.endpoint import (
    DestinationEndpointDiagnostics,
    LatestSymlinkState,
    SnapshotDirsDiagnostics,
    SourceCaptureDiagnostics,
    SourceEndpointDiagnostics,
    StagingDiagnostics,
    ZfsDiagnostics,
)
from nbkp.preflight.status.ssh import HostToolCapabilities
from nbkp.preflight.status.volume import VolumeCapabilities
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.probes import (
    VolumeReadError,
    check_directory_exists,
    check_directory_writable,
    check_endpoint_sentinel,
    check_file_executable,
    read_symlink,
)
from nbkp.snapshotengine.common import captured_subdir, zfs_snapshots_target


def observe_source_endpoint(
    endpoint: SyncEndpoint,
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> SourceEndpointDiagnostics:
    """
    Return what the source endpoint's directory holds.

    Looks for the source sentinel, and, when the endpoint has snapshots, its snapshot
    directories and ``latest`` symlink. When the sentinel's presence cannot be told,
    nothing else is probed: the rest of the directory would be as unreadable.
    """
    try:
        sentinel_exists = check_endpoint_sentinel(
            volume,
            endpoint.subdir,
            SOURCE_SENTINEL,
            resolved_endpoints,
            run=run,
        )
    except VolumeReadError as e:
        return SourceEndpointDiagnostics(
            endpoint_slug=endpoint.slug,
            sentinel_exists=False,
            sentinel_unreadable=e.detail,
        )
    src_ep = resolve_endpoint_path(volume, endpoint.subdir)
    has_snapshots = endpoint.snapshot_mode != "none"

    return SourceEndpointDiagnostics(
        endpoint_slug=endpoint.slug,
        sentinel_exists=sentinel_exists,
        snapshot_dirs=(
            _check_snapshot_dirs(volume, src_ep, resolved_endpoints, run=run)
            if has_snapshots
            else None
        ),
        latest=(
            _read_latest_state(volume, src_ep, resolved_endpoints, run=run)
            if has_snapshots
            else None
        ),
    )


def observe_destination_endpoint(
    endpoint: SyncEndpoint,
    volume: Volume,
    capabilities: VolumeCapabilities,
    resolved_endpoints: ResolvedEndpoints,
    *,
    host_tools: HostToolCapabilities,
    compares_permissions: bool = False,
    may_ignore_permissions: bool = False,
    run: VolumeCommandRunner = run_on_volume,
) -> DestinationEndpointDiagnostics:
    """
    Return what the destination endpoint's directory holds and allows.

    Looks for the destination sentinel and whether the directory is writable, and,
    per snapshot mode, the staging directory, snapshot directories, ``latest``
    symlink, whether the names of hard-link snapshots can be created, where the
    filesystem may refuse them, whether the latest btrfs snapshot is read-only,
    whether a source can be captured by the snapshots this endpoint holds, and whether
    the filesystem of hard-link snapshots keeps permissions, when the sync that fills
    them *compares_permissions*. *may_ignore_permissions* asks its host whether
    that sync should do without them. *capabilities* and
    *host_tools* skip the probes the volume or its host cannot answer. When the
    sentinel's presence cannot be told, nothing else is probed.
    """
    try:
        sentinel_exists = check_endpoint_sentinel(
            volume,
            endpoint.subdir,
            DESTINATION_SENTINEL,
            resolved_endpoints,
            run=run,
        )
    except VolumeReadError as e:
        return DestinationEndpointDiagnostics(
            endpoint_slug=endpoint.slug,
            sentinel_exists=False,
            sentinel_unreadable=e.detail,
            endpoint_writable=False,
        )
    dst_ep = resolve_endpoint_path(volume, endpoint.subdir)
    latest = (
        _read_latest_state(volume, dst_ep, resolved_endpoints, run=run)
        if endpoint.snapshot_mode != "none"
        else None
    )

    staging = _check_staging(
        endpoint,
        volume,
        capabilities,
        dst_ep,
        resolved_endpoints,
        host_tools=host_tools,
        run=run,
    )

    captured = resolve_endpoint_path(volume, captured_subdir(endpoint))
    capture = (
        _check_capture(
            endpoint,
            volume,
            captured,
            resolved_endpoints,
            run=run,
        )
        if isinstance(endpoint, InPlaceSnapshotsEndpoint)
        and host_tools.has_stat
        and _snapshots_supported(endpoint.snapshot_mode, capabilities, host_tools)
        else None
    )

    sentinel_executable = (
        check_file_executable(
            volume,
            f"{dst_ep}/{DESTINATION_SENTINEL}",
            resolved_endpoints,
            run=run,
        )
        if endpoint.snapshot_mode == "hard-link"
        and sentinel_exists
        and compares_permissions
        else None
    )

    writable = check_directory_writable(volume, dst_ep, resolved_endpoints, run=run)

    return DestinationEndpointDiagnostics(
        endpoint_slug=endpoint.slug,
        sentinel_exists=sentinel_exists,
        endpoint_writable=writable,
        snapshot_names_refused=(
            probe_snapshot_names_refused(volume, dst_ep, resolved_endpoints, run=run)
            if endpoint.snapshot_mode == "hard-link"
            and capabilities.may_refuse_colons
            # Nothing is written where the sentinel does not say that it may be.
            and sentinel_exists
            and writable
            else None
        ),
        staging=staging,
        capture=capture,
        zfs=(
            _check_zfs(volume, captured, resolved_endpoints, run=run)
            if endpoint.snapshot_mode == "zfs"
            and (
                (staging is not None and staging.exists)
                or (capture is not None and capture.exists)
            )
            else None
        ),
        snapshot_dirs=_check_destination_snapshot_dirs(
            endpoint,
            volume,
            dst_ep,
            resolved_endpoints,
            run=run,
        ),
        latest=latest,
        latest_snapshot_readonly=(
            probe_btrfs_readonly(
                volume,
                f"{dst_ep}/{latest.raw_target}",
                resolved_endpoints,
                run=run,
            )
            if endpoint.snapshot_mode == "btrfs"
            and host_tools.has_btrfs
            and capabilities.is_btrfs_filesystem is True
            and latest is not None
            and latest.snapshot is not None
            else None
        ),
        sentinel_executable=sentinel_executable,
        permissions_ignored=(
            sentinel_executable is True
            and may_ignore_permissions
            and run(
                ["sh", "-c", KEEPS_NO_PERMISSIONS_SCRIPT, "sh", dst_ep],
                volume,
                resolved_endpoints,
                idempotent=True,
            ).returncode
            == 0
        ),
    )


def _check_staging(
    endpoint: SyncEndpoint,
    volume: Volume,
    capabilities: VolumeCapabilities,
    dst_ep: str,
    resolved_endpoints: ResolvedEndpoints,
    *,
    host_tools: HostToolCapabilities,
    run: VolumeCommandRunner,
) -> StagingDiagnostics | None:
    if not (
        endpoint.has_staging
        and host_tools.has_stat
        and _snapshots_supported(endpoint.snapshot_mode, capabilities, host_tools)
    ):
        return None

    staging_subdir = (
        f"{endpoint.subdir}/{STAGING_DIR}"
        if endpoint.subdir is not None
        else STAGING_DIR
    )
    staging_path = f"{dst_ep}/{STAGING_DIR}"
    staging_exists = check_directory_exists(
        volume,
        staging_path,
        resolved_endpoints,
        run=run,
    )
    return StagingDiagnostics(
        exists=staging_exists,
        is_subvolume=(
            staging_exists
            and check_btrfs_subvolume(
                volume,
                staging_subdir,
                resolved_endpoints,
                run=run,
            )
            if endpoint.snapshot_mode == "btrfs"
            else None
        ),
        writable=(
            check_directory_writable(volume, staging_path, resolved_endpoints, run=run)
            if staging_exists
            else None
        ),
    )


def _snapshots_supported(
    mode: SnapshotMode,
    capabilities: VolumeCapabilities,
    host_tools: HostToolCapabilities,
) -> bool:
    """Return whether the volume is known to support the snapshots of *mode*."""
    match mode:
        case "btrfs":
            return capabilities.is_btrfs_filesystem is True
        case "reflink":
            return capabilities.reflink_supported is True
        case "zfs":
            # Whether what is captured is a dataset is checked once it exists.
            return host_tools.has_zfs
        case "hard-link" | "none":
            return False
        case _:
            assert_never(mode)


def _check_capture(
    endpoint: InPlaceSnapshotsEndpoint,
    volume: Volume,
    captured: str,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> SourceCaptureDiagnostics:
    """Return whether snapshots can capture the source at *captured*."""
    btrfs = endpoint.snapshot_mode == "btrfs"
    if not check_directory_exists(volume, captured, resolved_endpoints, run=run):
        return SourceCaptureDiagnostics(exists=False)
    return SourceCaptureDiagnostics(
        exists=True,
        is_subvolume=(
            check_btrfs_subvolume(
                volume,
                endpoint.captures,
                resolved_endpoints,
                run=run,
            )
            if btrfs
            else None
        ),
        owned=(
            check_owned_by_user(volume, captured, resolved_endpoints, run=run)
            if btrfs
            else None
        ),
        other_filesystems=probe_other_filesystems(
            endpoint,
            volume,
            captured,
            resolved_endpoints,
            run=run,
        ),
    )


def _check_zfs(
    volume: Volume,
    captured: str,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> ZfsDiagnostics:
    dataset = probe_zfs_dataset(volume, captured, resolved_endpoints, run=run)
    if dataset is None:
        return ZfsDiagnostics()
    name, snapdir = dataset
    return ZfsDiagnostics(
        dataset=name,
        snapdir=snapdir,
        is_dataset_root=check_directory_exists(
            volume,
            f"{captured}/{ZFS_SNAPSHOTS_SUBDIR}",
            resolved_endpoints,
            run=run,
        ),
        permissions_missing=probe_zfs_permissions_missing(
            volume,
            captured,
            resolved_endpoints,
            run=run,
        ),
    )


def _check_destination_snapshot_dirs(
    endpoint: SyncEndpoint,
    volume: Volume,
    dst_ep: str,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> SnapshotDirsDiagnostics | None:
    match endpoint.snapshot_mode:
        case "none":
            return None
        case "zfs":
            path = f"{dst_ep}/{SNAPSHOTS_DIR}"
            return SnapshotDirsDiagnostics(
                exists=check_directory_exists(
                    volume,
                    path,
                    resolved_endpoints,
                    run=run,
                ),
                links_to_zfs=_links_to(
                    zfs_snapshots_target(endpoint),
                    volume,
                    path,
                    resolved_endpoints,
                    run=run,
                ),
            )
        case "btrfs" | "hard-link" | "reflink":
            return _check_snapshot_dirs(volume, dst_ep, resolved_endpoints, run=run)


def _links_to(
    expected: str,
    volume: Volume,
    path: str,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> bool:
    try:
        target = read_symlink(volume, path, resolved_endpoints, run=run)
    except VolumeReadError:
        return False
    else:
        return target == expected


def _check_snapshot_dirs(
    volume: Volume,
    endpoint_path: str,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> SnapshotDirsDiagnostics:
    snaps_path = f"{endpoint_path}/{SNAPSHOTS_DIR}"
    exists = check_directory_exists(volume, snaps_path, resolved_endpoints, run=run)
    writable = (
        check_directory_writable(volume, snaps_path, resolved_endpoints, run=run)
        if exists
        else None
    )
    return SnapshotDirsDiagnostics(exists=exists, writable=writable)


def _read_latest_state(
    volume: Volume,
    endpoint_path: str,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> LatestSymlinkState:
    # read_symlink alone tells absent from present: on a remote volume that
    # is one ``readlink`` round-trip, two only when it fails.
    latest_path = f"{endpoint_path}/{LATEST_LINK}"
    try:
        raw_target = read_symlink(volume, latest_path, resolved_endpoints, run=run)
    except VolumeReadError as e:
        return LatestSymlinkState(exists=True, unreadable=e.detail or "cannot read")
    match raw_target:
        case None:
            return LatestSymlinkState(exists=False)
        case target if target == DEVNULL_TARGET:
            return LatestSymlinkState(exists=True, raw_target=DEVNULL_TARGET)
        case target:
            snapshot = (
                _parse_snapshot(target)
                if check_directory_exists(
                    volume,
                    f"{endpoint_path}/{target}",
                    resolved_endpoints,
                    run=run,
                )
                else None
            )
            # An existing directory whose name is not a snapshot timestamp
            # (``latest -> snapshots/foo``) is as invalid as a missing one.
            return LatestSymlinkState(
                exists=True,
                raw_target=target,
                target_valid=snapshot is not None,
                snapshot=snapshot,
            )


def _parse_snapshot(target: str) -> Snapshot | None:
    """Return the snapshot *target* designates, if it is one of this endpoint's."""
    try:
        return Snapshot.from_latest_target(target)
    except ValueError:
        return None
