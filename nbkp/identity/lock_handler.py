"""Keeping ``nbkp.lock`` in line with the config and the drives."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from nbkp.config import Config, RcloneSyncConfig, SyncSlug
from nbkp.credentials import CredentialError, CredentialFn
from nbkp.identity.cloud import FolderLook, tell_folder
from nbkp.identity.lock_update import (
    Forgotten,
    Leftovers,
    LockUpdate,
    forgotten,
    leftovers,
    prune,
    update,
)
from nbkp.identity.look import AWAY, Surroundings, VolumeLook, look_at_volumes
from nbkp.identity.scope import Scope
from nbkp.lockfile import Lock, read_lock_file, write_lock_file
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints, location_excluded
from nbkp.syncengine.host import host_volume
from nbkp.syncengine.rclone.check import check_service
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


@dataclass(frozen=True)
class FolderAnswer:
    """What the service of a cloud sync said."""

    sync_slug: SyncSlug
    look: FolderLook | None = None
    """Which folder it has, if its service said it."""
    answer: ServiceAnswer = SERVICE_READY
    credential_error: CredentialError | None = None

    @property
    def is_refused(self) -> bool:
        """Return whether it is there, and could not be looked at."""
        return self.look is None and self.answer.state is not ServiceState.NO_ANSWER


@dataclass(frozen=True)
class LockResult:
    """What was found, and what the lock became."""

    looks: tuple[VolumeLook, ...]
    folders: tuple[FolderAnswer, ...]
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
            or any(folder.is_refused for folder in self.folders)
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
    on_folder: Callable[[SyncSlug], None] = lambda _: None,
    run: VolumeCommandRunner = run_on_volume,
) -> LockResult:
    """
    Record what is on drives and in cloud folders, apart from what conflicts.

    The drives must be mounted, with their paths in *config*. Raises
    :class:`~nbkp.lockfile.LockFileError`.
    """
    former = read_lock_file(request.lock_file)
    lock = Lock() if request.is_reset else former
    around = Surroundings(config, resolved, request.scope, lock, run=run)
    looks = list(look_at_volumes(around))
    folders = _look_at_folders(around, credential_fn, on_folder)
    found = [folder.look for folder in folders if folder.look is not None]
    done = update(config, lock, looks, request.scope, found)
    if done.lock != former and not request.dry_run:
        write_lock_file(request.lock_file, done.lock)
    lost = forgotten(former, done.lock) if request.is_reset else Forgotten((), ())
    conflicts = {look.sync_slug: look for look in done.folders}
    return LockResult(
        tuple(looks),
        tuple(
            replace(folder, look=conflicts.get(folder.sync_slug, folder.look))
            for folder in folders
        ),
        done,
        lost,
    )


def _look_at_folders(
    around: Surroundings,
    credential_fn: CredentialFn,
    on_start: Callable[[SyncSlug], None],
) -> list[FolderAnswer]:
    """Return what is in the folder of each cloud sync, in turn."""
    mega = MegaReachability()
    done: list[FolderAnswer] = []
    for sync in around.scope.cloud_syncs:
        on_start(sync.slug)
        before = [folder.look for folder in done if folder.look is not None]
        done.append(_look_at_folder(sync, before, around, credential_fn, mega))
    return done


def _look_at_folder(
    sync: RcloneSyncConfig,
    before: Sequence[FolderLook],
    around: Surroundings,
    credential_fn: CredentialFn,
    mega: MegaReachability,
) -> FolderAnswer:
    config = around.config
    if location_excluded(host_volume(sync, config), around.resolved):
        return FolderAnswer(sync.slug, answer=ServiceAnswer(ServiceState.NO_ANSWER))
    try:
        answer = check_service(
            sync,
            config,
            around.resolved,
            credential_fn=credential_fn,
            run=around.run,
            mega=mega,
        )
    except CredentialError as e:
        return FolderAnswer(sync.slug, credential_error=e)
    look = (
        tell_folder(sync, [answer.sentinel], before, config, around.lock)
        if answer.sentinel is not None
        else None
    )
    return FolderAnswer(sync.slug, look, answer)
