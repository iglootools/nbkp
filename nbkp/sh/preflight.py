"""
Generated preflight checks, mirroring ``nbkp preflight``.

Each sync gets a ``<fn>_preflight`` shell function returning:

- ``0`` — active;
- ``INACTIVE`` (2) — an expected, transient condition (missing volume sentinel,
  unreachable host), never a sentinel behind a directory the user cannot search,
  which is ``BROKEN``;
- ``DRY_RUN_PENDING`` (3) — the source snapshot will only exist once the
  upstream sync has really run (dry-run only); skipped without cascading;
- ``BLOCKED`` (4) — something keeps this sync alone from running: a drive or a folder
  that is not the one of ``nbkp.lock``, a folder without its sentinel, or an rsync
  that is missing or too old on a host. It is skipped and counted as a failure, while
  the other syncs run. A dry run only warns of an id, and when its source snapshot is
  pending, it returns before the check of rsync;
- ``BROKEN`` (1) — any other infrastructure problem, which aborts the run.

Inactive checks come first so that an absent drive is reported as
inactive rather than as a cascade of infrastructure errors, matching the
layered model of ``nbkp preflight``.
"""

from dataclasses import dataclass
from uuid import UUID

from nbkp.config import (
    InPlaceSnapshotsEndpoint,
    LocalVolume,
    RemoteVolume,
    RsyncSyncConfig,
    SyncEndpoint,
)
from nbkp.fsprotocol import (
    COLON_REFUSING_FILESYSTEMS,
    DESTINATION_SENTINEL,
    LATEST_LINK,
    NEAREST_DIR_SEARCHABLE_SCRIPT,
    NO_HARDLINK_FILESYSTEMS,
    REFLINK_FILESYSTEMS,
    SNAPSHOT_NAMES_REFUSED_EXIT,
    SNAPSHOT_NAMES_REFUSED_SCRIPT,
    SNAPSHOTS_DIR,
    SOURCE_SENTINEL,
    STAGING_DIR,
    UNSEARCHABLE_EXIT,
    VOLUME_SENTINEL,
    XFS_REFLINK_DISABLED_SCRIPT,
    ZFS_PERMISSIONS_MISSING_SCRIPT,
    ZFS_SNAPSHOTS_SUBDIR,
)
from nbkp.lockfile import LOCK_FILE
from nbkp.sentinel import id_line
from nbkp.sh.commands import (
    BLOCKED,
    BROKEN,
    DRY_RUN_PENDING,
    INACTIVE,
    guard,
    guard_but_in_dry_run,
    output_of,
    vol_cmd,
    which_cmd,
)
from nbkp.sh.quoting import quote, shell_var
from nbkp.sh.spec import SyncSpec
from nbkp.snapshotengine.common import (
    build_other_filesystems_args,
    is_macos_local,
    zfs_snapshots_target,
)
from nbkp.snapshotengine.engines import engine_of


def build_preflight_block(spec: SyncSpec) -> str:
    """Body of the ``<fn>_preflight`` function (indent 0)."""
    lines = [
        *_sentinel_checks(spec),
        *_source_snapshot_checks(spec),
        *_destination_snapshot_checks(spec),
        guard(
            _test(spec.dst_vol, ["-w", spec.dst_path], spec),
            f"destination endpoint {spec.dst_path} not writable",
            BROKEN,
        ),
        # Last: a missing rsync skips this sync alone, so it must not hide an error
        # that aborts the run.
        *(
            [
                *_rsync_checks(spec.src_vol, "source", spec),
                *_rsync_checks(spec.dst_vol, "destination", spec),
            ]
            if isinstance(spec.sync, RsyncSyncConfig)
            else []
        ),
        "return 0",
    ]
    return "\n".join(lines)


def _test(vol: LocalVolume | RemoteVolume, args: list[str], spec: SyncSpec) -> str:
    return vol_cmd(vol, ["test", *args], spec.resolved_endpoints)


@dataclass(frozen=True)
class _Place:
    """A volume or a folder of a sync, whose sentinel says which one it is."""

    volume: LocalVolume | RemoteVolume
    sentinel: str
    role: str
    missing: int
    """What the preflight returns without the sentinel."""
    place_id: UUID | None


