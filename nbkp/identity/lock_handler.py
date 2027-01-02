"""Keeping ``nbkp.lock`` in line with the config and the drives."""

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from nbkp.config import (
    BaseSyncConfig,
    Config,
    RepositorySyncConfig,
    SyncSlug,
    VolumeSlug,
)
from nbkp.credentials import CredentialError, CredentialFn
from nbkp.identity.drives import look_closely
from nbkp.identity.lock_update import (
    Forgotten,
    Leftovers,
    LockUpdate,
    forgotten,
    leftovers,
    prune,
    update,
)
from nbkp.identity.look import (
    AWAY,
    Surroundings,
    VolumeLook,
    VolumeLookKind,
)
from nbkp.identity.scope import Scope
from nbkp.identity.services import ServiceLook, tell_service
from nbkp.lockfile import Lock, read_lock_file, write_lock_file
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints, location_excluded
from nbkp.syncengine.engines import check_service
from nbkp.syncengine.rclone.mega import MegaReachability
from nbkp.syncengine.service import SERVICE_READY, ServiceAnswer, ServiceState


@dataclass(frozen=True)
class LockRequest:
    """What a person asks for."""

    lock_file: Path
    scope: Scope
    is_reset: bool = False
    """Start from an empty lock."""
    dry_run: bool = False
    platform: str | None = None
    """That of the machine nbkp runs on."""


@dataclass(frozen=True)
class ServiceResult:
    """What the service of a sync said."""

    sync_slug: SyncSlug
    look: ServiceLook | None = None
    """Which place it has there, if its service said it."""
    answer: ServiceAnswer = SERVICE_READY
    credential_error: CredentialError | None = None

    @property
    def is_refused(self) -> bool:
        """Return whether it is there, and could not be looked at."""
        return self.answer.state not in {ServiceState.READY, ServiceState.NO_ANSWER}


@dataclass(frozen=True)
class LockResult:
    """What was found, and what the lock became."""

    looks: tuple[VolumeLook, ...]
    services: tuple[ServiceResult, ...]
    update: LockUpdate
    forgotten: Forgotten
    """What a reset no longer has of the former lock."""

    @property
    def away(self) -> tuple[VolumeLook, ...]:
        """Return the volumes that are not there now."""
        return tuple(look for look in self.looks if look.kind in AWAY)

    @property
    def refused(self) -> tuple[VolumeLook, ...]:
        """Return the volumes that are there, and could not be looked at."""
        return tuple(
            look for look in self.looks if not look.places and look.kind not in AWAY
        )

    @property
    def is_done(self) -> bool:
        """Return whether nothing is left that a person has to handle."""
        return not (
            self.refused
            or any(service.is_refused for service in self.services)
            or self.update.has_conflicts
        )


def read_leftovers(lock_file: Path, config: Config) -> Leftovers:
    """
    Return what the file has and *config* does not.

    Raises :class:`~nbkp.lockfile.LockFileError`.
    """
    return leftovers(config, read_lock_file(lock_file))


def prune_lock(lock_file: Path, config: Config, *, dry_run: bool) -> Leftovers:
    """
    Remove from the file what *config* does not have, and return it.

    It needs no drive. Raises :class:`~nbkp.lockfile.LockFileError`.
    """
    lock = read_lock_file(lock_file)
    left = leftovers(config, lock)
    if left and not dry_run:
        write_lock_file(lock_file, prune(lock, left))
    return left


def update_lock(
    request: LockRequest,
    config: Config,
    resolved: ResolvedEndpoints,
    *,
    credential_fn: CredentialFn,
    on_service: Callable[[SyncSlug], None] = lambda _: None,
    run: VolumeCommandRunner = run_on_volume,
) -> LockResult:
    """
    Record what is on drives and on services, apart from what conflicts.

    The drives must be mounted, with their paths in *config*. Raises
    :class:`~nbkp.lockfile.LockFileError`.
    """
    former = read_lock_file(request.lock_file)
    lock = Lock() if request.is_reset else former
    around = Surroundings(
        config,
        resolved,
        request.scope,
        lock,
        platform=request.platform,
        run=run,
    )
    looks = list(look_closely(around))
    services = _look_at_services(around, looks, credential_fn, on_service)
    found = [service.look for service in services if service.look is not None]
    answered = [s.sync_slug for s in services if s.answer.state is ServiceState.READY]
    done = update(config, lock, looks, request.scope, found, answered=answered)
    if done.lock != former and not request.dry_run:
        write_lock_file(request.lock_file, done.lock)
    lost = forgotten(former, done.lock) if request.is_reset else Forgotten((), ())
    conflicts = {look.sync_slug: look for look in done.services}
    return LockResult(
        tuple(looks),
        tuple(
            replace(service, look=conflicts.get(service.sync_slug, service.look))
            for service in services
        ),
        done,
        lost,
    )


def _look_at_services(
    around: Surroundings,
    looks: Sequence[VolumeLook],
    credential_fn: CredentialFn,
    on_start: Callable[[SyncSlug], None],
) -> list[ServiceResult]:
    """Return what each sync has on its service, in turn."""
    mega = MegaReachability()
    there = {look.volume_slug for look in looks if look.kind is VolumeLookKind.READY}
    done: list[ServiceResult] = []
    for sync in around.scope.service_syncs:
        on_start(sync.slug)
        if _is_away(sync, around, there):
            away = ServiceAnswer(ServiceState.NO_ANSWER)
            done.append(ServiceResult(sync.slug, answer=away))
        else:
            before = [result.look for result in done if result.look is not None]
            done.append(_look_at_service(sync, before, around, credential_fn, mega))
    return done


def _is_away(
    sync: BaseSyncConfig,
    around: Surroundings,
    there: Collection[VolumeSlug],
) -> bool:
    """Return whether the host of *sync*, or the drive of its repository, is away."""
    config = around.config
    endpoint = (
        config.destination_endpoint(sync)
        if isinstance(sync, RepositorySyncConfig)
        else None
    )
    return location_excluded(
        config.volumes[config.endpoints_of(sync)[0].volume],
        around.resolved,
    ) or (endpoint is not None and endpoint.volume not in there)


def _look_at_service(
    sync: BaseSyncConfig,
    before: Sequence[ServiceLook],
    around: Surroundings,
    credential_fn: CredentialFn,
    mega: MegaReachability,
) -> ServiceResult:
    config = around.config
    try:
        answer = check_service(
            config.syncs[sync.slug],
            config,
            around.resolved,
            credential_fn=credential_fn,
            run=around.run,
            mega=mega,
        )
    except CredentialError as e:
        refused = ServiceAnswer(ServiceState.REFUSED)
        return ServiceResult(sync.slug, answer=refused, credential_error=e)
    look = tell_service(sync, answer, before, config, around.lock)
    return ServiceResult(sync.slug, look, answer)
