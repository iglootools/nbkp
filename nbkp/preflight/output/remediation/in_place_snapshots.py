"""
Fixes for in-place snapshots, each with the other ways to go about it.

Here the user has a choice that a backup with ``snapshots`` does not leave: the folder
is often their own, so changing the engine, or doing without, can be better than
changing it.
"""

from dataclasses import dataclass

from rich.padding import Padding

from nbkp.config import (
    InPlaceSnapshotsEndpoint,
    InPlaceSnapshotSyncConfig,
    LocalVolume,
    RemoteVolume,
    SyncEndpoint,
)
from nbkp.config.output import endpoint_path
from nbkp.preflight.output.remediation.common import (
    FIX,
    STEP,
    Lines,
    TroubleshootContext,
    chown_lines,
    format_command,
    format_line,
    user_subvol_rm_fix,
    volume_command,
)
from nbkp.preflight.output.remediation.zfs import (
    zfs_allow_lines,
    zfs_create_lines,
    zfs_hide_lines,
)
from nbkp.preflight.status.endpoint import (
    DestinationEndpointErrorKind,
    DestinationEndpointStatus,
)
from nbkp.preflight.status.volume import VolumeCapabilities
from nbkp.preflight.suggestions import supported_in_place_engines


@dataclass(frozen=True)
class _Source:
    """The folder whose snapshots an endpoint holds."""

    name: str
    """Its sync endpoint."""
    vol: LocalVolume | RemoteVolume
    path: str
    capabilities: VolumeCapabilities | None
    other_filesystems: tuple[str, ...]


def not_set_up_fix(endpoint: SyncEndpoint, ctx: TroubleshootContext) -> Lines:
    """Return how to have nbkp make the place for the in-place snapshots."""
    vol = ctx.config.volumes[endpoint.volume]
    return [
        format_line(
            FIX,
            "The config asks for in-place snapshots of this folder, and ",
            endpoint_path(vol, endpoint.subdir),
            " is not ready for them. Until it is, the syncs that copy the folder do not"
            " run. Have nbkp prepare it:",
        ),
        format_command(
            ctx.invocation.command("syncs", "init", "-v", vol.slug, "--apply"),
            STEP,
        ),
    ]


def format_in_place_snapshots_fix(
    error: DestinationEndpointErrorKind,
    endpoint: InPlaceSnapshotsEndpoint,
    status: DestinationEndpointStatus | None,
    ctx: TroubleshootContext,
) -> Lines | None:
    """
    Return the fix for *error* on *endpoint*, which holds the in-place snapshots.

    ``None`` when the fix is the one of any destination.
    """
    source = _source_of(endpoint, status, ctx)
    match error:
        case DestinationEndpointErrorKind.IN_PLACE_SNAPSHOTS_NOT_SET_UP:
            return [*not_set_up_fix(endpoint, ctx), _without(source, "Or do")]
        case DestinationEndpointErrorKind.FOLDER_NOT_BTRFS_SUBVOLUME:
            return _subvolume_fix(source, ctx)
        case DestinationEndpointErrorKind.FOLDER_NOT_OWNED:
            return [
                format_line(
                    FIX,
                    "btrfs only lets the owner of ",
                    source.path,
                    " take a snapshot of it. Make it yours, which leaves what it holds"
                    " as it is:",
                ),
                *chown_lines(source.vol, source.path, ctx),
                _reflink_instead(),
                _without(source, "Or do"),
            ]
        case DestinationEndpointErrorKind.FOLDER_NOT_ZFS_DATASET:
            return _dataset_fix(source, ctx)
        case DestinationEndpointErrorKind.FOLDER_HOLDS_FILESYSTEMS:
            return _other_filesystems_fix(endpoint, source)
        case (
            DestinationEndpointErrorKind.VOL_NOT_BTRFS
            | DestinationEndpointErrorKind.VOL_NO_REFLINK_SUPPORT
        ):
            return _unsupported_filesystem_fix(source)
        case DestinationEndpointErrorKind.VOL_NOT_MOUNTED_USER_SUBVOL_RM:
            return [
                *user_subvol_rm_fix(source.vol, ctx),
                _reflink_instead(),
                _without(source, "Or do"),
            ]
        case DestinationEndpointErrorKind.ZFS_SNAPDIR_NOT_HIDDEN:
            return [
                format_line(
                    FIX,
                    "ZFS has to show the snapshots of ",
                    source.path,
                    ", but only to whoever knows where they are: a sync that writes the"
                    " folder would try to delete what it lists. Set its snapdir:",
                ),
                *zfs_hide_lines(source.vol, source.path, ctx),
                _without(source, "Or do"),
            ]
        case DestinationEndpointErrorKind.ZFS_PERMISSIONS_MISSING:
            return [
                format_line(
                    FIX,
                    "The user nbkp runs as may not snapshot the dataset at ",
                    source.path,
                    ", or not delete its snapshots. ZFS has no permission for snapshots"
                    " only: with destroy, that user could also destroy the dataset"
                    " itself. If that is fine, allow it to:",
                ),
                *zfs_allow_lines(source.vol, source.path, ctx),
                _without(source, "Or do"),
            ]
        case _:
            return None


def _source_of(
    endpoint: InPlaceSnapshotsEndpoint,
    status: DestinationEndpointStatus | None,
    ctx: TroubleshootContext,
) -> _Source:
    vol = ctx.config.volumes[endpoint.volume]
    name = next(
        (
            sync.source
            for sync in ctx.config.syncs.values()
            if isinstance(sync, InPlaceSnapshotSyncConfig)
            and sync.destination == endpoint.slug
        ),
        endpoint.slug,
    )
    probed = status.volume_status.diagnostics if status is not None else None
    diagnostics = status.diagnostics if status is not None else None
    capture = diagnostics.capture if diagnostics is not None else None
    return _Source(
        name=name,
        vol=vol,
        path=endpoint_path(vol, endpoint.captures),
        capabilities=probed.capabilities if probed is not None else None,
        other_filesystems=capture.other_filesystems if capture is not None else (),
    )


