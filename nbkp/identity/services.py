"""Which place on a service a sync found, next to the one that the lock has for it."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass

from nbkp.config import (
    BaseSyncConfig,
    CommandSyncConfig,
    Config,
    GitSyncConfig,
    RcloneService,
    RcloneSyncConfig,
    RepositoryService,
    RepositorySyncConfig,
    ServiceSlug,
    SyncSlug,
)
from nbkp.identity.cloud import FolderLook, folder_of, tell_folder, tell_together
from nbkp.identity.places import FoundPlace, PlaceStatus, compare_id
from nbkp.lockfile import (
    CloudFolder,
    Commands,
    EndSlug,
    GitServer,
    Lock,
    OnService,
    PlaceSlug,
    Repository,
    RepositoryId,
    ServiceSource,
)
from nbkp.syncengine.rclone.engine import remote_path
from nbkp.syncengine.service import ServiceAnswer, ServiceState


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


@dataclass(frozen=True)
class AddressLook:
    """Where a source is that only its address tells from another."""

    sync_slug: SyncSlug
    end: ServiceSource | CloudFolder
    address: str
    locked_address: str | None
    """The one that the lock has, if it has one."""
    found: FoundPlace

    @property
    def service(self) -> ServiceSlug:
        """Return the service that it is on."""
        return self.end.service

    @property
    def is_mistake(self) -> bool:
        """Return ``False``: a source can always have moved."""
        return False


type ServiceLook = FolderLook | RepositoryLook | AddressLook


def repository_of(sync: RepositorySyncConfig, config: Config) -> Repository:
    """Return the repository that *sync* backs up to."""
    return Repository(config.service_of(sync, RepositoryService).slug)


def source_ends(sync: BaseSyncConfig, config: Config) -> tuple[PlaceSlug, ...]:
    """Return what *sync* copies from: most often one thing."""
    slug, on_service = config.source_slug(sync), service_end(sync, config)
    match sync:
        case _ if slug is not None:
            return (slug,)
        case GitSyncConfig():
            # The same server over https and ssh.
            return tuple(GitServer(h) for h in dict.fromkeys(u.host for u in sync.urls))
        case CommandSyncConfig():
            return (Commands(),)
        case _ if on_service is not None and not isinstance(on_service, Repository):
            return (on_service,)
        case _:
            return ()


def destination_end(sync: BaseSyncConfig, config: Config) -> EndSlug | None:
    """
    Return what has the sources of *sync*, if it is something that can have an id.

    For a repository on a volume, it is the sync endpoint.
    """
    slug = config.destination_slug(sync)
    return slug if slug is not None else service_end(sync, config)


def service_end(sync: BaseSyncConfig, config: Config) -> OnService | None:
    """Return what *sync* uses on a service, if it uses one."""
    service = config.service_slug(sync)
    match sync:
        case RcloneSyncConfig():
            return folder_of(sync, config)
        case RepositorySyncConfig():
            return repository_of(sync, config)
        case _ if service is not None:
            return ServiceSource(service)
        case _:
            return None


def address_of(sync: BaseSyncConfig, config: Config) -> str | None:
    """Return the address of what *sync* copies from, if nothing else tells it."""
    slug = config.service_slug(sync)
    if slug is None:
        return None
    match sync, config.services[slug]:
        case RcloneSyncConfig(), RcloneService(read_only=True):
            return remote_path(sync, config)
        case _, service:
            return service.server


def _tell_address(
    sync: BaseSyncConfig,
    address: str,
    config: Config,
    lock: Lock,
) -> AddressLook | None:
    end = service_end(sync, config)
    if end is None or isinstance(end, Repository):
        return None
    locked = lock.end(end)
    status = (
        PlaceStatus.NOT_LOCKED
        if locked is None
        else PlaceStatus.LOCKED
        if locked.address == address
        else PlaceStatus.ANOTHER
    )
    return AddressLook(
        sync.slug,
        end,
        address,
        locked.address if locked is not None else None,
        FoundPlace(status, locked.id if locked is not None else None),
    )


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
    address = address_of(sync, config)
    match sync:
        case _ if address is not None and answer.state is ServiceState.READY:
            return _tell_address(sync, address, config, lock)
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
        *(look for look in looks if not isinstance(look, FolderLook)),
    ]
