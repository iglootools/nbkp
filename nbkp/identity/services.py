"""Which place on a service a sync found, next to the one that the lock has for it."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass

from nbkp.config import (
    BaseSyncConfig,
    Config,
    RcloneSyncConfig,
    RepositoryService,
    RepositorySyncConfig,
    SyncSlug,
)
from nbkp.identity.cloud import FolderLook, folder_of, tell_folder, tell_together
from nbkp.identity.places import FoundPlace, compare_id
from nbkp.lockfile import (
    CloudFolder,
    EndSlug,
    FolderSlug,
    Lock,
    Repository,
    RepositoryId,
)
from nbkp.syncengine.service import ServiceAnswer


@dataclass(frozen=True)
class RepositoryLook:
    """Which repository is at the address of a sync."""

    sync_slug: SyncSlug
    end: Repository
    address: str
    found: FoundPlace[RepositoryId]

    @property
    def is_mistake(self) -> bool:
        """Return ``False``: what is another repository can always be meant."""
        return False


type ServiceLook = FolderLook | RepositoryLook


def repository_of(sync: RepositorySyncConfig, config: Config) -> Repository:
    """Return the repository that *sync* backs up to."""
    return Repository(config.service_of(sync, RepositoryService).slug)


def source_end(sync: BaseSyncConfig, config: Config) -> FolderSlug | None:
    """Return what *sync* copies from, if it is something that can have an id."""
    slug = config.source_slug(sync)
    if slug is None and isinstance(sync, RcloneSyncConfig):
        return folder_of(sync, config)
    return slug


def destination_end(sync: BaseSyncConfig, config: Config) -> EndSlug | None:
    """
    Return what has the sources of *sync*, if it is something that can have an id.

    For a repository on a volume, it is the sync endpoint.
    """
    slug = config.destination_slug(sync)
    return slug if slug is not None else service_end(sync, config)


def service_end(
    sync: BaseSyncConfig,
    config: Config,
) -> CloudFolder | Repository | None:
    """Return what *sync* uses on a service, if it is something that can have an id."""
    match sync:
        case RcloneSyncConfig():
            return folder_of(sync, config)
        case RepositorySyncConfig():
            return repository_of(sync, config)
        case _:
            return None


def tell_service(
    sync: BaseSyncConfig,
    answer: ServiceAnswer,
    before: Collection[ServiceLook],
    config: Config,
    lock: Lock,
) -> ServiceLook | None:
    """
    Return which place *sync* found, if its service said it in *answer*.

    *before* has what other syncs found, as two remotes can lead to one folder.
    """
    match sync:
        case RcloneSyncConfig() if answer.sentinel is not None:
            folders = [look for look in before if isinstance(look, FolderLook)]
            return tell_folder(sync, [answer.sentinel], folders, config, lock)
        case RepositorySyncConfig() if answer.repository_id is not None:
            repository = repository_of(sync, config)
            locked = lock.repositories.get(repository)
            return RepositoryLook(
                sync.slug,
                repository,
                config.repository_address(config.service_of(sync, RepositoryService)),
                compare_id(
                    answer.repository_id,
                    locked.repository_id if locked is not None else None,
                ),
            )
        case _:
            return None


def tell_all(
    looks: Sequence[ServiceLook],
    config: Config,
    lock: Lock,
) -> list[ServiceLook]:
    """Return *looks* once all the places are known."""
    folders = [look for look in looks if isinstance(look, FolderLook)]
    return [
        *tell_together(folders, config, lock),
        *(look for look in looks if isinstance(look, RepositoryLook)),
    ]
