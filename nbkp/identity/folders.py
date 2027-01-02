"""What ``nbkp init`` finds in the folders on cloud services, and marking them."""

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum, auto

from nbkp.config import Config, RcloneSyncConfig, SyncSlug
from nbkp.credentials import CredentialError, CredentialFn
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints, location_excluded
from nbkp.syncengine.host import host_volume
from nbkp.syncengine.rclone.check import FolderCheck, check_folder, mark_folder
from nbkp.syncengine.rclone.engine import remote_path
from nbkp.syncengine.rclone.mega import MegaReachability
from nbkp.syncengine.rclone.sharing import Sharing, can_share, compare_syncs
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
    CAN_BE_SHARED = auto()
    """It has other syncs, and this one can write there too."""
    SHARED_UNSAFELY = auto()
    """It has this sync and another, which cannot both write there."""
    UNREADABLE = auto()
    """nbkp does not understand its sentinel."""
    NO_ANSWER = auto()
    """The service, or the host of the sync, is not there now."""
    NO_CREDENTIAL = auto()
    REFUSED = auto()
    """The service said no, or a configuration file cannot be used."""


CAN_BE_MARKED = frozenset(
    {
        FolderInitKind.NOT_MARKED,
        FolderInitKind.MARKED,
        FolderInitKind.HAS_FILES,
        FolderInitKind.CAN_BE_SHARED,
    },
)
"""The folders that are marked now, or can be."""

_DONE = frozenset(
    {
        FolderInitKind.THERE,
        FolderInitKind.NOT_MARKED,
        FolderInitKind.MARKED,
        FolderInitKind.NO_ANSWER,
    },
)
_WAITING = frozenset({FolderInitKind.HAS_FILES, FolderInitKind.CAN_BE_SHARED})
"""Those that only wait for a person to look at them."""


@dataclass(frozen=True)
class FolderInit:
    """What ``nbkp init`` found, or did, about the folder of one sync."""

    sync_slug: SyncSlug
    folder: str
    """As rclone takes it: ``remote:path``."""
    kind: FolderInitKind
    detail: str = ""
    """Why it failed or, for a folder of another sync, which one."""
    names: tuple[str, ...] = ()
    """What the folder holds."""
    shared_with: tuple[SyncSlug, ...] = ()
    """The other syncs that have the folder too, or would once it is marked."""
    unshareable: tuple[tuple[SyncSlug, Sharing], ...] = ()
    """Those that cannot share it with this one, and why: they lose it once marked."""
    hides_names: bool = False
    """Whether it has names that rclone cannot decrypt."""
    credential_error: CredentialError | None = None


@dataclass(frozen=True)
class Acknowledged:
    """Which folders a person says are the right ones, although they have files."""

    shared: bool = False
    """Every folder that can be shared with the syncs that have it."""
    existing_files: bool = False
    """Every folder with files and no sentinel."""
    syncs: frozenset[SyncSlug] = frozenset()
    """The syncs that a person named, which can also get the folder of a sync that the
    config does not have."""


def folders_failed(results: Sequence[FolderInit], *, can_wait: bool = False) -> bool:
    """
    Return whether something is left that nbkp cannot do, or not without a name.

    With *can_wait*, not what only waits for a person to look at it.
    """
    done = _DONE | _WAITING if can_wait else _DONE
    return any(result.kind not in done for result in results)


def init_folders(
    config: Config,
    resolved: ResolvedEndpoints,
    syncs: Collection[RcloneSyncConfig],
    *,
    apply: bool,
    acknowledged: Acknowledged,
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
            acknowledged=acknowledged,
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
    acknowledged: Acknowledged,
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
        others = [owner for owner in check.owners if owner != sync.slug]
        sharing = tuple(o for o in others if can_share(sync, o, config))
        unshareable = tuple(
            (o, compare_syncs(sync, o, config)) for o in others if o not in sharing
        )
        kind = folder_init_kind(
            check,
            has_files=bool(names),
            shares=not unshareable,
            is_named=sync.slug in acknowledged.syncs,
            is_free=not any(other in config.syncs for other, _ in unshareable),
            shares_all=acknowledged.shared,
            existing_files=acknowledged.existing_files,
        )
        found = FolderInit(
            sync.slug,
            folder,
            kind,
            check.answer.detail,
            names,
            shared_with=sharing,
            unshareable=unshareable,
            hides_names=check.hides_names,
        )
        if not (apply and kind is FolderInitKind.NOT_MARKED):
            return found
        answer = mark_folder(
            sync,
            config,
            resolved,
            shared_with=sharing,
            credential_fn=credential_fn,
            run=run,
            mega=mega,
        )
    except CredentialError as e:
        kind = FolderInitKind.NO_CREDENTIAL
        return FolderInit(sync.slug, folder, kind, credential_error=e)
    return replace(found, kind=_marked_kind(answer), detail=answer.detail)


def _own_names(names: Sequence[str]) -> tuple[str, ...]:
    """Return *names* less those that nbkp makes, and that no sync touches."""
    return tuple(name for name in names if not name.startswith(".nbkp-"))


def folder_init_kind(
    check: FolderCheck,
    *,
    has_files: bool,
    shares: bool,
    is_named: bool,
    is_free: bool,
    shares_all: bool,
    existing_files: bool,
) -> FolderInitKind:
    """
    Return what to do about a folder in which *check* found *has_files*.

    *shares* says whether the sync can share it with all those that have it, and
    *is_free* that those that it cannot share it with are not in the config. *is_named*
    says that a person named the sync, *shares_all* that they accept every folder that
    can be shared, and *existing_files* every one with files and no sentinel.
    """
    match check.answer.state, check.answer.refusal:
        case ServiceState.READY, _:
            return FolderInitKind.THERE
        case ServiceState.NO_ANSWER, _:
            return FolderInitKind.NO_ANSWER
        case ServiceState.FOLDER_NOT_MARKED, _ if is_named and is_free:
            return FolderInitKind.NOT_MARKED
        case ServiceState.FOLDER_NOT_MARKED, RefusalKind.SENTINEL_OF_ANOTHER_SYNC:
            if not shares:
                return FolderInitKind.OF_ANOTHER_SYNC
            return (
                FolderInitKind.NOT_MARKED
                if shares_all
                else FolderInitKind.CAN_BE_SHARED
            )
        case ServiceState.FOLDER_NOT_MARKED, RefusalKind.SENTINEL_SHARED_UNSAFELY:
            return FolderInitKind.SHARED_UNSAFELY
        case ServiceState.FOLDER_NOT_MARKED, RefusalKind.SENTINEL_UNREADABLE:
            return FolderInitKind.UNREADABLE
        case ServiceState.FOLDER_NOT_MARKED, _ if check.hides_names:
            return FolderInitKind.HIDES_NAMES
        case ServiceState.FOLDER_NOT_MARKED, _ if has_files and not existing_files:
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
