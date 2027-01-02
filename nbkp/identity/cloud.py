"""Which cloud folder a sync found, next to the one that the lock has for its path."""

import posixpath
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from uuid import UUID

from nbkp.config import BaseSyncConfig, Config, RcloneSyncConfig, ServiceSlug, SyncSlug
from nbkp.identity.places import FoundPlace, identify
from nbkp.lockfile import CloudFolder, EndSlug, Lock
from nbkp.syncengine.rclone.check import sentinel_name
from nbkp.syncengine.rclone.engine import is_export, remote_path, service_of
from nbkp.syncengine.rclone.sharing import (
    Sharing,
    can_share,
    compare_syncs,
    exports_of,
)


@dataclass(frozen=True)
class FolderLook:
    """What is in the cloud folder of a sync."""

    sync_slug: SyncSlug
    folder: CloudFolder
    address: str
    """As rclone takes it: ``remote:path``."""
    sentinel: str
    """The name of the sentinel that the sync needs there."""
    found: FoundPlace
    unshareable: tuple[tuple[SyncSlug, Sharing], ...] = ()
    """The other syncs that write there, and cannot together with this one."""

    @property
    def is_conflict(self) -> bool:
        """Return whether the sync may not use the folder before a person handled it."""
        return self.found.is_conflict or bool(self.unshareable)


def folder_of(sync: RcloneSyncConfig, config: Config) -> CloudFolder:
    """Return the cloud folder that *sync* writes to, or reads from."""
    # Not without a leading slash, which leads elsewhere on a service such as SFTP.
    path = posixpath.normpath(sync.path) if sync.path else ""
    return CloudFolder(ServiceSlug(service_of(sync, config).slug), path)


def source_end(sync: BaseSyncConfig, config: Config) -> EndSlug | None:
    """Return what *sync* copies from, if it is something that can have an id."""
    slug = config.source_slug(sync)
    if slug is None and isinstance(sync, RcloneSyncConfig):
        return folder_of(sync, config)
    return slug


def destination_end(sync: BaseSyncConfig, config: Config) -> EndSlug | None:
    """Return what *sync* copies to, if it is something that can have an id."""
    slug = config.destination_slug(sync)
    if slug is None and isinstance(sync, RcloneSyncConfig):
        return folder_of(sync, config)
    return slug


def tell_folder(
    sync: RcloneSyncConfig,
    sentinels: Sequence[str],
    before: Collection[FolderLook],
    config: Config,
    lock: Lock,
) -> FolderLook:
    """
    Return which folder *sync* found, from what its *sentinels* say.

    *before* has the folders that other syncs found, as two remotes can lead to one.
    """
    folder = folder_of(sync, config)
    locked = lock.end(folder)
    look = FolderLook(
        sync.slug,
        folder,
        remote_path(sync, config),
        sentinel_name(sync, config),
        identify(sentinels, locked.id if locked is not None else None, ()),
    )
    return _next_to(look, before, config, lock)


def tell_together(
    looks: Sequence[FolderLook],
    config: Config,
    lock: Lock,
) -> list[FolderLook]:
    """
    Return *looks* once all the folders are known.

    Until then, the first of two syncs that found one folder does not know of the other.
    """
    return [_next_to(look, looks, config, lock) for look in looks]


def _next_to(
    look: FolderLook,
    others: Collection[FolderLook],
    config: Config,
    lock: Lock,
) -> FolderLook:
    """Return *look* with the syncs that cannot write there together with its own."""
    sync = config.syncs[look.sync_slug]
    if not isinstance(sync, RcloneSyncConfig):
        return look
    ids = {
        **{other: place.id for other, place in lock.cloud_folders.items()},
        **{other.folder: other.found.found_id for other in others},
    }
    unshareable = _unshareable(sync, look.folder, look.found.found_id, ids, config)
    return replace(look, unshareable=unshareable)


def _unshareable(
    sync: RcloneSyncConfig,
    folder: CloudFolder,
    found_id: UUID | None,
    ids: dict[CloudFolder, UUID | None],
    config: Config,
) -> tuple[tuple[SyncSlug, Sharing], ...]:
    """Return those that write to the same folder, and may not together with *sync*."""
    if not is_export(sync, config):
        return ()
    return tuple(
        (other.slug, compare_syncs(sync, other, config))
        for other in exports_of(config)
        if other.slug != sync.slug
        and (
            (elsewhere := folder_of(other, config)) == folder
            or (found_id is not None and ids.get(elsewhere) == found_id)
        )
        and not can_share(sync, other, config)
    )
