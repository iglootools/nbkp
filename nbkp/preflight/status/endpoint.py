"""
Layer 3 — Sync endpoints (source and destination).

Endpoint sentinel, directories, symlinks, writability, and the
capability-gated errors whose requirement comes from the endpoint config.
"""

import enum

from pydantic import BaseModel, ConfigDict, computed_field

from nbkp.config import InPlaceSnapshotsEndpoint, SyncEndpoint, SyncEndpointSlug
from nbkp.fsprotocol import DEVNULL_TARGET, Snapshot
from nbkp.preflight.status.ssh import HostToolCapabilities
from nbkp.preflight.status.volume import VolumeCapabilities, VolumeStatus


class SourceEndpointErrorKind(enum.StrEnum):
    """Why a source endpoint cannot be read from."""

    SENTINEL_NOT_FOUND = enum.auto()
    # The sentinel may exist behind a directory nbkp cannot search.
    SENTINEL_UNREADABLE = enum.auto()
    # It has no id, or not the one that the lock has for it.
    ID_CONFLICT = enum.auto()
    SNAPSHOTS_DIR_NOT_FOUND = enum.auto()
    LATEST_SYMLINK_NOT_FOUND = enum.auto()
    LATEST_SYMLINK_INVALID = enum.auto()
    LATEST_SYMLINK_UNREADABLE = enum.auto()
    # The place for the in-place snapshots, which nbkp makes itself. The drive is
    # there, so leaving out the syncs that read them would leave out backups.
    IN_PLACE_SNAPSHOTS_NOT_SET_UP = enum.auto()

    # Cascade — lower layer inactive
    VOLUME_INACTIVE = enum.auto()


INACTIVE_SRC_ENDPOINT_ERRORS: frozenset[SourceEndpointErrorKind] = frozenset(
    {SourceEndpointErrorKind.VOLUME_INACTIVE},
)

OWN_NEEDS_SRC_ENDPOINT_ERRORS: frozenset[SourceEndpointErrorKind] = frozenset(
    {
        # Its volume is there, and the right one, so this is no drive that is away.
        SourceEndpointErrorKind.SENTINEL_NOT_FOUND,
        SourceEndpointErrorKind.ID_CONFLICT,
    },
)
"""What only stops the syncs that read the endpoint: the others still run."""


class DestinationEndpointErrorKind(enum.StrEnum):
    """
    Errors of a destination endpoint, capability-gated ones included.

    Capability-gated errors are probed at the volume or host level but become errors
    because the endpoint config requires a capability the volume doesn't have.
    Troubleshoot offers dual remediation: fix the volume (e.g. create btrfs filesystem)
    or change the endpoint config (e.g. switch to hard-link snapshots).
    """

    SENTINEL_NOT_FOUND = enum.auto()
    # The sentinel may exist behind a directory nbkp cannot search.
    SENTINEL_UNREADABLE = enum.auto()
    # It has no id, or not the one that the lock has for it.
    ID_CONFLICT = enum.auto()
    # It is the copy of something else, and its syncs would replace that.
    SOURCE_CONFLICT = enum.auto()
    NOT_WRITABLE = enum.auto()
    SNAPSHOTS_DIR_NOT_FOUND = enum.auto()
    SNAPSHOTS_DIR_NOT_WRITABLE = enum.auto()
    LATEST_SYMLINK_NOT_FOUND = enum.auto()
    LATEST_SYMLINK_INVALID = enum.auto()
    LATEST_SYMLINK_UNREADABLE = enum.auto()
    STAGING_NOT_FOUND = enum.auto()
    STAGING_NOT_BTRFS_SUBVOLUME = enum.auto()
    STAGING_NOT_WRITABLE = enum.auto()
    STAGING_NOT_ZFS_DATASET = enum.auto()
    ZFS_SNAPDIR_NOT_HIDDEN = enum.auto()
    ZFS_PERMISSIONS_MISSING = enum.auto()
    SNAPSHOTS_NOT_ZFS_LINK = enum.auto()

    # Snapshots of a source: their place, then what they need of the source itself.
    IN_PLACE_SNAPSHOTS_NOT_SET_UP = enum.auto()
    FOLDER_NOT_BTRFS_SUBVOLUME = enum.auto()
    FOLDER_NOT_OWNED = enum.auto()
    FOLDER_NOT_ZFS_DATASET = enum.auto()
    # They would be empty in the snapshot, and then deleted from the backups.
    FOLDER_HOLDS_FILESYSTEMS = enum.auto()

    # Capability-gated: probed at volume level, error because endpoint config
    # requires the capability.
    VOL_NOT_BTRFS = enum.auto()
    VOL_FS_TYPE_UNKNOWN = enum.auto()
    VOL_NOT_MOUNTED_USER_SUBVOL_RM = enum.auto()
    VOL_NO_HARDLINK_SUPPORT = enum.auto()
    VOL_REFUSES_SNAPSHOT_NAMES = enum.auto()
    VOL_NO_REFLINK_SUPPORT = enum.auto()

    # Cascade — lower layer inactive
    VOLUME_INACTIVE = enum.auto()


