"""Layer 4 — Sync: disabled, ``latest → /dev/null`` interpretation."""

import enum
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from uuid import UUID

from pydantic import BaseModel, ConfigDict, computed_field

from nbkp.config import (
    CredentialId,
    RsyncSyncConfig,
    SyncConfig,
    SyncEndpoint,
    SyncSlug,
)
from nbkp.fsprotocol import DEVNULL_TARGET, Snapshot
from nbkp.identity.cloud import FolderLook
from nbkp.identity.places import PlaceStatus, identify
from nbkp.preflight.status.endpoint import (
    INACTIVE_DST_ENDPOINT_ERRORS,
    INACTIVE_SRC_ENDPOINT_ERRORS,
    OWN_NEEDS_DST_ENDPOINT_ERRORS,
    OWN_NEEDS_SRC_ENDPOINT_ERRORS,
    DestinationEndpointErrorKind,
    DestinationEndpointStatus,
    SourceEndpointErrorKind,
    SourceEndpointStatus,
)
from nbkp.preflight.status.ssh import (
    ENGINE_TOOL_ERRORS,
    INACTIVE_SSH_ERRORS,
    HostToolCapabilities,
)
from nbkp.preflight.status.volume import (
    INACTIVE_VOLUME_ERRORS,
    OWN_NEEDS_VOLUME_ERRORS,
)
from nbkp.syncengine.service import (
    SERVICE_READY,
    RefusalKind,
    ServiceAnswer,
    ServiceState,
)
from nbkp.syncengine.versions import OutdatedProgram, Version, outdated


class SyncErrorKind(enum.StrEnum):
    """
    Errors that require sync-graph context.

    The rest are at the SSH endpoint, volume or sync endpoint level.
    """

    DISABLED = enum.auto()
    ENDPOINT_HOST_ERRORS = enum.auto()
    """The host of either side (localhost included) has non-inactive SSH
    endpoint errors, such as btrfs or udisks tools missing.
    Remote hosts already cascade through ``VolumeErrorKind.SSH_ENDPOINT_INACTIVE``;
    this is what makes *localhost* tool errors stop the sync too."""
    ENGINE_TOOL_UNAVAILABLE = enum.auto()
    """The host of either side lacks a tool this sync runs, or has too old a one.
    It keeps this sync from running, and no other (see
    :func:`~nbkp.preflight.strictness.aborts_run`)."""
    SERVICE_UNAVAILABLE = enum.auto()
    """What the sync reads or writes outside the volumes does not answer."""
    SERVICE_REFUSED = enum.auto()
    """The service answered, and refused, such as a token that expired. The other syncs
    can still run."""
    SERVICE_ID_CONFLICT = enum.auto()
    """Its cloud folder has no id, or not the one of the lock. The other syncs can still
    run, and a dry run of this one, which writes nothing."""
    SERVICE_SOURCE_CONFLICT = enum.auto()
    """It would make its cloud folder the copy of something else. As above."""
    SERVICE_SHARED_UNSAFELY = enum.auto()
    """Another sync of the config writes to the same cloud folder, and they would delete
    each other's files. As above."""
    SERVICE_REPOSITORY_NOT_CONFIRMED = enum.auto()
    """The config has no id for the repository that answers, or that of another one. The
    other syncs can still run."""
    CONFIG_FILE_REFUSED = enum.auto()
    """A configuration file of this machine that the sync's tool needs is missing, or
    not safe to send to the host. The other syncs can still run."""
    SERVICE_LOCAL_FOLDER = enum.auto()
    """The remote of rclone that the sync uses is a folder of the host, which hides from
    the config which volume the sync depends on. The other syncs can still run."""
    ENGINE_EXTRA_MISSING = enum.auto()
    """nbkp was installed without the optional package this sync's engine needs. The
    other syncs can still run."""
    CREDENTIAL_UNAVAILABLE = enum.auto()
    """The credential provider does not give a secret this sync needs. As with a
    missing tool, the other syncs can still run."""
    LOCK_NOT_WRITTEN = enum.auto()
    """It uses a place that is new, and the lock file could not be written. The other
    syncs can still run."""
    SRC_EP_LATEST_DEVNULL_NO_UPSTREAM = enum.auto()
    DRY_RUN_SRC_EP_SNAPSHOT_PENDING = enum.auto()

    # Cascade — lower layer inactive
    SOURCE_ENDPOINT_INACTIVE = enum.auto()
    DESTINATION_ENDPOINT_INACTIVE = enum.auto()


