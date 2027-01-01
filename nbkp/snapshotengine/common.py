"""Snapshot operations shared by the btrfs and hard-link backends."""

import enum
import os
import posixpath
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Protocol

from nbkp.config import (
    Config,
    InPlaceSnapshotsEndpoint,
    LocalVolume,
    RemoteVolume,
    RetentionConfig,
    SyncConfig,
    SyncEndpoint,
    Volume,
    every_preset,
    resolve_endpoint_path,
    system_files_at_root,
)
from nbkp.fsprotocol import (
    DEVNULL_TARGET,
    LATEST_LINK,
    OTHER_FILESYSTEMS_SCRIPT,
    SNAPSHOTS_DIR,
    STAGING_DIR,
    ZFS_SNAPSHOTS_SUBDIR,
    Snapshot,
)
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.errors import ssh_connection_errors
from nbkp.remote.probes import VolumeReadError, list_snapshot_dir, read_symlink
from nbkp.snapshotengine.errors import (
    SnapshotOp,
    SnapshotOperationError,
    SnapshotOutOfOrderError,
    SnapshotPruneError,
    local_fs_op,
    run_checked,
)
from nbkp.snapshotengine.retention import select_kept


def is_macos_local(volume: Volume, platform: str) -> bool:
    """
    Return whether commands on *volume* run on macOS (*platform* is ``sys.platform``).

    Only a local volume's can: a remote host that keeps snapshots runs GNU tools.
    """
    return isinstance(volume, LocalVolume) and platform == "darwin"


def create_snapshot_timestamp(
    now: datetime,
    volume: Volume,
    platform: str,
) -> Snapshot:
    """
    Return the snapshot to create at *now* on *volume*.

    On a local volume under macOS (*platform* is ``sys.platform``) the name
    uses hyphens instead of colons, which APFS/HFS+ forbid in filenames.
    """
    return Snapshot.create(now, macos_local=is_macos_local(volume, platform))


class NoDestinationError(ValueError):
    """A snapshot operation on a sync that writes to no endpoint: a bug."""


def destination_of(sync: SyncConfig, config: Config) -> SyncEndpoint:
    """Return the endpoint that *sync* writes to, which it must have."""
    match config.destination_endpoint(sync):
        case SyncEndpoint() as endpoint:
            return endpoint
        case None:
            raise NoDestinationError(sync.slug)


def resolve_dest_path(sync: SyncConfig, config: Config) -> str:
    """Return the absolute path of *sync*'s destination endpoint on its volume."""
    dst = destination_of(sync, config)
    return resolve_endpoint_path(config.volumes[dst.volume], dst.subdir)


def destination_volume(sync: SyncConfig, config: Config) -> Volume:
    """Return the volume that holds *sync*'s destination."""
    return config.volumes[destination_of(sync, config).volume]


def snapshots_dir(sync: SyncConfig, config: Config) -> str:
    """Return the path of the ``snapshots/`` directory under *sync*'s destination."""
    return f"{resolve_dest_path(sync, config)}/{SNAPSHOTS_DIR}"


def captured_subdir(endpoint: SyncEndpoint) -> str | None:
    """
    Return the directory that a snapshot in *endpoint* captures, below its volume.

    ``staging/`` for a backup, which the sync just filled, and the source itself for the
    in-place snapshots: ``None`` when that is the whole volume.
    """
    match endpoint:
        case InPlaceSnapshotsEndpoint():
            return endpoint.captures
        case _:
            return posixpath.join(endpoint.subdir or "", STAGING_DIR)


def content_path(sync: SyncConfig, config: Config) -> str:
    """Return the path of the directory that a snapshot of *sync* captures."""
    return resolve_endpoint_path(
        destination_volume(sync, config),
        captured_subdir(destination_of(sync, config)),
    )


def names_left_out(endpoint: SyncEndpoint) -> tuple[str, ...]:
    """
    Return what a copy of the directory *endpoint* captures leaves out, at its top.

    A source that is a whole volume holds its own snapshots, and what operating systems
    keep there, most of which nobody can read. One such file would fail the copy, so
    this does not depend on the ``system-filters`` of the syncs that read it.
    """
    match endpoint:
        case InPlaceSnapshotsEndpoint(captures=None, subdir=str() as subdir):
            return (
                subdir.split("/", 1)[0],
                *(n.rstrip("/") for n in system_files_at_root(every_preset())),
            )
        case _:
            return ()