INACTIVE_DST_ENDPOINT_ERRORS: frozenset[DestinationEndpointErrorKind] = frozenset(
    {DestinationEndpointErrorKind.VOLUME_INACTIVE},
)

OWN_NEEDS_DST_ENDPOINT_ERRORS: frozenset[DestinationEndpointErrorKind] = frozenset(
    {
        # Its volume is there, and the right one, so this is no drive that is away.
        DestinationEndpointErrorKind.SENTINEL_NOT_FOUND,
        DestinationEndpointErrorKind.ID_CONFLICT,
        DestinationEndpointErrorKind.SOURCE_CONFLICT,
    },
)
"""What only stops the syncs that write to the endpoint: the others still run."""


class DestinationEndpointWarningKind(enum.StrEnum):
    """
    Endpoint findings worth fixing that do not make the endpoint inactive.

    Kept apart from ``DestinationEndpointErrorKind`` so they never reach
    ``active`` or the strictness policy: ``check`` and ``troubleshoot``
    display them, and the sync still runs.
    """

    # The snapshot ``latest`` points to has lost its btrfs read-only flag
    # (a delete that failed after clearing it, or a manual change), so it
    # can be modified.
    LATEST_SNAPSHOT_WRITABLE = enum.auto()
    # rsync then takes every file as changed, and each hard-link snapshot copies them
    # all. NTFS and SMB mounts may be like this, and Windows drives in WSL2 are.
    PERMISSIONS_NOT_KEPT = enum.auto()
    # The same, where the host has an engine that is sure of it: rsync runs with
    # --no-perms, and the snapshots share their files.
    PERMISSIONS_IGNORED = enum.auto()


class LatestSymlinkState(BaseModel):
    """
    The raw ``latest`` readlink result, and whether its target directory exists.

    It does not interpret what constitutes an error.
    """

    model_config = ConfigDict(frozen=True)

    exists: bool
    raw_target: str | None = None
    """Raw readlink value.  ``/dev/null``, a relative path, or ``None``
    when the symlink is absent or unreadable (see ``unreadable``)."""
    target_valid: bool | None = None
    """Whether the target is an existing directory named like a snapshot.
    ``None`` when there is no symlink or target is ``/dev/null``."""
    snapshot: Snapshot | None = None
    """``None`` when target is ``/dev/null``, invalid, or absent."""
    unreadable: str | None = None
    """Why an existing symlink's target could not be read, or ``None`` when it
    was read (or there is no symlink).  Unreadable is never "absent": the
    symlink is there, so ``exists`` stays ``True``."""


