"""What ``syncs init`` finds in the folders on cloud services, and marking them."""

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from enum import StrEnum, auto

from nbkp.config import Config, RcloneSyncConfig, SyncSlug, VolumeSlug
from nbkp.credentials import CredentialError, CredentialFn
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints, location_excluded
from nbkp.syncengine.host import host_volume
from nbkp.syncengine.rclone.check import FolderCheck, check_folder, mark_folder
from nbkp.syncengine.rclone.engine import remote_path
from nbkp.syncengine.rclone.mega import MegaReachability
from nbkp.syncengine.service import RefusalKind, ServiceAnswer, ServiceState


class FolderInitKind(StrEnum):
    """What there was to do about the folder of a sync on a service."""

    THERE = auto()
    """Its sentinel names the sync already."""
    NOT_MARKED = auto()
    """It would be marked."""
    MARKED = auto()
    HAS_FILES = auto()
    """Nothing says whose files are there, and a run deletes what its source lacks."""
    HIDES_NAMES = auto()
    """It has names that rclone cannot decrypt, as with another password."""
    OF_ANOTHER_SYNC = auto()
    UNREADABLE = auto()
    """nbkp does not understand its sentinel."""
    NO_ANSWER = auto()
    """The service, or the host of the sync, is not there now."""
    NO_CREDENTIAL = auto()
    REFUSED = auto()
    """The service said no, or a configuration file cannot be used."""


_DONE = frozenset(
    {
        FolderInitKind.THERE,
        FolderInitKind.NOT_MARKED,
        FolderInitKind.MARKED,
        FolderInitKind.NO_ANSWER,
    },
)


@dataclass(frozen=True)
class FolderInit:
    """What ``syncs init`` found, or did, about the folder of one sync."""

    sync_slug: SyncSlug
    folder: str
    """As rclone takes it: ``remote:path``."""
    kind: FolderInitKind
    detail: str = ""
    """Why it failed or, for a folder of another sync, which one."""
    names: tuple[str, ...] = ()
    """What the folder holds."""
    credential_error: CredentialError | None = None


@dataclass(frozen=True)
class Adoption:
    """Which folders a person says are the right ones, whatever they hold."""

    with_files: bool = False
    """Every folder with files and no sentinel."""
    syncs: frozenset[SyncSlug] = frozenset()
    """The syncs that get their folder, even from another one."""


def folders_failed(results: Sequence[FolderInit]) -> bool:
    """Return whether something is left that nbkp cannot do."""
    return any(result.kind not in _DONE for result in results)


def syncs_to_mark(
    config: Config,
    volumes: Collection[VolumeSlug],
) -> list[RcloneSyncConfig]:
    """Return the enabled syncs that write from one of *volumes* to a cloud folder."""
    return [
        sync
        for sync in config.syncs.values()
        if isinstance(sync, RcloneSyncConfig)
        and sync.enabled
        and sync.source is not None
        and config.sync_endpoints[sync.source].volume in volumes
    ]


def init_folders(
    config: Config,
    resolved: ResolvedEndpoints,
    syncs: Collection[RcloneSyncConfig],
    *,
    apply: bool,
    adoption: Adoption,
    credential_fn: CredentialFn,
    on_start: Callable[[SyncSlug], None] = lambda _: None,
    on_end: Callable[[FolderInit], None] = lambda _: None,
    run: VolumeCommandRunner = run_on_volume,
) -> list[FolderInit]:
    """Look at the folder of each of *syncs*, and mark it with *apply*."""
    mega = MegaReachability()

    def init(sync: RcloneSyncConfig) -> FolderInit:
        on_start(sync.slug)
        result = _init(
            sync,
            config,
            resolved,
            apply=apply,
            adoption=adoption,
            credential_fn=credential_fn,
            run=run,
            mega=mega,
        )
        on_end(result)
        return result

    return [init(sync) for sync in syncs]


def _init(
    sync: RcloneSyncConfig,
    config: Config,
    resolved: ResolvedEndpoints,
    *,
    apply: bool,
    adoption: Adoption,
    credential_fn: CredentialFn,
    run: VolumeCommandRunner,
    mega: MegaReachability,
) -> FolderInit:
    folder = remote_path(sync, config)
    if location_excluded(host_volume(sync, config), resolved):
        return FolderInit(sync.slug, folder, FolderInitKind.NO_ANSWER)
    try:
        check = check_folder(
            sync,
            config,
            resolved,
            credential_fn=credential_fn,
            run=run,
            mega=mega,
        )
        names = _own_names(check.names)
        kind = folder_init_kind(
            check,
            has_files=bool(names),
            adopts=sync.slug in adoption.syncs,
            adopts_files=adoption.with_files,
        )
        if not (apply and kind is FolderInitKind.NOT_MARKED):
            return FolderInit(sync.slug, folder, kind, check.answer.detail, names)
        answer = mark_folder(
            sync,
            config,
            resolved,
            credential_fn=credential_fn,
            run=run,
            mega=mega,
        )
    except CredentialError as e:
        kind = FolderInitKind.NO_CREDENTIAL
        return FolderInit(sync.slug, folder, kind, credential_error=e)
    return FolderInit(sync.slug, folder, _marked_kind(answer), answer.detail)


def _own_names(names: Sequence[str]) -> tuple[str, ...]:
    """Return *names* less those that nbkp makes, and that no sync touches."""
    return tuple(name for name in names if not name.startswith(".nbkp-"))


def folder_init_kind(
    check: FolderCheck,
    *,
    has_files: bool,
    adopts: bool,
    adopts_files: bool,
) -> FolderInitKind:
    """
    Return what to do about a folder in which *check* found *has_files*.

    *adopts* says that a person gives it to the sync, and *adopts_files* that they do
    with every folder that has files and no sentinel.
    """
    match check.answer.state, check.answer.refusal:
        case ServiceState.READY, _:
            return FolderInitKind.THERE
        case ServiceState.NO_ANSWER, _:
            return FolderInitKind.NO_ANSWER
        case ServiceState.FOLDER_NOT_MARKED, _ if adopts:
            return FolderInitKind.NOT_MARKED
        case ServiceState.FOLDER_NOT_MARKED, RefusalKind.SENTINEL_OF_ANOTHER_SYNC:
            return FolderInitKind.OF_ANOTHER_SYNC
        case ServiceState.FOLDER_NOT_MARKED, RefusalKind.SENTINEL_UNREADABLE:
            return FolderInitKind.UNREADABLE
        case ServiceState.FOLDER_NOT_MARKED, _ if check.hides_names:
            return FolderInitKind.HIDES_NAMES
        case ServiceState.FOLDER_NOT_MARKED, _ if has_files and not adopts_files:
            return FolderInitKind.HAS_FILES
        case ServiceState.FOLDER_NOT_MARKED, _:
            return FolderInitKind.NOT_MARKED
        case _:
            return FolderInitKind.REFUSED


def _marked_kind(answer: ServiceAnswer) -> FolderInitKind:
    """Return what became of a folder, from what a check says once it was marked."""
    match answer.state:
        case ServiceState.READY:
            return FolderInitKind.MARKED
        case ServiceState.NO_ANSWER:
            return FolderInitKind.NO_ANSWER
        case _:
            return FolderInitKind.REFUSED