def build_other_filesystems_args(
    endpoint: InPlaceSnapshotsEndpoint,
    captured: str,
) -> list[str]:
    """
    Return the command that prints what a snapshot of *captured* would leave empty.

    *captured* is the path of the source that *endpoint* holds the snapshots of. It must
    not be on another filesystem itself for a clone, which has to stay on that of its
    volume. The subvolumes in it count for a btrfs snapshot, which does not enter them.
    """
    with_itself = endpoint.snapshot_mode == "reflink" and endpoint.captures is not None
    with_subvolumes = endpoint.snapshot_mode == "btrfs"
    flags = ["yes" if flag else "no" for flag in (with_itself, with_subvolumes)]
    return ["sh", "-c", OTHER_FILESYSTEMS_SCRIPT, "sh", captured, *flags]


def zfs_snapshots_target(endpoint: SyncEndpoint) -> str:
    """Return what ``snapshots`` links to in *endpoint*, where ZFS shows them."""
    return posixpath.relpath(
        posixpath.join("/", captured_subdir(endpoint) or "", ZFS_SNAPSHOTS_SUBDIR),
        posixpath.join("/", endpoint.subdir or ""),
    )


def ensure_after_latest(
    sync: SyncConfig,
    config: Config,
    *,
    now: datetime,
    platform: str,
    latest: Snapshot | None,
    op: SnapshotOp,
) -> None:
    """
    Refuse to name a new snapshot that would not sort after *latest*.

    Snapshot names are timestamps, and orphan cleanup treats every
    snapshot newer than ``latest`` as a leftover of a failed sync.  A
    snapshot taken while the clock is behind (a host without NTP yet, a
    manual change) would move ``latest`` back in time, and the next run
    would delete every complete snapshot taken before as an orphan.  A
    name equal to ``latest``'s would reuse the latest complete snapshot.
    Either way the sync must fail instead: raises
    :class:`~nbkp.snapshotengine.errors.SnapshotOutOfOrderError`.
    """
    snapshot = create_snapshot_timestamp(
        now,
        destination_volume(sync, config),
        platform,
    )
    if latest is not None and snapshot.timestamp <= latest.timestamp:
        path = f"{snapshots_dir(sync, config)}/{snapshot.name}"
        raise SnapshotOutOfOrderError(op, path, latest.name)