class StagingDiagnostics(BaseModel):
    """
    The state of ``staging/``, which a sync writes into before it is snapshotted.

    Present only when the endpoint's snapshot engine has one, the filesystem supports
    that engine, and ``stat`` is available on the host.
    """

    model_config = ConfigDict(frozen=True)

    exists: bool
    is_subvolume: bool | None = None
    """Whether ``staging/`` is a btrfs subvolume (inode 256).
    ``False`` when staging does not exist, and ``None`` when the engine does not
    need a subvolume."""
    writable: bool | None = None
    """``None`` when staging does not exist."""


class SourceCaptureDiagnostics(BaseModel):
    """
    What the in-place snapshots need of that source, which they capture as it is.

    Present only when the endpoint holds the in-place snapshots, on a filesystem that
    supports their engine.
    """

    model_config = ConfigDict(frozen=True)

    exists: bool
    is_subvolume: bool | None = None
    """Whether it is a btrfs subvolume. ``None`` when the engine needs none."""
    owned: bool | None = None
    """Whether the user nbkp runs as owns it. ``None`` when that does not matter."""
    other_filesystems: tuple[str, ...] = ()
    """The paths in it that a snapshot would leave empty."""


class ZfsDiagnostics(BaseModel):
    """
    What ZFS snapshots need of the dataset they capture.

    Present only when the endpoint has ZFS snapshots, what they capture exists (such as
    ``staging/``), and the host has the ``zfs`` tool.
    """

    model_config = ConfigDict(frozen=True)

    dataset: str | None = None
    """The dataset that holds what is captured; ``None`` when it is not on ZFS."""
    snapdir: str | None = None
    """That dataset's ``snapdir`` property: whether ``.zfs/`` is ``hidden``,
    ``visible`` or ``disabled``."""
    is_dataset_root: bool = False
    """Whether what is captured holds ``.zfs/snapshot/``, which only the directory a
    dataset is mounted at has. Always ``False`` when ``snapdir`` is ``disabled``."""
    permissions_missing: bool = False
    """Whether the user is known to lack a permission nbkp needs on the dataset."""


class SnapshotDirsDiagnostics(BaseModel):
    """
    Snapshot directory diagnostics, whichever engine takes the snapshots.

    Present only when the endpoint has any snapshot mode enabled.
    """

    model_config = ConfigDict(frozen=True)

    exists: bool
    writable: bool | None = None
    """``None`` when snapshots dir does not exist, and with ZFS snapshots, which
    nothing writes to."""
    links_to_zfs: bool | None = None
    """Whether it is a symlink to where ZFS shows the snapshots of the dataset.
    ``None`` when the endpoint has another snapshot engine."""


class SourceEndpointDiagnostics(BaseModel):
    """
    Observed state of a source sync endpoint.

    Pure diagnostics — no interpretation of what constitutes an error.
    ``SourceEndpointStatus.from_diagnostics`` translates these into
    ``SourceEndpointErrorKind`` values.
    """

    model_config = ConfigDict(frozen=True)

    endpoint_slug: SyncEndpointSlug
    sentinel_exists: bool
    sentinel_unreadable: str | None = None
    """Why the probe could not tell whether the sentinel exists (a directory on
    its path is not searchable), or ``None`` when it could. When set, nothing
    else was probed: every other field keeps its default."""
    snapshot_dirs: SnapshotDirsDiagnostics | None = None
    latest: LatestSymlinkState | None = None