def _places(spec: SyncSpec) -> tuple[_Place, ...]:
    """Return the volumes first: without them, nothing is known of the folders."""
    known, source, destination = spec.places, spec.src_ep, spec.dst_ep
    return (
        _Place(
            spec.src_vol,
            f"{spec.src_vol_path}/{VOLUME_SENTINEL}",
            "source volume",
            INACTIVE,
            known.volume_id(source.volume),
        ),
        _Place(
            spec.dst_vol,
            f"{spec.dst_vol_path}/{VOLUME_SENTINEL}",
            "destination volume",
            INACTIVE,
            known.volume_id(destination.volume),
        ),
        _Place(
            spec.src_vol,
            f"{spec.src_path}/{SOURCE_SENTINEL}",
            "source",
            _without_sentinel(source),
            known.endpoint_id(source.slug),
        ),
        _Place(
            spec.dst_vol,
            f"{spec.dst_path}/{DESTINATION_SENTINEL}",
            "destination",
            _without_sentinel(destination),
            known.endpoint_id(destination.slug),
        ),
    )


def _sentinel_checks(spec: SyncSpec) -> list[str]:
    """
    Check that each place is there, and is the one that the lock had.

    ``test -f`` fails alike for a missing sentinel and for one behind a
    directory the user cannot search; the second guard alone would skip the
    sync as inactive, so the first one tells them apart, as ``nbkp preflight``
    does. A failed ssh (255) passes the first guard, so an unreachable host
    stays inactive.
    """
    return [
        *(line for place in _places(spec) for line in _place_checks(place, spec)),
        *(
            [
                guard_but_in_dry_run(
                    "false",
                    f"when this script was generated, {LOCK_FILE} had other sources"
                    f" for {spec.dst_path}: see nbkp lock, then generate it again",
                ),
            ]
            if spec.dst_ep.slug in spec.places.refused
            else []
        ),
    ]


def _place_checks(place: _Place, spec: SyncSpec) -> list[str]:
    vol, path, role = place.volume, place.sentinel, place.role
    return [
        guard(
            f"{_test(vol, ['-f', path], spec)}"
            f" || {_nearest_dir_searchable(vol, path, spec)}"
            f" || [ $? -ne {UNSEARCHABLE_EXIT} ]",
            f"cannot tell whether {role} sentinel {path} exists:"
            " a directory on its path is not searchable",
            BROKEN,
        ),
        guard(
            _test(vol, ["-f", path], spec),
            (
                f"in-place snapshots are not set up: {path} not found"
                if place.missing == BROKEN
                else f"{role} sentinel {path} not found (or host unreachable)"
            ),
            place.missing,
        ),
        _id_check(place, spec),
    ]


def _id_check(place: _Place, spec: SyncSpec) -> str:
    if place.place_id is None:
        return guard_but_in_dry_run(
            "false",
            f"when this script was generated, {LOCK_FILE} had no id for the"
            f" {place.role} of {place.sentinel}: run nbkp lock, then generate it again",
        )
    args = ["grep", "-Fqx", id_line(place.place_id), place.sentinel]
    return guard_but_in_dry_run(
        vol_cmd(place.volume, args, spec.resolved_endpoints),
        f"{place.sentinel} does not have the id that {LOCK_FILE} had for the"
        f" {place.role} when this script was generated: this may be another drive"
        " or folder",
    )


def _without_sentinel(endpoint: SyncEndpoint) -> int:
    """
    Return what a missing sentinel of *endpoint* means, once its volume is there.

    The drive is the right one, so the folder should be too: only its syncs stop. nbkp
    makes the place for the in-place snapshots, so without it the setup is unfinished.
    """
    return BROKEN if isinstance(endpoint, InPlaceSnapshotsEndpoint) else BLOCKED


def _nearest_dir_searchable(
    vol: LocalVolume | RemoteVolume,
    path: str,
    spec: SyncSpec,
) -> str:
    return vol_cmd(
        vol,
        ["sh", "-c", NEAREST_DIR_SEARCHABLE_SCRIPT, "sh", path],
        spec.resolved_endpoints,
    )


def _rsync_checks(
    vol: LocalVolume | RemoteVolume,
    role: str,
    spec: SyncSpec,
) -> list[str]:
    resolved = spec.resolved_endpoints
    version = output_of(vol, ["rsync", "--version"], resolved)
    return [
        guard(which_cmd(vol, "rsync", resolved), f"rsync not found on {role}", BLOCKED),
        guard(
            f"nbkp_rsync_version_ok {version}",
            f"rsync on {role} is too old or openrsync (GNU rsync 3.1+ required)",
            BLOCKED,
        ),
    ]


