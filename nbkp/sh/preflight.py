"""
Generated preflight checks, mirroring ``nbkp preflight``.

Each sync gets a ``<fn>_preflight`` shell function returning:

- ``0`` — active;
- ``INACTIVE`` (2) — an expected, transient condition (missing volume or
  endpoint sentinel, unreachable host), never a sentinel behind a directory
  the user cannot search, which is ``BROKEN``;
- ``DRY_RUN_PENDING`` (3) — the source snapshot will only exist once the
  upstream sync has really run (dry-run only); skipped without cascading;
- ``NO_TOOL`` (4) — rsync is missing or too old on a host: skipped and counted as a
  failure, while the other syncs run. A dry run whose source snapshot is pending
  returns before this check, so it does not report it;
- ``BROKEN`` (1) — any other infrastructure problem, which aborts the run.

Inactive checks come first so that an absent drive is reported as
inactive rather than as a cascade of infrastructure errors, matching the
layered model of ``nbkp preflight``.
"""

from nbkp.config import LocalVolume, RemoteVolume
from nbkp.fsprotocol import (
    DESTINATION_SENTINEL,
    LATEST_LINK,
    NEAREST_DIR_SEARCHABLE_SCRIPT,
    NO_HARDLINK_FILESYSTEMS,
    REFLINK_FILESYSTEMS,
    SNAPSHOTS_DIR,
    SOURCE_SENTINEL,
    STAGING_DIR,
    UNSEARCHABLE_EXIT,
    VOLUME_SENTINEL,
    XFS_REFLINK_DISABLED_SCRIPT,
    ZFS_PERMISSIONS_MISSING_SCRIPT,
    ZFS_SNAPSHOTS_TARGET,
)
from nbkp.sh.commands import (
    BROKEN,
    DRY_RUN_PENDING,
    INACTIVE,
    NO_TOOL,
    guard,
    output_of,
    vol_cmd,
    which_cmd,
)
from nbkp.sh.quoting import quote, shell_var
from nbkp.sh.spec import SyncSpec

# Tools the snapshot steps run on the destination host.
_BTRFS_TOOLS = ("btrfs", "stat", "findmnt", "readlink", "ls", "ln")
_HARD_LINK_TOOLS = ("stat", "readlink", "ls", "ln", "mkdir", "rm")
_REFLINK_TOOLS = (*_HARD_LINK_TOOLS, "cp")
_ZFS_TOOLS = ("zfs", "stat", "readlink", "ls", "ln")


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
        *_rsync_checks(spec.src_vol, "source", spec),
        *_rsync_checks(spec.dst_vol, "destination", spec),
        "return 0",
    ]
    return "\n".join(lines)


def _test(vol: LocalVolume | RemoteVolume, args: list[str], spec: SyncSpec) -> str:
    return vol_cmd(vol, ["test", *args], spec.resolved_endpoints)


def _sentinel_checks(spec: SyncSpec) -> list[str]:
    """
    Volume and endpoint sentinels: missing means inactive, unknown means broken.

    ``test -f`` fails alike for a missing sentinel and for one behind a
    directory the user cannot search; the second guard alone would skip the
    sync as inactive, so the first one tells them apart, as ``nbkp preflight``
    does. A failed ssh (255) passes the first guard, so an unreachable host
    stays inactive.
    """
    checks = [
        (spec.src_vol, f"{spec.src_vol_path}/{VOLUME_SENTINEL}", "source volume"),
        (spec.dst_vol, f"{spec.dst_vol_path}/{VOLUME_SENTINEL}", "destination volume"),
        (spec.src_vol, f"{spec.src_path}/{SOURCE_SENTINEL}", "source"),
        (spec.dst_vol, f"{spec.dst_path}/{DESTINATION_SENTINEL}", "destination"),
    ]
    return [
        line
        for vol, sentinel_path, role in checks
        for line in (
            guard(
                f"{_test(vol, ['-f', sentinel_path], spec)}"
                f" || {_nearest_dir_searchable(vol, sentinel_path, spec)}"
                f" || [ $? -ne {UNSEARCHABLE_EXIT} ]",
                f"cannot tell whether {role} sentinel {sentinel_path} exists:"
                " a directory on its path is not searchable",
                BROKEN,
            ),
            guard(
                _test(vol, ["-f", sentinel_path], spec),
                f"{role} sentinel {sentinel_path} not found (or host unreachable)",
                INACTIVE,
            ),
        )
    ]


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
        guard(which_cmd(vol, "rsync", resolved), f"rsync not found on {role}", NO_TOOL),
        guard(
            f"nbkp_rsync_version_ok {version}",
            f"rsync on {role} is too old or openrsync (GNU rsync 3.0+ required)",
            NO_TOOL,
        ),
    ]