class DestinationEndpointDiagnostics(BaseModel):
    """
    Observed state of a destination sync endpoint.

    Pure diagnostics — no interpretation of what constitutes an error.
    ``DestinationEndpointStatus.from_diagnostics`` translates these into
    ``DestinationEndpointErrorKind`` values.
    """

    model_config = ConfigDict(frozen=True)

    endpoint_slug: SyncEndpointSlug
    sentinel_exists: bool
    sentinel_unreadable: str | None = None
    """Why the probe could not tell whether the sentinel exists (a directory on
    its path is not searchable), or ``None`` when it could. When set, nothing
    else was probed: every other field keeps its default."""
    endpoint_writable: bool
    staging: StagingDiagnostics | None = None
    capture: SourceCaptureDiagnostics | None = None
    zfs: ZfsDiagnostics | None = None
    snapshot_dirs: SnapshotDirsDiagnostics | None = None
    latest: LatestSymlinkState | None = None
    latest_snapshot_readonly: bool | None = None
    """Whether the btrfs snapshot ``latest`` points to is read-only.  ``None``
    when not probed (no btrfs snapshots, no valid ``latest``, no ``btrfs``
    tool, not on btrfs) or when the probe failed."""
    sentinel_executable: bool | None = None
    """Whether the sentinel can be executed, as every file can on a filesystem that
    keeps no permissions: nothing else makes it so.  ``None`` when not probed (no
    hard-link snapshots, or their sync does not compare permissions)."""
    permissions_ignored: bool = False
    """Whether the sync that fills it runs with ``--no-perms``, as its host is
    sure that the filesystem keeps no permissions."""
    snapshot_names_refused: bool | None = None
    """Whether a directory named like a snapshot cannot be created.  ``None`` when not
    tried (no hard-link snapshots, a filesystem known to take the names, or a
    directory that is not ready to be written to)."""


class SourceEndpointStatus(BaseModel):
    """A source endpoint's diagnostics and the errors they mean."""

    model_config = ConfigDict(frozen=True)

    endpoint_slug: SyncEndpointSlug
    volume_status: VolumeStatus
    diagnostics: SourceEndpointDiagnostics | None
    """``None`` when the volume is inactive."""
    errors: list[SourceEndpointErrorKind]

    @computed_field
    @property
    def active(self) -> bool:
        """Return whether the source endpoint has no errors."""
        return not self.errors

    @staticmethod
    def from_diagnostics(
        endpoint: SyncEndpoint,
        volume_status: VolumeStatus,
        diagnostics: SourceEndpointDiagnostics | None,
    ) -> SourceEndpointStatus:
        """
        Build the status from the diagnostics and the volume's status.

        An inactive volume gives only ``VOLUME_INACTIVE``; the snapshot errors apply
        only when the endpoint has snapshots.
        """
        return SourceEndpointStatus(
            endpoint_slug=endpoint.slug,
            volume_status=volume_status,
            diagnostics=diagnostics,
            errors=(
                [SourceEndpointErrorKind.VOLUME_INACTIVE]
                if not volume_status.active
                else _source_endpoint_errors(diagnostics, endpoint)
                if diagnostics is not None
                else []
            ),
        )


class DestinationEndpointStatus(BaseModel):
    """A destination endpoint's diagnostics, and the errors and warnings they mean."""

    model_config = ConfigDict(frozen=True)

    endpoint_slug: SyncEndpointSlug
    volume_status: VolumeStatus
    diagnostics: DestinationEndpointDiagnostics | None
    """``None`` when the volume is inactive."""
    errors: list[DestinationEndpointErrorKind]
    warnings: list[DestinationEndpointWarningKind] = []
    """Non-fatal findings; never affect ``active``."""

    @computed_field
    @property
    def active(self) -> bool:
        """Return whether the destination endpoint has no errors."""
        return not self.errors

    @staticmethod
    def from_diagnostics(
        endpoint: SyncEndpoint,
        volume_status: VolumeStatus,
        diagnostics: DestinationEndpointDiagnostics | None,
    ) -> DestinationEndpointStatus:
        """
        Build the status from the diagnostics and the layers below.

        Capability-gated errors need the host tools and volume capabilities probed at
        the lower layers.
        """
        vol_caps = (
            volume_status.diagnostics.capabilities
            if volume_status.diagnostics is not None
            else None
        )
        return DestinationEndpointStatus(
            endpoint_slug=endpoint.slug,
            volume_status=volume_status,
            diagnostics=diagnostics,
            errors=(
                [DestinationEndpointErrorKind.VOLUME_INACTIVE]
                if not volume_status.active
                else _destination_endpoint_errors(
                    diagnostics,
                    vol_caps,
                    volume_status.ssh_endpoint_status.diagnostics.host_tools,
                    endpoint,
                )
                if diagnostics is not None
                else []
            ),
            warnings=(
                _destination_endpoint_warnings(diagnostics)
                if volume_status.active and diagnostics is not None
                else []
            ),
        )