def _tool_checks(spec: SyncSpec) -> list[str]:
    """Check that the destination's host has what its snapshot engine runs."""
    engine = engine_of(spec.dst_ep.snapshot_mode)
    resolved = spec.resolved_endpoints
    return [
        guard(
            which_cmd(spec.dst_vol, tool, resolved),
            f"{tool} not found on destination",
            BROKEN,
        )
        for tool in (engine.programs if engine is not None else ())
    ]


def _latest_checks(
    vol: LocalVolume | RemoteVolume,
    path: str,
    role: str,
    var: str,
    spec: SyncSpec,
) -> list[str]:
    """
    Check that ``latest`` is a symlink to ``/dev/null`` or to a snapshot dir.

    As in ``nbkp run``'s preflight, a snapshot dir is ``snapshots/<timestamp>``.

    Leaves the raw target in ``$var`` for the caller's further checks.
    """
    latest = f"{path}/{LATEST_LINK}"
    target = output_of(vol, ["readlink", latest], spec.resolved_endpoints)
    return [
        guard(
            _test(vol, ["-L", latest], spec),
            f"{role} {LATEST_LINK} symlink not found ({latest})",
            BROKEN,
        ),
        f"{var}={target}",
        guard(
            f'[ "${var}" = /dev/null ] || {{ nbkp_is_snapshot_target "${var}"'
            f" {SNAPSHOTS_DIR} && {_test(vol, ['-d', f'{latest}/'], spec)}; }}",
            f"{role} {LATEST_LINK} symlink target is invalid ({latest})",
            BROKEN,
        ),
    ]


def _source_snapshot_checks(spec: SyncSpec) -> list[str]:
    """Check a snapshot-enabled source, read through its ``latest`` symlink."""
    if spec.src_ep.snapshot_mode == "none":
        return []
    else:
        snaps = f"{spec.src_path}/{SNAPSHOTS_DIR}"
        devnull = '[ "$NBKP_SRC_LATEST" != /dev/null ]'
        return [
            *_latest_checks(
                spec.src_vol,
                spec.src_path,
                "source",
                "NBKP_SRC_LATEST",
                spec,
            ),
            guard(
                _test(spec.src_vol, ["-d", snaps], spec),
                f"source {SNAPSHOTS_DIR}/ not found ({snaps})",
                BROKEN,
            ),
            # latest -> /dev/null is only acceptable when an upstream sync
            # will populate it (and in a dry-run, it will not).
            guard(
                f'{devnull} || [ "$NBKP_DRY_RUN" = false ]',
                "source snapshot not yet available (dry-run; upstream has not run)",
                DRY_RUN_PENDING,
            )
            if spec.has_upstream
            else guard(
                devnull,
                f"source {LATEST_LINK} -> /dev/null with no upstream sync",
                BROKEN,
            ),
        ]


def _destination_snapshot_checks(spec: SyncSpec) -> list[str]:
    captured = [
        *_staging_checks(spec),
        *_other_filesystems_checks(spec),
    ]
    match spec.dst_ep.snapshot_mode:
        case "btrfs":
            return [
                *_tool_checks(spec),
                *_btrfs_checks(spec),
                *captured,
                *_btrfs_captured_checks(spec),
                *_snapshot_dir_checks(spec),
                *_latest_checks(
                    spec.dst_vol,
                    spec.dst_path,
                    "destination",
                    "NBKP_DST_LATEST",
                    spec,
                ),
                _latest_readonly_warning(spec),
            ]
        case "hard-link":
            return [
                *_tool_checks(spec),
                *_hardlink_support_checks(spec),
                *_snapshot_dir_checks(spec),
                *_latest_checks(
                    spec.dst_vol,
                    spec.dst_path,
                    "destination",
                    "NBKP_DST_LATEST",
                    spec,
                ),
            ]
        case "reflink":
            return [
                *_tool_checks(spec),
                *_reflink_support_checks(spec),
                *captured,
                *_snapshot_dir_checks(spec),
                *_latest_checks(
                    spec.dst_vol,
                    spec.dst_path,
                    "destination",
                    "NBKP_DST_LATEST",
                    spec,
                ),
            ]
        case "zfs":
            return [
                *_tool_checks(spec),
                *captured,
                *_zfs_checks(spec),
                *_latest_checks(
                    spec.dst_vol,
                    spec.dst_path,
                    "destination",
                    "NBKP_DST_LATEST",
                    spec,
                ),
            ]
        case "none":
            return []


