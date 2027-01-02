"""
The plan of a sync: the steps a run takes for it, decided up front.

:func:`plan_sync` is a decider: from a sync's preflight status and the config it
returns the steps the run takes, each with its inputs and, when it runs one command,
its command line, without running anything. ``run --dry-run`` shows these plans, so
the preview comes from the same command builders the run uses and cannot drift from
them. The snapshot name the clock gives at run time is the placeholder
:data:`PLANNED_SNAPSHOT_NAME`.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum, auto

from nbkp.config import (
    BorgSyncConfig,
    CommandSyncConfig,
    Config,
    CredentialId,
    DatabaseService,
    DatabaseSyncConfig,
    ForgeSyncConfig,
    GitSyncConfig,
    InPlaceSnapshotSyncConfig,
    RcloneService,
    RcloneSyncConfig,
    RepositoryService,
    RepositorySyncConfig,
    ResticSyncConfig,
    RetentionConfig,
    RsyncSyncConfig,
    SnapshotMode,
    SyncConfig,
    SyncSlug,
)
from nbkp.fsprotocol import (
    DESTINATION_SENTINEL,
    LATEST_LINK,
    SNAPSHOTS_DIR,
    STAGING_DIR,
    Snapshot,
)
from nbkp.preflight import SyncStatus
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.snapshotengine.btrfs import engine as btrfs
from nbkp.snapshotengine.common import (
    build_update_latest_args,
    content_path,
    destination_volume,
    is_macos_local,
    names_left_out,
    resolve_dest_path,
)
from nbkp.snapshotengine.directories import build_mkdir_snapshot_args
from nbkp.snapshotengine.reflink import engine as reflink
from nbkp.snapshotengine.zfs import engine as zfs
from nbkp.syncengine.borg import engine as borg
from nbkp.syncengine.command.command import build_command, describe_command
from nbkp.syncengine.database import engine as database
from nbkp.syncengine.forge import mirroring as forge
from nbkp.syncengine.git import mirror as git
from nbkp.syncengine.rclone import engine as rclone
from nbkp.syncengine.restic import engine as restic
from nbkp.syncengine.rsync.command import (
    build_rsync_command,
    hard_link_dest_suffix,
    hard_link_link_dest,
)

PLANNED_SNAPSHOT_NAME = "<timestamp>"
"""Stands for the new snapshot's name, which the clock gives when the run takes it."""

PLANNED_DATASET = "<dataset>"
"""Stands for the ZFS dataset of ``staging/`` when preflight could not read its name."""


class SyncStepKind(StrEnum):
    """A step of a sync's run."""

    CLEANUP_ORPHANS = auto()
    """Delete the half-written snapshots failed syncs left after ``latest``."""
    MKDIR_SNAPSHOT = auto()
    """Create the hard-link snapshot directory the transfer writes into."""
    TRANSFER = auto()
    """Run the sync's engine, which moves the data."""
    FLUSH = auto()
    """
    Have the destination's filesystem write what it still holds in memory to the disk.

    An engine succeeds once its writes are in memory, and unmounting says nothing when
    they then fail: this is what finds out that the drive was pulled out. A btrfs or ZFS
    snapshot needs none, since taking one already writes everything to the disk.
    """
    CREATE_SNAPSHOT = auto()
    """Snapshot ``staging/``, or the source of a sync that only does that."""
    UPDATE_LATEST = auto()
    """Point ``latest`` at the new snapshot."""
    PRUNE = auto()
    """Delete the snapshots that the destination's ``retention-rules`` does not keep."""


class TransferTarget(StrEnum):
    """Where a ``TRANSFER`` step writes on the destination."""

    DESTINATION = auto()
    """The destination itself, without snapshots."""
    STAGING = auto()
    """``staging/``, which a snapshot is taken of."""
    NEW_SNAPSHOT = auto()
    """The hard-link snapshot directory the ``MKDIR_SNAPSHOT`` step made."""


_SNAPSHOT_STEPS = frozenset(
    {
        SyncStepKind.MKDIR_SNAPSHOT,
        SyncStepKind.CREATE_SNAPSHOT,
        SyncStepKind.UPDATE_LATEST,
    },
)


@dataclass(frozen=True)
class SyncStep:
    """
    One step of a sync's plan, with its inputs.

    *args* is the command line of a step that runs one command, and empty for one that
    decides its commands on the destination as it runs (``CLEANUP_ORPHANS``,
    ``PRUNE``). *transfer_target* and *link_dest* are a ``TRANSFER`` step's, which has a
    *summary* in place of *args* when its command line would say nothing to a person.
    """

    kind: SyncStepKind
    args: tuple[str, ...] = ()
    transfer_target: TransferTarget | None = None
    link_dest: str | None = None
    summary: tuple[str, ...] = ()