def _destination_endpoint_warnings(
    diagnostics: DestinationEndpointDiagnostics,
) -> list[DestinationEndpointWarningKind]:
    return [
        *(
            [DestinationEndpointWarningKind.LATEST_SNAPSHOT_WRITABLE]
            if diagnostics.latest_snapshot_readonly is False
            else []
        ),
        *(
            [
                DestinationEndpointWarningKind.PERMISSIONS_IGNORED
                if diagnostics.permissions_ignored
                else DestinationEndpointWarningKind.PERMISSIONS_NOT_KEPT,
            ]
            if diagnostics.sentinel_executable is True
            else []
        ),
    ]


def _source_endpoint_errors(
    diag: SourceEndpointDiagnostics,
    endpoint: SyncEndpoint,
) -> list[SourceEndpointErrorKind]:
    return (
        [SourceEndpointErrorKind.SENTINEL_UNREADABLE]
        if diag.sentinel_unreadable is not None
        else _observed_source_endpoint_errors(diag, endpoint)
    )


def _observed_source_endpoint_errors(
    diag: SourceEndpointDiagnostics,
    endpoint: SyncEndpoint,
) -> list[SourceEndpointErrorKind]:
    if isinstance(endpoint, InPlaceSnapshotsEndpoint) and not diag.sentinel_exists:
        # What else is missing there comes from the same cause.
        return [SourceEndpointErrorKind.IN_PLACE_SNAPSHOTS_NOT_SET_UP]
    return [
        *(
            [SourceEndpointErrorKind.SENTINEL_NOT_FOUND]
            if not diag.sentinel_exists
            else []
        ),
        *(
            [
                *(
                    [SourceEndpointErrorKind.SNAPSHOTS_DIR_NOT_FOUND]
                    if diag.snapshot_dirs is not None and not diag.snapshot_dirs.exists
                    else []
                ),
                *_source_latest_ep_errors(diag),
            ]
            if endpoint.snapshot_mode != "none"
            else []
        ),
    ]


def _source_latest_ep_errors(
    diag: SourceEndpointDiagnostics,
) -> list[SourceEndpointErrorKind]:
    """
    Return the structural errors of a source endpoint's ``latest``.

    Only structural validity is checked here. The ``/dev/null`` interpretation requires
    sync-level context (upstream sync check) and stays at Layer 4.
    """
    latest = diag.latest
    if latest is None or not latest.exists:
        return [SourceEndpointErrorKind.LATEST_SYMLINK_NOT_FOUND]
    elif latest.unreadable is not None:
        return [SourceEndpointErrorKind.LATEST_SYMLINK_UNREADABLE]
    elif latest.raw_target == DEVNULL_TARGET:
        # /dev/null is structurally valid — interpretation deferred to sync
        return []
    elif latest.target_valid is False:
        return [SourceEndpointErrorKind.LATEST_SYMLINK_INVALID]
    else:
        return []


def _destination_endpoint_errors(
    diag: DestinationEndpointDiagnostics,
    caps: VolumeCapabilities | None,
    host_tools: HostToolCapabilities | None,
    endpoint: SyncEndpoint,
) -> list[DestinationEndpointErrorKind]:
    """
    Return a destination endpoint's errors.

    ``NOT_WRITABLE`` is only emitted when the endpoint directory is known to exist,
    approximated via ``sentinel_exists`` (the sentinel lives inside the endpoint dir, so
    its presence proves the dir exists). When the sentinel is missing we suppress
    NOT_WRITABLE because the ``test -w`` probe also fails on non-existent paths, and the
    SENTINEL_NOT_FOUND fix already covers the "create the dir" case. A sentinel
    nobody can tell the presence of gives ``SENTINEL_UNREADABLE`` alone, since
    nothing else was probed.
    """
    return (
        [DestinationEndpointErrorKind.SENTINEL_UNREADABLE]
        if diag.sentinel_unreadable is not None
        else _in_place_snapshots_errors(
            diag,
            _observed_destination_endpoint_errors(diag, caps, host_tools, endpoint),
        )
        if isinstance(endpoint, InPlaceSnapshotsEndpoint)
        else _observed_destination_endpoint_errors(diag, caps, host_tools, endpoint)
    )