OWN_NEEDS_ERRORS: frozenset[SyncErrorKind] = frozenset(
    {
        SyncErrorKind.ENGINE_TOOL_UNAVAILABLE,
        SyncErrorKind.CREDENTIAL_UNAVAILABLE,
        SyncErrorKind.SERVICE_REFUSED,
        SyncErrorKind.SERVICE_ID_CONFLICT,
        SyncErrorKind.SERVICE_SOURCE_CONFLICT,
        SyncErrorKind.SERVICE_SHARED_UNSAFELY,
        SyncErrorKind.SERVICE_REPOSITORY_NOT_CONFIRMED,
        SyncErrorKind.CONFIG_FILE_REFUSED,
        SyncErrorKind.SERVICE_LOCAL_FOLDER,
        SyncErrorKind.ENGINE_EXTRA_MISSING,
        SyncErrorKind.LOCK_NOT_WRITTEN,
    },
)
"""What only this sync lacks: its errors say nothing about the other syncs."""

_CONFLICTS: frozenset[SyncErrorKind] = frozenset(
    {
        SyncErrorKind.SERVICE_ID_CONFLICT,
        SyncErrorKind.SERVICE_SOURCE_CONFLICT,
        SyncErrorKind.SERVICE_SHARED_UNSAFELY,
    },
)
"""What a dry run only warns of."""

INACTIVE_SYNC_ERRORS: frozenset[SyncErrorKind] = frozenset(
    {
        # Switched off in the config: never attempted, so never a problem.
        SyncErrorKind.DISABLED,
        SyncErrorKind.SERVICE_UNAVAILABLE,
        SyncErrorKind.DRY_RUN_SRC_EP_SNAPSHOT_PENDING,
        SyncErrorKind.SOURCE_ENDPOINT_INACTIVE,
        SyncErrorKind.DESTINATION_ENDPOINT_INACTIVE,
    },
)


_ERRORS_OF_STATE: Mapping[ServiceState, tuple[SyncErrorKind, ...]] = {
    ServiceState.READY: (),
    ServiceState.NO_ANSWER: (SyncErrorKind.SERVICE_UNAVAILABLE,),
    ServiceState.REFUSED: (SyncErrorKind.SERVICE_REFUSED,),
    ServiceState.REPOSITORY_NOT_CONFIRMED: (
        SyncErrorKind.SERVICE_REPOSITORY_NOT_CONFIRMED,
    ),
    ServiceState.FILE_REFUSED: (SyncErrorKind.CONFIG_FILE_REFUSED,),
    ServiceState.LOCAL_FOLDER: (SyncErrorKind.SERVICE_LOCAL_FOLDER,),
    ServiceState.EXTRA_MISSING: (SyncErrorKind.ENGINE_EXTRA_MISSING,),
}


@dataclass(frozen=True)
class ServiceDiagnostics:
    """What checking the needs of a sync outside the volumes found."""

    answer: ServiceAnswer = SERVICE_READY
    """What the service it talks to said, if it has one."""
    missing_credentials: tuple[CredentialId, ...] = ()
    """The ids of the credentials that could not be retrieved."""
    folder: FolderLook | None = None
    """Which cloud folder it is, if it has one and it was looked at."""
    has_source_conflict: bool = False
    """Whether its cloud folder is the copy of something else."""

    @property
    def errors(self) -> list[SyncErrorKind]:
        """Return the errors these observations give the sync."""
        return [
            *_ERRORS_OF_STATE[self.answer.state],
            *(
                [SyncErrorKind.CREDENTIAL_UNAVAILABLE]
                if self.missing_credentials
                else []
            ),
            *(_folder_errors(self.folder) if self.folder is not None else []),
            *(
                [SyncErrorKind.SERVICE_SOURCE_CONFLICT]
                if self.has_source_conflict
                else []
            ),
        ]


def _folder_errors(folder: FolderLook) -> list[SyncErrorKind]:
    return [
        *([SyncErrorKind.SERVICE_ID_CONFLICT] if folder.found.is_conflict else []),
        *([SyncErrorKind.SERVICE_SHARED_UNSAFELY] if folder.unshareable else []),
    ]