@dataclass(frozen=True)
class SyncPlan:
    """
    The steps a run takes for one sync, in order.

    *retention_rules* is the destination's retention, ``None`` for unlimited or without
    snapshots; the ``PRUNE`` step applies it. *latest* is the destination's latest
    snapshot as preflight found it, which a new snapshot must come after. *credentials*
    are the secrets the transfer gets, each named with the id it is retrieved by:
    never the secret, so that a plan can be shown.
    """

    sync_slug: SyncSlug
    snapshot_mode: SnapshotMode
    steps: tuple[SyncStep, ...]
    retention_rules: RetentionConfig | None
    latest: Snapshot | None = None
    credentials: Mapping[str, CredentialId] = field(
        default_factory=dict[str, CredentialId],
    )

    @property
    def transfer_args(self) -> tuple[str, ...]:
        """Return the command line of the plan's transfer, if it is worth showing."""
        return self._transfer.args

    @property
    def transfer_summary(self) -> tuple[str, ...]:
        """Return what the plan's transfer does, when its command line does not tell."""
        return self._transfer.summary

    @property
    def _transfer(self) -> SyncStep:
        nothing = SyncStep(SyncStepKind.TRANSFER)
        return next(
            (step for step in self.steps if step.kind is SyncStepKind.TRANSFER),
            nothing,
        )

    @property
    def snapshot_steps(self) -> tuple[SyncStep, ...]:
        """Return the steps that make and publish the snapshot, in order."""
        return tuple(step for step in self.steps if step.kind in _SNAPSHOT_STEPS)


def build_flush_args(dest_path: str) -> list[str]:
    """
    Return the command that flushes the filesystem of the destination *dest_path*.

    It fails when anything written there since the last flush could not reach the disk,
    and when the filesystem is gone: it is named by the sentinel, which only the drive
    has. When a drive is pulled out, udisks unmounts it, and *dest_path* is then a
    directory of the system's own disk, whose flush succeeds. macOS flushes every
    filesystem instead, and reports no failure.
    """
    return ["sync", "-f", f"{dest_path}/{DESTINATION_SENTINEL}"]


def plan_sync(
    status: SyncStatus,
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    *,
    prune: bool,
    platform: str,
) -> SyncPlan:
    """
    Return the steps a run takes for the sync *status* describes.

    *prune* ``False`` leaves out the ``PRUNE`` step (``run --no-prune``), which a
    destination without ``retention-rules`` never has. *platform* (``sys.platform``)
    decides which ``cp`` clones a reflink snapshot.

    Raises :class:`KeyError` when a remote volume the sync touches is missing from
    *resolved_endpoints*, as
    :func:`~nbkp.syncengine.rsync.command.build_rsync_command` does: plan only the
    syncs preflight found active.
    """
    sync = status.config
    dst = config.destination_endpoint(sync)
    credentials = _planned_credentials(sync, config)

    def transfer(
        target: TransferTarget,
        dest_suffix: str | None,
        link_dest: str | None = None,
    ) -> SyncStep:
        return SyncStep(
            SyncStepKind.TRANSFER,
            _transfer_args(sync, config, resolved_endpoints, dest_suffix, link_dest),
            transfer_target=target,
            link_dest=link_dest,
            summary=_transfer_summary(sync, config, resolved_endpoints, dest_suffix),
        )

    if dst is None:
        steps = (transfer(TransferTarget.DESTINATION, None),)
        return SyncPlan(sync.slug, "none", steps, None, credentials=credentials)
    dest_path = resolve_dest_path(sync, config)
    flush = SyncStep(SyncStepKind.FLUSH, tuple(build_flush_args(dest_path)))
    if dst.snapshot_mode == "none":
        steps = (transfer(TransferTarget.DESTINATION, None), flush)
        return SyncPlan(sync.slug, "none", steps, None, credentials=credentials)
    latest = status.destination_latest_snapshot
    snapshot = f"{SNAPSHOTS_DIR}/{PLANNED_SNAPSHOT_NAME}"
    update_latest = SyncStep(
        SyncStepKind.UPDATE_LATEST,
        tuple(build_update_latest_args(snapshot, f"{dest_path}/{LATEST_LINK}")),
    )
    prunes = (
        (SyncStep(SyncStepKind.PRUNE),)
        if prune and dst.retention_rules is not None
        else ()
    )
    captured = content_path(sync, config)
    fill = (
        ()
        if isinstance(sync, InPlaceSnapshotSyncConfig)
        else (transfer(TransferTarget.STAGING, STAGING_DIR),)
    )

    match dst.snapshot_mode:
        case "btrfs":
            create = btrfs.build_create_snapshot_args(
                captured,
                f"{dest_path}/{snapshot}",
            )
            steps = (
                *fill,
                SyncStep(SyncStepKind.CREATE_SNAPSHOT, tuple(create)),
                update_latest,
                *prunes,
            )
        case "reflink":
            create = reflink.build_create_snapshot_args(
                captured,
                f"{dest_path}/{snapshot}",
                macos=is_macos_local(destination_volume(sync, config), platform),
                leave_out=names_left_out(dst),
            )
            steps = (
                SyncStep(SyncStepKind.CLEANUP_ORPHANS),
                *fill,
                SyncStep(SyncStepKind.CREATE_SNAPSHOT, tuple(create)),
                flush,
                update_latest,
                *prunes,
            )
        case "zfs":
            create = zfs.build_create_snapshot_args(
                status.destination_zfs_dataset or PLANNED_DATASET,
                PLANNED_SNAPSHOT_NAME,
            )
            steps = (
                *fill,
                SyncStep(SyncStepKind.CREATE_SNAPSHOT, tuple(create)),
                update_latest,
                *prunes,
            )
        case "hard-link":
            mkdir = build_mkdir_snapshot_args(f"{dest_path}/{snapshot}")
            steps = (
                SyncStep(SyncStepKind.CLEANUP_ORPHANS),
                SyncStep(SyncStepKind.MKDIR_SNAPSHOT, tuple(mkdir)),
                transfer(
                    TransferTarget.NEW_SNAPSHOT,
                    hard_link_dest_suffix(PLANNED_SNAPSHOT_NAME),
                    hard_link_link_dest(latest.name if latest else None),
                ),
                flush,
                update_latest,
                *prunes,
            )
    return SyncPlan(
        sync.slug,
        dst.snapshot_mode,
        steps,
        dst.retention_rules,
        latest,
        credentials,
    )