def _btrfs_checks(spec: SyncSpec) -> list[str]:
    vol, resolved = spec.dst_vol, spec.resolved_endpoints
    fs_type = output_of(vol, ["stat", "-f", "-c", "%T", spec.dst_vol_path], resolved)
    options = output_of(
        vol,
        ["findmnt", "-T", spec.dst_vol_path, "-n", "-o", "OPTIONS"],
        resolved,
    )
    return [
        guard(
            f"[ {fs_type} = btrfs ]",
            f"destination volume {spec.dst_vol_path} not on btrfs filesystem",
            BROKEN,
        ),
        guard(
            f"nbkp_contains {options} user_subvol_rm_allowed",
            f"destination volume {spec.dst_vol_path} not mounted with"
            " user_subvol_rm_allowed",
            BROKEN,
        ),
    ]


def _captured_name(spec: SyncSpec) -> str:
    return f"destination {STAGING_DIR}/" if spec.dst_ep.has_staging else "the source"


def _btrfs_captured_checks(spec: SyncSpec) -> list[str]:
    captured = spec.captured_dir
    inode = output_of(
        spec.dst_vol,
        ["stat", "-c", "%i", captured],
        spec.resolved_endpoints,
    )
    return [
        # A btrfs subvolume root always has inode number 256.
        guard(
            f"[ {inode} = 256 ]",
            f"{_captured_name(spec)} is not a btrfs subvolume ({captured})",
            BROKEN,
        ),
        *(
            [
                guard(
                    _test(spec.dst_vol, ["-O", captured], spec),
                    f"the folder belongs to another user ({captured})",
                    BROKEN,
                ),
            ]
            if not spec.dst_ep.has_staging
            else []
        ),
    ]


def _other_filesystems_checks(spec: SyncSpec) -> list[str]:
    """Refuse a source with other filesystems in it, which its snapshot would lack."""
    endpoint = spec.dst_ep
    if not isinstance(endpoint, InPlaceSnapshotsEndpoint):
        return []
    found = output_of(
        spec.dst_vol,
        build_other_filesystems_args(endpoint, spec.captured_dir),
        spec.resolved_endpoints,
    )
    return [
        guard(
            f"[ -z {found} ]",
            "the folder holds other filesystems, which a snapshot leaves empty"
            f" ({spec.captured_dir})",
            BROKEN,
        ),
    ]


def _staging_checks(spec: SyncSpec) -> list[str]:
    if not spec.dst_ep.has_staging:
        return []
    staging = spec.captured_dir
    return [
        guard(
            _test(spec.dst_vol, ["-d", staging], spec),
            f"destination {STAGING_DIR}/ directory not found ({staging})",
            BROKEN,
        ),
        guard(
            _test(spec.dst_vol, ["-w", staging], spec),
            f"destination {STAGING_DIR}/ directory not writable ({staging})",
            BROKEN,
        ),
    ]


def _latest_readonly_warning(spec: SyncSpec) -> str:
    """
    Warn when the snapshot ``latest`` points to has lost its read-only flag.

    Without failing, as ``nbkp preflight`` does.
    """
    snapshot = f"{spec.dst_path}/{shell_var('NBKP_DST_LATEST')}"
    ro = output_of(
        spec.dst_vol,
        ["btrfs", "property", "get", snapshot, "ro"],
        spec.resolved_endpoints,
    )
    message = quote(
        f"WARN: the snapshot {LATEST_LINK} points to is not read-only ({snapshot})",
    )
    return (
        f'if [ "$NBKP_DST_LATEST" != /dev/null ] && [ {ro} = ro=false ]; then'
        f" nbkp_log {message}; fi"
    )


def _filesystem_type_checks(spec: SyncSpec) -> list[str]:
    """
    Read the filesystem type into ``$NBKP_DST_FS_TYPE``, which must be known.

    BSD ``stat`` cannot print the type, so a local volume under macOS reads it
    with ``nbkp_macos_fs_type`` (``df`` and ``mount``), as run's preflight does.
    """
    fs_type = (
        f'"$(nbkp_macos_fs_type {quote(spec.dst_vol_path)})"'
        if isinstance(spec.dst_vol, LocalVolume) and spec.platform == "darwin"
        else output_of(
            spec.dst_vol,
            ["stat", "-f", "-c", "%T", spec.dst_vol_path],
            spec.resolved_endpoints,
        )
    )
    return [
        f"NBKP_DST_FS_TYPE={fs_type}",
        guard(
            '[ -n "$NBKP_DST_FS_TYPE" ]',
            "could not determine the filesystem type of destination volume"
            f" {spec.dst_vol_path}",
            BROKEN,
        ),
    ]