def list_snapshots(
    sync: SyncConfig,
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> list[Snapshot]:
    """
    List all snapshots sorted oldest-first.

    An absent ``snapshots/`` directory means no snapshots yet and yields
    ``[]``; any other listing failure raises
    :class:`~nbkp.snapshotengine.errors.SnapshotOperationError`, so pruning
    never acts on a listing it could not read.
    """
    path = snapshots_dir(sync, config)
    try:
        return list_snapshot_dir(
            destination_volume(sync, config),
            path,
            resolved_endpoints,
            run=run,
        )
    except VolumeReadError as e:
        raise SnapshotOperationError(SnapshotOp.LIST, path, e.detail) from e
    except ssh_connection_errors() as e:
        raise SnapshotOperationError(SnapshotOp.LIST, path, str(e)) from e


def _read_raw_symlink_target(
    volume: Volume,
    latest_path: str,
    resolved_endpoints: ResolvedEndpoints,
    run: VolumeCommandRunner,
) -> str | None:
    """
    Read the raw symlink target string, or None if there is no symlink.

    A symlink that exists but cannot be read raises instead of returning
    ``None``: callers use the target to protect the latest snapshot from
    pruning, so "unknown" must never be mistaken for "absent".
    """
    op = SnapshotOp.READ_LATEST
    try:
        return read_symlink(volume, latest_path, resolved_endpoints, run=run)
    except VolumeReadError as e:
        raise SnapshotOperationError(op, latest_path, e.detail) from e
    except ssh_connection_errors() as e:
        # Transport errors and local filesystem errors, both OSError.
        raise SnapshotOperationError(op, latest_path, str(e)) from e


class NoLatestSnapshot(enum.Enum):
    """Why ``latest`` designates no snapshot, as :func:`read_latest_link` reports it."""

    ABSENT = "absent"
    """There is no ``latest`` symlink: nbkp never removes it, so it was lost."""
    NONE_YET = "none-yet"
    """``latest`` points to ``/dev/null``: no sync has completed yet."""


def read_latest_link(
    sync: SyncConfig,
    config: Config,
    *,
    resolved_endpoints: ResolvedEndpoints,
    run: VolumeCommandRunner = run_on_volume,
) -> Snapshot | NoLatestSnapshot:
    """
    Read the snapshot *sync*'s ``latest`` symlink designates.

    Tells an absent symlink from one pointing to ``/dev/null`` (the
    canonical "no snapshot yet" marker), for callers that act differently on
    each.  A target that is not ``snapshots/<name>`` (see
    :meth:`Snapshot.from_latest_target`) raises
    :class:`~nbkp.snapshotengine.errors.SnapshotOperationError`: callers use it to
    protect the latest snapshot, so it must not be guessed at.
    """
    resolved = resolved_endpoints
    latest_path = f"{resolve_dest_path(sync, config)}/{LATEST_LINK}"
    target = _read_raw_symlink_target(
        destination_volume(sync, config),
        latest_path,
        resolved,
        run,
    )

    match target:
        case None:
            return NoLatestSnapshot.ABSENT
        case str() if target == DEVNULL_TARGET:
            return NoLatestSnapshot.NONE_YET
        case _:
            try:
                return Snapshot.from_latest_target(target)
            except ValueError as e:
                raise SnapshotOperationError(
                    SnapshotOp.READ_LATEST,
                    latest_path,
                    f"not a snapshot: {target}",
                ) from e


def read_latest_symlink(
    sync: SyncConfig,
    config: Config,
    *,
    resolved_endpoints: ResolvedEndpoints,
    run: VolumeCommandRunner = run_on_volume,
) -> Snapshot | None:
    """
    Read the latest symlink target, returning a Snapshot.

    Returns ``None`` if the symlink does not exist or points to
    ``/dev/null``; :func:`read_latest_link` tells the two apart.  An
    invalid target raises as there.
    """
    match read_latest_link(
        sync,
        config,
        resolved_endpoints=resolved_endpoints,
        run=run,
    ):
        case Snapshot() as snapshot:
            return snapshot
        case NoLatestSnapshot():
            return None


def _replace_local_symlink(latest_path: str, target: str) -> None:
    """
    Point *latest_path* at *target* in one atomic step.

    The link is made under a temporary name next to it and renamed over
    ``latest``, so an interruption leaves either the old or the new link,
    never none (which preflight would report as a missing ``latest``).
    """
    p = Path(latest_path)
    tmp = p.with_name(f".{p.name}.nbkp-tmp-{os.getpid()}")
    tmp.unlink(missing_ok=True)
    tmp.symlink_to(target)
    try:
        tmp.replace(p)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise


def build_update_latest_args(target: str, latest_path: str) -> list[str]:
    """
    Return the command pointing the ``latest`` link at *latest_path* to *target*.

    Run on a remote volume; a local ``latest`` is replaced atomically instead
    (see :func:`update_latest_symlink`), to the same effect.
    """
    return ["ln", "-sfn", target, latest_path]


def update_latest_symlink(
    sync: SyncConfig,
    config: Config,
    snapshot: Snapshot,
    *,
    resolved_endpoints: ResolvedEndpoints,
    run: VolumeCommandRunner = run_on_volume,
) -> None:
    """
    Point *sync*'s ``latest`` symlink at *snapshot*.

    The target is relative (``snapshots/<name>``).  Locally the link is
    replaced atomically; on a remote volume ``ln -sfn`` replaces it.
    Raises :class:`SnapshotOperationError` when the update fails.
    """
    resolved = resolved_endpoints
    latest_path = f"{resolve_dest_path(sync, config)}/{LATEST_LINK}"
    target = f"{SNAPSHOTS_DIR}/{snapshot.name}"
    op = SnapshotOp.UPDATE_LATEST

    match destination_volume(sync, config):
        case LocalVolume():
            local_fs_op(
                op,
                latest_path,
                lambda: _replace_local_symlink(latest_path, target),
            )
        case RemoteVolume() as dst_vol:
            run_checked(
                op,
                latest_path,
                build_update_latest_args(target, latest_path),
                dst_vol,
                resolved,
                run=run,
            )


class CreateSnapshotFn(Protocol):
    """How a backend snapshots what a sync captures, run through *run*."""

    def __call__(
        self,
        sync: SyncConfig,
        config: Config,
        *,
        now: datetime,
        platform: str,
        resolved_endpoints: ResolvedEndpoints,
        run: VolumeCommandRunner = ...,
    ) -> str:
        """
        Snapshot :func:`content_path` into ``snapshots/``, and return its path.

        *now* names the snapshot and *platform* (``sys.platform``) decides the
        macOS-safe name form. Raises :class:`SnapshotOperationError` when the snapshot
        cannot be taken.
        """
        ...


class DeleteSnapshotFn(Protocol):
    """A backend's snapshot deletion, run through *run*."""

    def __call__(
        self,
        path: str,
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        run: VolumeCommandRunner = ...,
    ) -> None:
        """
        Delete the snapshot at *path* on *volume*.

        Raises :class:`SnapshotOperationError` when the deletion fails.
        """
        ...


def plan_prune(
    snapshots: list[Snapshot],
    latest: Snapshot | None,
    retention_rules: RetentionConfig,
) -> list[Snapshot]:
    """
    Return the snapshots that no rule of *retention_rules* keeps, oldest first.

    *snapshots* are sorted oldest first, as :func:`list_snapshots` returns them.
    Never selects *latest*, and neither counts nor selects the snapshots newer than
    it: those are left by failed syncs, possibly incomplete, and orphan cleanup
    removes them. Counted, each would cost a complete snapshot its place.
    """
    counted = [
        s for s in snapshots if latest is None or s.timestamp <= latest.timestamp
    ]
    kept = select_kept(counted, retention_rules)
    return [
        s
        for s in counted
        if s not in kept and (latest is None or s.name != latest.name)
    ]


def find_prunable_snapshots(
    sync: SyncConfig,
    config: Config,
    retention_rules: RetentionConfig,
    *,
    resolved_endpoints: ResolvedEndpoints,
    run: VolumeCommandRunner = run_on_volume,
) -> list[str]:
    """
    Return the paths of the snapshots that pruning by *retention_rules* deletes.

    Reads the snapshots and ``latest``, and changes nothing; :func:`plan_prune` picks
    them. Raises :class:`~nbkp.snapshotengine.errors.SnapshotOperationError` when the
    snapshots or ``latest`` cannot be read.
    """
    snapshots = list_snapshots(sync, config, resolved_endpoints, run=run)
    if len(snapshots) <= (retention_rules.last or 0):
        return []
    else:
        latest = read_latest_symlink(
            sync,
            config,
            resolved_endpoints=resolved_endpoints,
            run=run,
        )
        base = snapshots_dir(sync, config)
        return [
            f"{base}/{s.name}" for s in plan_prune(snapshots, latest, retention_rules)
        ]


def delete_snapshots(
    sync: SyncConfig,
    config: Config,
    paths: list[str],
    delete_snapshot: DeleteSnapshotFn,
    *,
    resolved_endpoints: ResolvedEndpoints,
    run: VolumeCommandRunner = run_on_volume,
) -> list[str]:
    """
    Delete the snapshots at *paths* of *sync*, in order, and return *paths*.

    Each is deleted with the backend's *delete_snapshot*. A failed deletion raises
    :class:`~nbkp.snapshotengine.errors.SnapshotPruneError`, which names the snapshots
    deleted before it.
    """
    dst_vol = destination_volume(sync, config)
    _delete_in_order(
        paths,
        lambda path: delete_snapshot(path, dst_vol, resolved_endpoints, run=run),
    )
    return paths


def prune_snapshots(
    sync: SyncConfig,
    config: Config,
    retention_rules: RetentionConfig,
    delete_snapshot: DeleteSnapshotFn,
    *,
    resolved_endpoints: ResolvedEndpoints,
    run: VolumeCommandRunner = run_on_volume,
) -> list[str]:
    """
    Delete the snapshots that *retention_rules* does not keep, and return their paths.

    :func:`find_prunable_snapshots` selects them, and :func:`delete_snapshots` deletes
    them with the backend's *delete_snapshot*.
    """
    paths = find_prunable_snapshots(
        sync,
        config,
        retention_rules,
        resolved_endpoints=resolved_endpoints,
        run=run,
    )
    return delete_snapshots(
        sync,
        config,
        paths,
        delete_snapshot,
        resolved_endpoints=resolved_endpoints,
        run=run,
    )


def _delete_in_order(paths: list[str], delete: Callable[[str], None]) -> None:
    """
    Delete *paths* in order.

    A failure raises :class:`SnapshotPruneError` with the paths already deleted.
    """
    for i, path in enumerate(paths):
        try:
            delete(path)
        except SnapshotOperationError as e:
            raise SnapshotPruneError(e, tuple(paths[:i])) from e