class SyncStatus(BaseModel):
    """A sync's endpoint statuses and the sync-level errors they lead to."""

    model_config = ConfigDict(frozen=True)

    slug: SyncSlug
    config: SyncConfig
    source_endpoint_status: SourceEndpointStatus | None
    """``None`` for a sync without a source."""
    destination_endpoint_status: DestinationEndpointStatus | None
    """``None`` for a sync without a destination."""
    errors: list[SyncErrorKind]
    destination_latest_snapshot: Snapshot | None = None
    """Snapshot from the destination ``latest`` symlink.

    ``None`` when the symlink is absent, invalid, or points to
    ``/dev/null`` (no snapshot yet).
    """
    missing_programs: tuple[str, ...] = ()
    """The programs it needs that its host lacks."""
    outdated_programs: tuple[OutdatedProgram, ...] = ()
    """The programs it needs that its host has in too old a version."""
    missing_credentials: tuple[CredentialId, ...] = ()
    """The ids of the credentials it needs that could not be retrieved."""
    service_refusal: str = ""
    """What the service it talks to said when it refused, what is wrong with the
    configuration file it cannot use (its path, or remotes in it), or the id of another
    repository."""
    refusal_kind: RefusalKind = RefusalKind.OTHER
    """Why it refused, when nbkp can tell."""
    folder_id: UUID | None = None
    """The id of the cloud folder that it may use, if it has one."""

    def with_answer(self, answer: ServiceAnswer, *, dry_run: bool) -> SyncStatus:
        """Return a copy of an active sync's status with what its service says since."""
        # Another folder may have taken the place of the one that was looked at.
        is_another = answer.sentinel is not None and (
            identify([answer.sentinel], self.folder_id, ()).status
            is not PlaceStatus.LOCKED
        )
        errors = [
            *_ERRORS_OF_STATE[answer.state],
            *([SyncErrorKind.SERVICE_ID_CONFLICT] if is_another else []),
        ]
        return self.model_copy(
            update={
                "errors": [
                    *self.errors,
                    *_errors_of_run(errors, dry_run=dry_run),
                ],
                "service_refusal": answer.detail,
                "refusal_kind": answer.refusal,
            },
        )

    @property
    def destination_zfs_dataset(self) -> str | None:
        """Return the ZFS dataset the destination snapshots, if preflight read it."""
        endpoint = self.destination_endpoint_status
        diagnostics = endpoint.diagnostics if endpoint is not None else None
        zfs = diagnostics.zfs if diagnostics is not None else None
        return zfs.dataset if zfs is not None else None

    @property
    def endpoint_statuses(
        self,
    ) -> tuple[SourceEndpointStatus | DestinationEndpointStatus, ...]:
        """Return the statuses of the endpoints the sync has, source first."""
        return _present(self.source_endpoint_status, self.destination_endpoint_status)

    @computed_field
    @property
    def active(self) -> bool:
        """Return whether the sync has no errors."""
        return not self.errors

    def is_expected_inactive(self) -> bool:
        """
        Whether all errors across all 4 layers are expected-inactive.

        Used to distinguish syncs that are inactive due to expected
        conditions (missing sentinels, offline volumes) from those with
        real infrastructure errors.
        """
        return not self.active and not self._other_errors and not self._own_needs

    def is_blocked_by_its_own_needs(self) -> bool:
        """
        Return whether all that keeps the sync from running concerns it alone.

        It lacks its tool or a credential (:data:`OWN_NEEDS_ERRORS`), or what it uses
        is not the place that the lock has. Its other errors, if any, are the
        expected-inactive ones.
        """
        return self._own_needs and not self._other_errors

    @property
    def _own_needs(self) -> bool:
        """Return whether any layer has an error that concerns few syncs."""
        src_ep, dst_ep = self.source_endpoint_status, self.destination_endpoint_status
        return bool(
            OWN_NEEDS_ERRORS.intersection(self.errors)
            or any(
                OWN_NEEDS_VOLUME_ERRORS.intersection(ep.volume_status.errors)
                for ep in self.endpoint_statuses
            )
            or (src_ep and OWN_NEEDS_SRC_ENDPOINT_ERRORS.intersection(src_ep.errors))
            or (dst_ep and OWN_NEEDS_DST_ENDPOINT_ERRORS.intersection(dst_ep.errors)),
        )

    @property
    def _other_errors(self) -> bool:
        """
        Return whether any layer has an error that is neither expected nor its own.

        A host's missing engine tool is left to the sync level: it only matters to the
        syncs that use it.
        """
        src_ep = self.source_endpoint_status
        dst_ep = self.destination_endpoint_status
        return not all(
            [
                *(
                    set(ep.volume_status.ssh_endpoint_status.errors)
                    <= INACTIVE_SSH_ERRORS | ENGINE_TOOL_ERRORS
                    for ep in self.endpoint_statuses
                ),
                *(
                    set(ep.volume_status.errors)
                    <= INACTIVE_VOLUME_ERRORS | OWN_NEEDS_VOLUME_ERRORS
                    for ep in self.endpoint_statuses
                ),
                src_ep is None
                # Without it, what else the folder lacks comes from the same cause.
                or SourceEndpointErrorKind.SENTINEL_NOT_FOUND in src_ep.errors
                or set(src_ep.errors)
                <= INACTIVE_SRC_ENDPOINT_ERRORS | OWN_NEEDS_SRC_ENDPOINT_ERRORS,
                dst_ep is None
                or DestinationEndpointErrorKind.SENTINEL_NOT_FOUND in dst_ep.errors
                or set(dst_ep.errors)
                <= INACTIVE_DST_ENDPOINT_ERRORS | OWN_NEEDS_DST_ENDPOINT_ERRORS,
                set(self.errors) <= INACTIVE_SYNC_ERRORS | OWN_NEEDS_ERRORS,
            ],
        )

    @staticmethod
    def from_diagnostics(
        sync: SyncConfig,
        src_endpoint: SyncEndpoint | None,
        src_ep_status: SourceEndpointStatus | None,
        dst_ep_status: DestinationEndpointStatus | None,
        selected_syncs: Mapping[SyncSlug, SyncConfig],
        *,
        programs: Sequence[str],
        minimum_versions: Mapping[str, Version],
        dry_run: bool,
        service: ServiceDiagnostics | None = None,
    ) -> SyncStatus:
        """
        Build the status from the endpoints' statuses.

        A disabled sync gets only ``DISABLED``. *selected_syncs* are the syncs of this
        run: only one of them can replace a source ``latest`` that points to
        ``/dev/null``, and under *dry_run* not even that. *programs* are those the
        sync needs on its host, and *minimum_versions* the oldest version of those where
        it matters. *service* is what checking its needs outside the volumes found, if
        it has any.
        """
        dst_diag = dst_ep_status.diagnostics if dst_ep_status is not None else None
        endpoints = _present(src_ep_status, dst_ep_status)
        missing = missing_programs(programs, endpoints)
        too_old = outdated_programs(minimum_versions, endpoints)
        return SyncStatus(
            slug=sync.slug,
            config=sync,
            source_endpoint_status=src_ep_status,
            destination_endpoint_status=dst_ep_status,
            errors=(
                [
                    *_host_errors(sync, src_ep_status, dst_ep_status),
                    *(
                        [SyncErrorKind.ENGINE_TOOL_UNAVAILABLE]
                        if missing or too_old
                        else []
                    ),
                    *_errors_of_run(
                        service.errors if service is not None else [],
                        dry_run=dry_run,
                    ),
                    *_sync_errors(
                        sync,
                        src_endpoint,
                        src_ep_status,
                        selected_syncs,
                        dry_run=dry_run,
                    ),
                    *(
                        [SyncErrorKind.SOURCE_ENDPOINT_INACTIVE]
                        if src_ep_status is not None and not src_ep_status.active
                        else []
                    ),
                    *(
                        [SyncErrorKind.DESTINATION_ENDPOINT_INACTIVE]
                        if dst_ep_status is not None and not dst_ep_status.active
                        else []
                    ),
                ]
                if sync.enabled
                else [SyncErrorKind.DISABLED]
            ),
            destination_latest_snapshot=(
                dst_diag.latest.snapshot if dst_diag and dst_diag.latest else None
            ),
            missing_programs=missing,
            outdated_programs=too_old,
            missing_credentials=(
                service.missing_credentials if service is not None else ()
            ),
            service_refusal=service.answer.detail if service is not None else "",
            refusal_kind=(
                service.answer.refusal if service is not None else RefusalKind.OTHER
            ),
            folder_id=(
                service.folder.found.found_id
                if service is not None and service.folder is not None
                else None
            ),
        )