def _hardlink_support_checks(spec: SyncSpec) -> list[str]:
    """Reject what cannot hold hard-link snapshots, or their names (as in run)."""
    rejected = "|".join(NO_HARDLINK_FILESYSTEMS)
    return [
        *_filesystem_type_checks(spec),
        guard(
            f"! nbkp_matches \"$NBKP_DST_FS_TYPE\" '{rejected}'",
            f"destination volume {spec.dst_vol_path} does not support hard links",
            BROKEN,
        ),
        *_snapshot_names_checks(spec),
    ]


def _snapshot_names_checks(spec: SyncSpec) -> list[str]:
    """Reject a filesystem that refuses colons, which the names have but on macOS."""
    if is_macos_local(spec.dst_vol, spec.platform):
        return []
    unsure = "|".join(COLON_REFUSING_FILESYSTEMS)
    probe = vol_cmd(
        spec.dst_vol,
        ["sh", "-c", SNAPSHOT_NAMES_REFUSED_SCRIPT, "sh", spec.dst_path],
        spec.resolved_endpoints,
    )
    return [
        guard(
            f"! nbkp_matches \"$NBKP_DST_FS_TYPE\" '{unsure}'"
            f" || {{ {probe}; [ $? -ne {SNAPSHOT_NAMES_REFUSED_EXIT} ]; }}",
            f"destination {spec.dst_path} refuses the colons in the names of snapshots",
            BROKEN,
        ),
    ]


def _reflink_support_checks(spec: SyncSpec) -> list[str]:
    """Reject a filesystem that cannot clone files, as ``nbkp preflight`` does."""
    accepted = "|".join(REFLINK_FILESYSTEMS)
    xfs_disabled = vol_cmd(
        spec.dst_vol,
        ["sh", "-c", XFS_REFLINK_DISABLED_SCRIPT, "sh", spec.dst_vol_path],
        spec.resolved_endpoints,
    )
    message = f"destination volume {spec.dst_vol_path} does not support reflinks"
    return [
        *_filesystem_type_checks(spec),
        guard(
            f"nbkp_matches \"$NBKP_DST_FS_TYPE\" '{accepted}'",
            message,
            BROKEN,
        ),
        guard(
            f'[ "$NBKP_DST_FS_TYPE" != xfs ] || ! {xfs_disabled}',
            f"{message}: it was formatted without them",
            BROKEN,
        ),
    ]


def _zfs_checks(spec: SyncSpec) -> list[str]:
    """Check the dataset to capture and the link to its snapshots, as in run."""
    vol, resolved = spec.dst_vol, spec.resolved_endpoints
    captured, target = spec.captured_dir, zfs_snapshots_target(spec.dst_ep)
    snapdir = output_of(vol, ["zfs", "list", "-H", "-o", "snapdir", captured], resolved)
    is_root = _test(vol, ["-d", f"{captured}/{ZFS_SNAPSHOTS_SUBDIR}"], spec)
    permissions_missing = vol_cmd(
        vol,
        ["sh", "-c", ZFS_PERMISSIONS_MISSING_SCRIPT, "sh", captured],
        resolved,
    )
    link = output_of(vol, ["readlink", spec.snapshots_dir], resolved)
    return [
        f"NBKP_DST_SNAPDIR={snapdir}",
        guard(
            f'[ "$NBKP_DST_SNAPDIR" = disabled ] || {is_root}',
            f"{_captured_name(spec)} is not a mounted ZFS dataset ({captured})",
            BROKEN,
        ),
        guard(
            '[ "$NBKP_DST_SNAPDIR" = hidden ]'
            if spec.dst_ep.captures_written_folder
            else '[ "$NBKP_DST_SNAPDIR" != disabled ]',
            f"snapdir of the ZFS dataset at {captured} is not hidden",
            BROKEN,
        ),
        guard(
            f"! {permissions_missing}",
            f"ZFS permissions missing on the dataset at {captured}",
            BROKEN,
        ),
        guard(
            f"[ {link} = {target} ]",
            f"destination {SNAPSHOTS_DIR} is not a symlink to {target}"
            f" ({spec.snapshots_dir})",
            BROKEN,
        ),
    ]


def _snapshot_dir_checks(spec: SyncSpec) -> list[str]:
    snaps = spec.snapshots_dir
    return [
        guard(
            _test(spec.dst_vol, ["-d", snaps], spec),
            f"destination {SNAPSHOTS_DIR}/ directory not found ({snaps})",
            BROKEN,
        ),
        guard(
            _test(spec.dst_vol, ["-w", snaps], spec),
            f"destination {SNAPSHOTS_DIR}/ directory not writable ({snaps})",
            BROKEN,
        ),
    ]