def _tool_checks(tools: tuple[str, ...], spec: SyncSpec) -> list[str]:
    resolved = spec.resolved_endpoints
    return [
        guard(
            which_cmd(spec.dst_vol, tool, resolved),
            f"{tool} not found on destination",
            BROKEN,
        )
        for tool in tools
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
    match spec.dst_ep.snapshot_mode:
        case "btrfs":
            return [
                *_tool_checks(_BTRFS_TOOLS, spec),
                *_btrfs_checks(spec),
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
                *_tool_checks(_HARD_LINK_TOOLS, spec),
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
                *_tool_checks(_REFLINK_TOOLS, spec),
                *_reflink_support_checks(spec),
                *_staging_checks(spec),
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
                *_tool_checks(_ZFS_TOOLS, spec),
                *_staging_checks(spec),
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
    staging = spec.staging_dir
    fs_type = output_of(vol, ["stat", "-f", "-c", "%T", spec.dst_vol_path], resolved)
    options = output_of(
        vol,
        ["findmnt", "-T", spec.dst_vol_path, "-n", "-o", "OPTIONS"],
        resolved,
    )
    inode = output_of(vol, ["stat", "-c", "%i", staging], resolved)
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
        *_staging_checks(spec),
        # A btrfs subvolume root always has inode number 256.
        guard(
            f"[ {inode} = 256 ]",
            f"destination {STAGING_DIR}/ is not a btrfs subvolume ({staging})",
            BROKEN,
        ),
    ]


def _staging_checks(spec: SyncSpec) -> list[str]:
    staging = spec.staging_dir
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
    """Reject FAT/exFAT, and a filesystem whose type cannot be read (as in run)."""
    rejected = "|".join(NO_HARDLINK_FILESYSTEMS)
    return [
        *_filesystem_type_checks(spec),
        guard(
            f"! nbkp_matches \"$NBKP_DST_FS_TYPE\" '{rejected}'",
            f"destination volume {spec.dst_vol_path} does not support hard links",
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
    """Check the dataset at ``staging/`` and the link to its snapshots, as in run."""
    vol, resolved = spec.dst_vol, spec.resolved_endpoints
    staging = spec.staging_dir
    snapdir = output_of(vol, ["zfs", "list", "-H", "-o", "snapdir", staging], resolved)
    is_root = _test(vol, ["-d", f"{spec.dst_path}/{ZFS_SNAPSHOTS_TARGET}"], spec)
    permissions_missing = vol_cmd(
        vol,
        ["sh", "-c", ZFS_PERMISSIONS_MISSING_SCRIPT, "sh", staging],
        resolved,
    )
    link = output_of(vol, ["readlink", spec.snapshots_dir], resolved)
    return [
        f"NBKP_DST_SNAPDIR={snapdir}",
        guard(
            f'[ "$NBKP_DST_SNAPDIR" = disabled ] || {is_root}',
            f"destination {STAGING_DIR}/ is not a mounted ZFS dataset ({staging})",
            BROKEN,
        ),
        guard(
            '[ "$NBKP_DST_SNAPDIR" = hidden ]',
            f"snapdir of the ZFS dataset at {staging} is not hidden",
            BROKEN,
        ),
        guard(
            f"! {permissions_missing}",
            f"ZFS permissions missing on the dataset at {staging}",
            BROKEN,
        ),
        guard(
            f"[ {link} = {ZFS_SNAPSHOTS_TARGET} ]",
            f"destination {SNAPSHOTS_DIR} is not a symlink to {ZFS_SNAPSHOTS_TARGET}"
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
