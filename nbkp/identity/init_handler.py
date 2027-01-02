"""Giving an id to what the options of ``nbkp init`` name."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from nbkp.config import Config, SyncSlug, VolumeSlug
from nbkp.credentials import CredentialFn
from nbkp.identity.folders import (
    CAN_BE_MARKED,
    FolderInit,
    FolderInitKind,
    FolderSetup,
    folders_failed,
    init_folders,
)
from nbkp.identity.init_volumes import Consent, VolumeInit, init_failed, init_volumes
from nbkp.identity.look import AWAY, Surroundings
from nbkp.identity.scope import Scope
from nbkp.identity.script import StepOutcome
from nbkp.lockfile import read_lock_file
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints


@dataclass(frozen=True)
class InitRequest:
    """What a person asks for."""

    lock_file: Path
    scope: Scope
    everything: bool = False
    """See to all that has no id, and not only show it."""
    only_shows: bool = False
    dry_run: bool = False
    existing_files: bool = False
    """Destinations that have files already get an id too."""
    system_disk: tuple[VolumeSlug, ...] = ()
    """The volumes that are meant to be on the disk of the system."""
    platform: str | None = None
    """That of the machine nbkp runs on."""

    @property
    def writes(self) -> bool:
        """Return whether anything is written."""
        return not (self.only_shows or self.dry_run)


@dataclass(frozen=True)
class InitObserver:
    """Who is told of each result as soon as there is one."""

    on_volume: Callable[[VolumeInit], None] = lambda _: None
    on_folder_start: Callable[[SyncSlug], None] = lambda _: None
    on_folder: Callable[[FolderInit], None] = lambda _: None


@dataclass(frozen=True)
class InitResult:
    """What was found, and what became of it."""

    volumes: tuple[VolumeInit, ...]
    folders: tuple[FolderInit, ...]

    def is_done(self, *, can_wait: bool = False) -> bool:
        """
        Return whether nothing is left that nbkp cannot do, or not without a name.

        With *can_wait*, apart from what only waits for a person to look at it.
        """
        return not (
            init_failed(self.volumes, can_wait=can_wait)
            or folders_failed(self.folders, can_wait=can_wait)
        )

    @property
    def has_changes(self) -> bool:
        """Return whether something is created now, or can be."""
        return any(
            place.has_changes or place.left_out is not None
            for volume in self.volumes
            for place in volume.places
        ) or any(folder.kind in CAN_BE_MARKED for folder in self.folders)

    @property
    def wrote(self) -> bool:
        """Return whether something was created."""
        written = {StepOutcome.CREATED, StepOutcome.UPDATED}
        return any(
            step.outcome in written for volume in self.volumes for step in volume.steps
        ) or any(folder.kind is FolderInitKind.MARKED for folder in self.folders)

    @property
    def skips_some(self) -> bool:
        """Return whether a drive or a service is not there now."""
        return any(volume.kind in AWAY for volume in self.volumes) or any(
            folder.kind is FolderInitKind.NO_ANSWER for folder in self.folders
        )


def init_places(
    request: InitRequest,
    config: Config,
    resolved: ResolvedEndpoints,
    *,
    credential_fn: CredentialFn,
    observer: InitObserver | None = None,
    run: VolumeCommandRunner = run_on_volume,
) -> InitResult:
    """
    Look at all that *request* is about and, unless it only shows it, prepare it.

    The drives must be mounted, with their paths in *config*. The lock file is only
    read, and raises :class:`~nbkp.lockfile.LockFileError`.
    """
    observer = observer if observer is not None else InitObserver()
    lock = read_lock_file(request.lock_file)
    volumes = init_volumes(
        Surroundings(
            config,
            resolved,
            request.scope,
            lock,
            system_disk=request.system_disk,
            platform=request.platform,
            run=run,
        ),
        apply=request.writes,
        consent=Consent(existing_files=request.existing_files),
        on_result=observer.on_volume,
    )
    folders = init_folders(
        FolderSetup(
            config,
            resolved,
            request.scope,
            lock,
            credential_fn,
            apply=request.writes,
            existing_files=request.existing_files,
            run=run,
        ),
        on_start=observer.on_folder_start,
        on_end=observer.on_folder,
    )
    return InitResult(tuple(volumes), tuple(folders))