def _without(source: _Source, start: str) -> Padding:
    """Return the line that says how to back the folder up as it is."""
    return format_line(
        FIX,
        f"{start} without: set `in-place-snapshots: false` on the sync endpoint ",
        source.name,
        ". The syncs that copy the folder then read it while it may change.",
    )


def _reflink_instead() -> Padding:
    return format_line(
        FIX,
        "Or set `engine: reflink` in its `in-place-snapshots`. That works for any"
        " folder you can read whole, but it copies file after file: what changes"
        " meanwhile can be half in the snapshot.",
    )


def _subvolume_fix(source: _Source, ctx: TroubleshootContext) -> Lines:
    new, old = f"{source.path}.new", f"{source.path}.old"
    return [
        format_line(
            FIX,
            "btrfs only takes snapshots of subvolumes, and ",
            source.path,
            " is a plain folder. Make it a subvolume, while nothing uses it. The files"
            " are cloned, so they take no more space:",
        ),
        *(
            volume_command(command, source.vol, ctx, STEP)
            for command in (
                ["btrfs", "subvolume", "create", new],
                ["cp", "-a", "--reflink=always", f"{source.path}/.", f"{new}/"],
                ["mv", source.path, old],
                ["mv", new, source.path],
            )
        ),
        format_line(STEP, "Check that all is there, then delete ", old, "."),
        _reflink_instead(),
        _without(source, "Or do"),
    ]


def _dataset_fix(source: _Source, ctx: TroubleshootContext) -> Lines:
    engines = supported_in_place_engines(source.capabilities)
    if engines and "zfs" not in engines:
        return _unsupported_filesystem_fix(source)
    old = f"{source.path}.old"
    return [
        format_line(
            FIX,
            "ZFS takes snapshots of whole datasets, and none is mounted at ",
            source.path,
            ". If it has one, mount it: its pool may not be imported, or its"
            " encryption key not loaded.",
        ),
        format_line(
            FIX,
            "Otherwise, move the folder into a dataset of its own, while nothing uses"
            " it. That takes the space of a second copy until you delete the first:",
        ),
        volume_command(["mv", source.path, old], source.vol, ctx, STEP),
        *zfs_create_lines(source.vol, source.path, ctx, STEP),
        volume_command(
            ["cp", "-a", f"{old}/.", f"{source.path}/"],
            source.vol,
            ctx,
            STEP,
        ),
        format_line(STEP, "Check that all is there, then delete ", old, "."),
        _without(source, "Or do"),
    ]


def _other_filesystems_fix(
    endpoint: InPlaceSnapshotsEndpoint,
    source: _Source,
) -> Lines:
    btrfs = endpoint.snapshot_mode == "btrfs"
    return [
        format_line(
            FIX,
            "A snapshot holds one filesystem. These would be empty in it, and the next"
            " sync would delete them from the backup:",
        ),
        *(format_line(STEP, path) for path in source.other_filesystems),
        format_line(
            FIX,
            "Unmount them, or move them out of ",
            source.path,
            " when they are not to be backed up."
            " Rules in `filters` do not help, as the snapshot comes first.",
        ),
        format_line(
            FIX,
            "Or replace the sync endpoint with one for each folder that holds no other"
            " filesystem, each with its own sync.",
        ),
        *(
            [
                format_line(
                    FIX,
                    "Or, for btrfs subvolumes, set `engine: reflink` in its"
                    " `in-place-snapshots`: it copies what they hold too, but file"
                    " after file, so what changes meanwhile can be half in the"
                    " snapshot.",
                ),
            ]
            if btrfs
            else []
        ),
        _without(source, "Or do"),
    ]


_ENGINE_NEEDS = {
    "btrfs": "for a folder that is a subvolume of yours. Atomic",
    "zfs": "for a folder that is a ZFS dataset. Atomic",
    "reflink": "for any folder you can read. Not atomic",
}


def _unsupported_filesystem_fix(source: _Source) -> Lines:
    capabilities = source.capabilities
    filesystem = capabilities.filesystem_type if capabilities is not None else None
    engines = supported_in_place_engines(capabilities)
    on = format_line(
        FIX,
        "The filesystem of the folder is ",
        filesystem or "of another kind",
        ", where this engine takes no snapshots.",
    )
    if engines:
        return [
            on,
            format_line(FIX, "Set another `engine` in its `in-place-snapshots`:"),
            *(
                format_line(STEP, f"{engine}: {_ENGINE_NEEDS[engine]}")
                for engine in engines
            ),
            _without(source, "Or do"),
        ]
    return [
        on,
        format_line(
            FIX,
            "nbkp can take none there. It can on btrfs, ZFS, XFS with reflinks, and"
            " APFS on this Mac.",
        ),
        _without(source, "Do"),
        format_line(
            FIX,
            "To keep older versions all the same, set `snapshots` on the sync's"
            " destination.",
        ),
        format_line(
            FIX,
            "To also have some at hand on this volume, add a sync from the source to a"
            " folder beside it, with `engine: hard-link` in its `snapshots`. That"
            " takes the space of one full copy.",
        ),
        format_line(
            FIX,
            "Or move the data to a volume with one of these filesystems. An XFS one"
            " made without reflinks has to be made again.",
        ),
    ]