def _errors_of_run(
    errors: Sequence[SyncErrorKind],
    *,
    dry_run: bool,
) -> list[SyncErrorKind]:
    """Return those of *errors* that stop a run: a dry one writes to no folder."""
    return [error for error in errors if not (dry_run and error in _CONFLICTS)]


def _present(
    source: SourceEndpointStatus | None,
    destination: DestinationEndpointStatus | None,
) -> tuple[SourceEndpointStatus | DestinationEndpointStatus, ...]:
    """Return the statuses that are there, source first."""
    return tuple(ep for ep in (source, destination) if ep is not None)


def missing_programs(
    programs: Sequence[str],
    endpoints: Sequence[SourceEndpointStatus | DestinationEndpointStatus],
) -> tuple[str, ...]:
    """
    Return those of the *programs* a sync needs that its host lacks.

    None when its host was not probed: the errors that kept it from being say so.
    """
    missing = {p for tools in _host_tools(endpoints) for p in tools.missing_programs}
    return tuple(p for p in programs if p in missing)


def outdated_programs(
    minimum_versions: Mapping[str, Version],
    endpoints: Sequence[SourceEndpointStatus | DestinationEndpointStatus],
) -> tuple[OutdatedProgram, ...]:
    """Return the programs that the sync's host has, but older than it needs."""
    return outdated(
        minimum_versions,
        [tools.program_versions for tools in _host_tools(endpoints)],
    )


