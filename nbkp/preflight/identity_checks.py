"""
Whether the places that the syncs use are those of the lock, as errors of preflight.

:mod:`nbkp.identity` looks at them and compares them. What it finds becomes errors of
the volumes and sync endpoints here, which stop the syncs that use these and no other.
"""

from nbkp.config import SyncConfig, SyncSlug
from nbkp.identity.findings import IdentityFindings, VolumeProblem, volume_problem
from nbkp.identity.lock_update import update
from nbkp.identity.look import (
    Surroundings,
    VolumeLook,
    VolumeLookKind,
    look_at_volume,
)
from nbkp.identity.services import ServiceLook, tell_service
from nbkp.preflight.status.endpoint import (
    DestinationEndpointErrorKind,
    DestinationEndpointStatus,
    SourceEndpointErrorKind,
    SourceEndpointStatus,
)
from nbkp.preflight.status.ssh import SshEndpointDiagnostics, SshEndpointStatus
from nbkp.preflight.status.volume import VolumeErrorKind, VolumeStatus
from nbkp.syncengine.service import ServiceAnswer, ServiceState


class IdentityChecks:
    """
    The looks at the volumes and services of a run, one after the other.

    Mutable by necessity: what one volume is tells that another one is not it.
    """

    def __init__(self, around: Surroundings, *, dry_run: bool) -> None:
        """Look with *around*; on *dry_run*, a conflict is no error."""
        self._around = around
        self._dry_run = dry_run
        self._looks: list[VolumeLook] = []
        self._services: list[ServiceLook] = []
        self._answered: list[SyncSlug] = []

    def identified(self, status: VolumeStatus) -> VolumeStatus:
        """Return *status* with the errors of its id, if the volume is there."""
        if not status.active or status.slug not in self._around.scope.volumes:
            return status
        look = look_at_volume(status.config, self._looks, self._around)
        self._looks.append(look)
        if look.kind is VolumeLookKind.UNREACHABLE:
            return _unreachable(status, look.detail)
        match volume_problem(look):
            case VolumeProblem.UNKNOWN:
                return _with_error(status, VolumeErrorKind.ID_UNKNOWN)
            case VolumeProblem.CONFLICT if not self._dry_run:
                return _with_error(status, VolumeErrorKind.ID_CONFLICT)
            case _:
                return status

    def service_found(
        self,
        sync: SyncConfig,
        answer: ServiceAnswer,
    ) -> ServiceLook | None:
        """Return what *sync* has on its service, if that one said it in *answer*."""
        if answer.state is ServiceState.READY:
            self._answered.append(sync.slug)
        look = tell_service(
            sync,
            answer,
            self._services,
            self._around.config,
            self._around.lock,
        )
        if look is not None:
            self._services.append(look)
        return look

    def findings(self) -> IdentityFindings:
        """Return what all the looks found, and what the lock becomes."""
        config, lock, scope = (
            self._around.config,
            self._around.lock,
            self._around.scope,
        )
        return IdentityFindings(
            tuple(self._looks),
            update(
                config,
                lock,
                self._looks,
                scope,
                self._services,
                answered=self._answered,
            ),
        )


def _with_error(status: VolumeStatus, error: VolumeErrorKind) -> VolumeStatus:
    return status.model_copy(update={"errors": [*status.errors, error]})


def _unreachable(status: VolumeStatus, detail: str | None) -> VolumeStatus:
    """Return *status* for a host that dropped once the volume was checked."""
    return VolumeStatus.from_diagnostics(
        slug=status.slug,
        config=status.config,
        ssh_endpoint_status=SshEndpointStatus.from_diagnostics(
            slug=status.ssh_endpoint_status.slug,
            diagnostics=SshEndpointDiagnostics(ssh_reachable=False, ssh_error=detail),
        ),
        diagnostics=None,
    )


# These say already why the folder has no id.
_WITHOUT_SENTINEL_SRC = frozenset(
    {
        SourceEndpointErrorKind.SENTINEL_NOT_FOUND,
        SourceEndpointErrorKind.SENTINEL_UNREADABLE,
        SourceEndpointErrorKind.IN_PLACE_SNAPSHOTS_NOT_SET_UP,
        SourceEndpointErrorKind.VOLUME_INACTIVE,
    },
)
_WITHOUT_SENTINEL_DST = frozenset(
    {
        DestinationEndpointErrorKind.SENTINEL_NOT_FOUND,
        DestinationEndpointErrorKind.SENTINEL_UNREADABLE,
        DestinationEndpointErrorKind.IN_PLACE_SNAPSHOTS_NOT_SET_UP,
        DestinationEndpointErrorKind.VOLUME_INACTIVE,
    },
)


def source_with_conflicts(
    status: SourceEndpointStatus,
    findings: IdentityFindings,
) -> SourceEndpointStatus:
    """Return *status* with an error when its folder is not the one of the lock."""
    if (
        status.endpoint_slug not in findings.endpoint_conflicts
        or not _WITHOUT_SENTINEL_SRC.isdisjoint(status.errors)
    ):
        return status
    errors = [*status.errors, SourceEndpointErrorKind.ID_CONFLICT]
    return status.model_copy(update={"errors": errors})


def destination_with_conflicts(
    status: DestinationEndpointStatus,
    findings: IdentityFindings,
) -> DestinationEndpointStatus:
    """
    Return *status* with an error when it is not the destination of the lock.

    Its folder is another one, or its syncs would make it the copy of something else.
    """
    slug = status.endpoint_slug
    has_own_error = not _WITHOUT_SENTINEL_DST.isdisjoint(status.errors)
    errors = [
        *(
            [DestinationEndpointErrorKind.ID_CONFLICT]
            if slug in findings.endpoint_conflicts and not has_own_error
            else []
        ),
        *(
            [DestinationEndpointErrorKind.SOURCE_CONFLICT]
            if slug in findings.source_conflicts
            else []
        ),
    ]
    return status.model_copy(update={"errors": [*status.errors, *errors]})
