"""Keeping ``nbkp.lock`` in line with the config and the drives."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from nbkp.config import Config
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
from nbkp.remote.endpoints import ResolvedEndpoints


@dataclass(frozen=True)
class LockRequest:
    """What a person asks for."""

    lock_file: Path
    scope: Scope
    is_reset: bool = False
    """Start from an empty lock."""
    dry_run: bool = False


@dataclass(frozen=True)
class LockResult:
    """What was found, and what the lock became."""

    looks: tuple[VolumeLook, ...]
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
        return not (self.refused or self.update.has_conflicts)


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
    on_look: Callable[[VolumeLook], None] = lambda _: None,
    run: VolumeCommandRunner = run_on_volume,
) -> LockResult:
    """
    Record what is on the drives, apart from what conflicts with the lock.

    The drives must be mounted, with their paths in *config*. Raises
    :class:`~nbkp.lockfile.LockFileError`.
    """
    former = read_lock_file(request.lock_file)
    lock = Lock() if request.is_reset else former
    looks: list[VolumeLook] = []
    for look in look_at_volumes(
        Surroundings(config, resolved, request.scope, lock, run=run),
    ):
        looks.append(look)
        on_look(look)
    done = update(config, lock, looks, request.scope)
    if done.lock != former and not request.dry_run:
        write_lock_file(request.lock_file, done.lock)
    lost = forgotten(former, done.lock) if request.is_reset else Forgotten((), ())
    return LockResult(tuple(looks), done, lost)