def _transfer_summary(
    sync: SyncConfig,
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    dest_suffix: str | None,
) -> tuple[str, ...]:
    """Return what the sync's engine does; nothing when its command line tells."""
    match sync:
        case CommandSyncConfig():
            return describe_command(
                sync,
                config,
                resolved_endpoints=resolved_endpoints,
            )
        case GitSyncConfig():
            return git.describe_mirroring(
                sync,
                config,
                resolved_endpoints=resolved_endpoints,
                dest_suffix=dest_suffix,
            )
        case ForgeSyncConfig():
            return forge.describe_mirroring(
                sync,
                config,
                resolved_endpoints=resolved_endpoints,
                dest_suffix=dest_suffix,
            )
        case ResticSyncConfig():
            return restic.describe_backup(
                sync,
                config,
                resolved_endpoints=resolved_endpoints,
            )
        case BorgSyncConfig():
            return borg.describe_backup(
                sync,
                config,
                resolved_endpoints=resolved_endpoints,
            )
        case RcloneSyncConfig():
            return rclone.describe_transfer(
                sync,
                config,
                resolved_endpoints=resolved_endpoints,
                dest_suffix=dest_suffix,
            )
        case DatabaseSyncConfig():
            return database.describe_dump(
                sync,
                config,
                resolved_endpoints=resolved_endpoints,
                dest_suffix=dest_suffix,
            )
        case _:
            return ()


def _planned_credentials(
    sync: SyncConfig,
    config: Config,
) -> Mapping[str, CredentialId]:
    """Return the name of each secret the engine gets, with its id."""
    match sync:
        case CommandSyncConfig():
            return sync.credentials
        case GitSyncConfig(credential_id=str() as credential_id):
            return {"the password": credential_id}
        case ForgeSyncConfig():
            token_id = config.services[sync.source].credential_id
            return dict[str, CredentialId](
                [("the token", token_id)] if token_id is not None else [],
            )
        case RcloneSyncConfig():
            password_id = config.service_of(sync, RcloneService).credential_id
            return dict[str, CredentialId](
                [("the password of rclone's configuration", password_id)]
                if password_id is not None
                else [],
            )
        case RepositorySyncConfig():
            return config.service_of(sync, RepositoryService).secret_variables
        case DatabaseSyncConfig() if config.service_slug(sync) is not None:
            password_id = config.service_of(sync, DatabaseService).credential_id
            return dict[str, CredentialId](
                [("the password", password_id)] if password_id is not None else [],
            )
        case _:
            return dict[str, CredentialId]()


def _transfer_args(
    sync: SyncConfig,
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    dest_suffix: str | None,
    link_dest: str | None,
) -> tuple[str, ...]:
    """Return the command line of the sync's engine; none for one with a summary."""
    match sync:
        case RsyncSyncConfig():
            args = build_rsync_command(
                sync,
                config,
                resolved_endpoints=resolved_endpoints,
                dest_suffix=dest_suffix,
                link_dest=link_dest,
            )
        case CommandSyncConfig():
            args = build_command(sync, config, resolved_endpoints=resolved_endpoints)
        case (
            GitSyncConfig()
            | ForgeSyncConfig()
            | RcloneSyncConfig()
            | ResticSyncConfig()
            | BorgSyncConfig()
            | DatabaseSyncConfig()
            | InPlaceSnapshotSyncConfig()
        ):
            args = list[str]()
    return tuple(args)