# What comes with the place for the in-place snapshots, once nbkp has made it.
_SNAPSHOTS_LAYOUT_ERRORS: frozenset[DestinationEndpointErrorKind] = frozenset(
    {
        DestinationEndpointErrorKind.SENTINEL_NOT_FOUND,
        DestinationEndpointErrorKind.SNAPSHOTS_DIR_NOT_FOUND,
        DestinationEndpointErrorKind.SNAPSHOTS_NOT_ZFS_LINK,
        DestinationEndpointErrorKind.LATEST_SYMLINK_NOT_FOUND,
    },
)


def _in_place_snapshots_errors(
    diag: DestinationEndpointDiagnostics,
    observed: list[DestinationEndpointErrorKind],
) -> list[DestinationEndpointErrorKind]:
    """
    Return *observed* as the errors of an endpoint that holds in-place snapshots.

    A missing place is one error, which blocks the syncs that read the snapshots. What
    the source itself lacks is said along with it: the user may choose another engine,
    before nbkp makes anything.
    """
    return [
        *(
            [DestinationEndpointErrorKind.IN_PLACE_SNAPSHOTS_NOT_SET_UP]
            if not diag.sentinel_exists
            else []
        ),
        *(
            error
            for error in observed
            if diag.sentinel_exists or error not in _SNAPSHOTS_LAYOUT_ERRORS
        ),
        *(_capture_errors(diag.capture) if diag.capture is not None else []),
    ]


def _capture_errors(
    capture: SourceCaptureDiagnostics,
) -> list[DestinationEndpointErrorKind]:
    return [
        *(
            [DestinationEndpointErrorKind.FOLDER_NOT_BTRFS_SUBVOLUME]
            if capture.is_subvolume is False
            # Another owner matters once it is a subvolume.
            else [DestinationEndpointErrorKind.FOLDER_NOT_OWNED]
            if capture.owned is False
            else []
        ),
        *(
            [DestinationEndpointErrorKind.FOLDER_HOLDS_FILESYSTEMS]
            if capture.other_filesystems
            else []
        ),
    ]


def _observed_destination_endpoint_errors(
    diag: DestinationEndpointDiagnostics,
    caps: VolumeCapabilities | None,
    host_tools: HostToolCapabilities | None,
    endpoint: SyncEndpoint,
) -> list[DestinationEndpointErrorKind]:
    return [
        *(
            [DestinationEndpointErrorKind.SENTINEL_NOT_FOUND]
            if not diag.sentinel_exists
            else []
        ),
        *_destination_snapshot_backend_ep_errors(diag, caps, host_tools, endpoint),
        *(
            [DestinationEndpointErrorKind.NOT_WRITABLE]
            if not diag.endpoint_writable and diag.sentinel_exists
            else []
        ),
        *(
            _destination_latest_ep_errors(diag)
            if endpoint.snapshot_mode != "none"
            else []
        ),
    ]


def _destination_snapshot_backend_ep_errors(
    diag: DestinationEndpointDiagnostics,
    caps: VolumeCapabilities | None,
    host_tools: HostToolCapabilities | None,
    endpoint: SyncEndpoint,
) -> list[DestinationEndpointErrorKind]:
    match endpoint.snapshot_mode:
        case "btrfs":
            return _btrfs_destination_ep_errors(diag, caps, host_tools)
        case "hard-link":
            return _hardlink_destination_ep_errors(diag, caps, host_tools)
        case "reflink":
            return _reflink_destination_ep_errors(diag, caps, host_tools)
        case "zfs":
            return _zfs_destination_ep_errors(diag, host_tools, endpoint)
        case "none":
            return []