def _host_tools(
    endpoints: Sequence[SourceEndpointStatus | DestinationEndpointStatus],
) -> list[HostToolCapabilities]:
    """Return what the hosts of *endpoints* have, for those that were probed."""
    probed = (
        ep.volume_status.ssh_endpoint_status.diagnostics.host_tools for ep in endpoints
    )
    return [tools for tools in probed if tools is not None]


def _host_errors(
    sync: SyncConfig,
    src_ep_status: SourceEndpointStatus | None,
    dst_ep_status: DestinationEndpointStatus | None,
) -> list[SyncErrorKind]:
    """
    Return the errors that the hosts of both sides cause.

    ``ENDPOINT_HOST_ERRORS`` when either host has errors that concern every sync on it,
    ``ENGINE_TOOL_UNAVAILABLE`` when either lacks the rsync an rsync sync runs. Inactive
    host errors (unreachable, location-excluded) are left to the volume cascade, which
    already classifies them as expected-inactive.
    """
    hosts = [
        ep.volume_status.ssh_endpoint_status
        for ep in _present(src_ep_status, dst_ep_status)
    ]
    return [
        *(
            [SyncErrorKind.ENDPOINT_HOST_ERRORS]
            if any(
                set(host.errors) - INACTIVE_SSH_ERRORS - ENGINE_TOOL_ERRORS
                for host in hosts
            )
            else []
        ),
        *(
            [SyncErrorKind.ENGINE_TOOL_UNAVAILABLE]
            if isinstance(sync, RsyncSyncConfig)
            and any(host.lacks_engine_tool for host in hosts)
            else []
        ),
    ]


def _sync_errors(
    sync: SyncConfig,
    src_endpoint: SyncEndpoint | None,
    src_ep_status: SourceEndpointStatus | None,
    selected_syncs: Mapping[SyncSlug, SyncConfig],
    *,
    dry_run: bool,
) -> list[SyncErrorKind]:
    """
    Return the errors of a sync whose active snapshot source has no snapshot yet.

    That is a source ``latest`` pointing to ``/dev/null``: fine only while an
    upstream sync of this run will replace it, and even then not in a dry run.
    """
    match (
        _source_has_no_snapshot(src_endpoint, src_ep_status),
        _has_upstream_sync(sync, selected_syncs),
        dry_run,
    ):
        case (False, _, _):
            return []
        case (True, False, _):
            return [SyncErrorKind.SRC_EP_LATEST_DEVNULL_NO_UPSTREAM]
        case (True, True, True):
            return [SyncErrorKind.DRY_RUN_SRC_EP_SNAPSHOT_PENDING]
        case (True, True, False):
            return []


def _source_has_no_snapshot(
    src_endpoint: SyncEndpoint | None,
    src_ep_status: SourceEndpointStatus | None,
) -> bool:
    """Return whether the active snapshot source's ``latest`` is ``/dev/null``."""
    if src_endpoint is None or src_ep_status is None:
        return False
    diag = src_ep_status.diagnostics
    return (
        src_ep_status.active
        and src_endpoint.snapshot_mode != "none"
        and diag is not None
        and diag.latest is not None
        and diag.latest.raw_target == DEVNULL_TARGET
    )


def _has_upstream_sync(
    sync: SyncConfig,
    selected_syncs: Mapping[SyncSlug, SyncConfig],
) -> bool:
    # Only an upstream sync that is part of this run will replace the
    # /dev/null marker before *sync* reads it; one left out by --sync never
    # runs, and rsync would then fail on `latest/` with "Not a directory".
    return any(
        other.destination == sync.source and other.slug != sync.slug and other.enabled
        for other in selected_syncs.values()
    )