def _btrfs_destination_ep_errors(
    diag: DestinationEndpointDiagnostics,
    caps: VolumeCapabilities | None,
    host_tools: HostToolCapabilities | None,
) -> list[DestinationEndpointErrorKind]:
    """
    Return the btrfs capability errors of a destination endpoint.

    Tool availability (btrfs, stat, findmnt) errors are reported at the SSH endpoint
    level. Here we check capability-gated errors: the endpoint config requires btrfs but
    the volume may not support it.
    """
    match (caps, host_tools):
        case (None, _) | (_, None):
            return []
        case (_, HostToolCapabilities(has_stat=False)):
            # Can't determine filesystem type — stat error at SSH endpoint level
            return []
        case (VolumeCapabilities(is_btrfs_filesystem=None), _):
            return [DestinationEndpointErrorKind.VOL_FS_TYPE_UNKNOWN]
        case (VolumeCapabilities(is_btrfs_filesystem=False), _):
            return [DestinationEndpointErrorKind.VOL_NOT_BTRFS]
        case (VolumeCapabilities() as vol_caps, HostToolCapabilities() as tools):
            return _btrfs_volume_ep_errors(diag, vol_caps, tools)
        case _:
            return []


def _btrfs_volume_ep_errors(
    diag: DestinationEndpointDiagnostics,
    caps: VolumeCapabilities,
    host_tools: HostToolCapabilities,
) -> list[DestinationEndpointErrorKind]:
    """Btrfs endpoint errors once the volume is known to be on btrfs."""
    return [
        *(
            [DestinationEndpointErrorKind.VOL_NOT_MOUNTED_USER_SUBVOL_RM]
            if host_tools.has_findmnt and not caps.btrfs_user_subvol_rm
            else []
        ),
        *_staging_ep_errors(diag),
        *(
            [DestinationEndpointErrorKind.STAGING_NOT_BTRFS_SUBVOLUME]
            if diag.staging is not None
            and diag.staging.exists
            and diag.staging.is_subvolume is False
            else []
        ),
        *_snapshot_dirs_ep_errors(diag),
    ]


def _staging_ep_errors(
    diag: DestinationEndpointDiagnostics,
) -> list[DestinationEndpointErrorKind]:
    if diag.staging is None:
        return []
    if not diag.staging.exists:
        return [DestinationEndpointErrorKind.STAGING_NOT_FOUND]
    elif diag.staging.writable is False:
        return [DestinationEndpointErrorKind.STAGING_NOT_WRITABLE]
    else:
        return []


def _hardlink_destination_ep_errors(
    diag: DestinationEndpointDiagnostics,
    caps: VolumeCapabilities | None,
    host_tools: HostToolCapabilities | None,
) -> list[DestinationEndpointErrorKind]:
    if caps is None or host_tools is None:
        return []
    if not host_tools.has_stat:
        # stat error handled at SSH endpoint level
        return []
    else:
        return [
            *_hardlink_support_ep_errors(caps),
            *(
                [DestinationEndpointErrorKind.VOL_REFUSES_SNAPSHOT_NAMES]
                if diag.snapshot_names_refused is True
                else []
            ),
            *_snapshot_dirs_ep_errors(diag),
        ]


def _reflink_destination_ep_errors(
    diag: DestinationEndpointDiagnostics,
    caps: VolumeCapabilities | None,
    host_tools: HostToolCapabilities | None,
) -> list[DestinationEndpointErrorKind]:
    match (caps, host_tools):
        case (None, _) | (_, None) | (_, HostToolCapabilities(has_stat=False)):
            # stat error handled at SSH endpoint level
            return []
        case (VolumeCapabilities(reflink_supported=None), _):
            return [DestinationEndpointErrorKind.VOL_FS_TYPE_UNKNOWN]
        case (VolumeCapabilities(reflink_supported=False), _):
            return [DestinationEndpointErrorKind.VOL_NO_REFLINK_SUPPORT]
        case _:
            return [*_staging_ep_errors(diag), *_snapshot_dirs_ep_errors(diag)]


def _zfs_destination_ep_errors(
    diag: DestinationEndpointDiagnostics,
    host_tools: HostToolCapabilities | None,
    endpoint: SyncEndpoint,
) -> list[DestinationEndpointErrorKind]:
    """
    Return the errors of a destination with ZFS snapshots.

    A missing ``zfs`` tool is reported at the SSH endpoint level. The volume's own
    filesystem is not checked: what counts is that what is captured is a dataset.
    """
    if host_tools is None or not (host_tools.has_zfs and host_tools.has_stat):
        return []
    links = diag.snapshot_dirs is not None and diag.snapshot_dirs.links_to_zfs is True
    return [
        *_staging_ep_errors(diag),
        *(_zfs_dataset_ep_errors(diag.zfs, endpoint) if diag.zfs is not None else []),
        *([] if links else [DestinationEndpointErrorKind.SNAPSHOTS_NOT_ZFS_LINK]),
    ]


def _zfs_dataset_ep_errors(
    zfs: ZfsDiagnostics,
    endpoint: SyncEndpoint,
) -> list[DestinationEndpointErrorKind]:
    if zfs.dataset is None or (zfs.snapdir != "disabled" and not zfs.is_dataset_root):
        # The other properties are then those of a dataset above.
        return [
            DestinationEndpointErrorKind.STAGING_NOT_ZFS_DATASET
            if endpoint.has_staging
            else DestinationEndpointErrorKind.FOLDER_NOT_ZFS_DATASET,
        ]
    else:
        return [
            *(
                [DestinationEndpointErrorKind.ZFS_SNAPDIR_NOT_HIDDEN]
                if zfs.snapdir != "hidden"
                # A mirror would try to delete what it shows. Where no sync writes, it
                # does no harm.
                and (endpoint.captures_written_folder or zfs.snapdir == "disabled")
                else []
            ),
            *(
                [DestinationEndpointErrorKind.ZFS_PERMISSIONS_MISSING]
                if zfs.permissions_missing
                else []
            ),
        ]


def _hardlink_support_ep_errors(
    caps: VolumeCapabilities,
) -> list[DestinationEndpointErrorKind]:
    match caps.hardlink_supported:
        case None:
            return [DestinationEndpointErrorKind.VOL_FS_TYPE_UNKNOWN]
        case False:
            return [DestinationEndpointErrorKind.VOL_NO_HARDLINK_SUPPORT]
        case True:
            return []


def _snapshot_dirs_ep_errors(
    diag: DestinationEndpointDiagnostics,
) -> list[DestinationEndpointErrorKind]:
    sd = diag.snapshot_dirs
    if sd is None:
        return []
    elif not sd.exists:
        return [DestinationEndpointErrorKind.SNAPSHOTS_DIR_NOT_FOUND]
    elif sd.writable is False:
        return [DestinationEndpointErrorKind.SNAPSHOTS_DIR_NOT_WRITABLE]
    else:
        return []


def _destination_latest_ep_errors(
    diag: DestinationEndpointDiagnostics,
) -> list[DestinationEndpointErrorKind]:
    latest = diag.latest
    if latest is None or not latest.exists:
        return [DestinationEndpointErrorKind.LATEST_SYMLINK_NOT_FOUND]
    elif latest.unreadable is not None:
        return [DestinationEndpointErrorKind.LATEST_SYMLINK_UNREADABLE]
    elif latest.target_valid is False:
        return [DestinationEndpointErrorKind.LATEST_SYMLINK_INVALID]
    else:
        return []
