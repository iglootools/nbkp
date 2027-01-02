"""What ``nbkp init`` finds in the folders on cloud services, and giving them an id."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum, auto
from uuid import uuid4

from nbkp.config import Config, RcloneSyncConfig, SyncSlug
from nbkp.credentials import CredentialError, CredentialFn
from nbkp.identity.cloud import FolderLook, folder_of, tell_folder
from nbkp.identity.places import PlaceStatus, identify
from nbkp.identity.scope import Scope
from nbkp.identity.services import destination_end
from nbkp.lockfile import Lock
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints, location_excluded
from nbkp.syncengine.host import host_volume
from nbkp.syncengine.rclone.check import FolderCheck, check_folder, mark_folder
from nbkp.syncengine.rclone.engine import is_export, remote_path
from nbkp.syncengine.rclone.mega import MegaReachability
from nbkp.syncengine.service import ServiceState


class FolderInitKind(StrEnum):
    """What there was to do about the folder of a sync on a service."""

    THERE = auto()
    """It has an id already."""
    NOT_MARKED = auto()
    """It would get one."""
    MARKED = auto()
    HAS_FILES = auto()
    """Nothing says whose files are there, and a run deletes what its source lacks."""
    HIDES_NAMES = auto()
    """It has names that rclone cannot decrypt, as with another password."""
    EMPTY = auto()
    """It is to be copied from, and there is nothing in it."""
    LOST_ID = auto()
    """The lock has an id for it, and there is none there."""
    NOT_UNDERSTOOD = auto()
    """nbkp does not understand its sentinel."""
    CONFLICT = auto()
    """It is not the one of the lock, or a mistake in the config."""
    NO_ANSWER = auto()
    """The service, or the host of the sync, is not there now."""
    NO_CREDENTIAL = auto()
    REFUSED = auto()
    """The service said no, or a configuration file cannot be used."""


CAN_BE_MARKED = frozenset(
    {FolderInitKind.NOT_MARKED, FolderInitKind.MARKED, FolderInitKind.HAS_FILES},
)
"""The folders that get an id now, or can."""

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
    """What ``nbkp init`` found, or did, about the folder of one sync."""

    sync_slug: SyncSlug
    folder: str
    """As rclone takes it: ``remote:path``."""
    kind: FolderInitKind
    look: FolderLook | None = None
    """Which folder it is, when its service said it."""
    detail: str = ""
    """Why it failed."""
    names: tuple[str, ...] = ()
    """What the folder holds."""
    hides_names: bool = False
    """Whether it has names that rclone cannot decrypt."""
    credential_error: CredentialError | None = None


def folders_failed(results: Sequence[FolderInit], *, can_wait: bool = False) -> bool:
    """
    Return whether something is left that nbkp cannot do, or not without a name.

    With *can_wait*, not what only waits for a person to look at it.
    """
    done = _DONE | {FolderInitKind.HAS_FILES} if can_wait else _DONE
    return any(result.kind not in done for result in results)


@dataclass(frozen=True)
class FolderSetup:
    """What every cloud folder is prepared with."""

    config: Config
    resolved: ResolvedEndpoints
    scope: Scope
    lock: Lock
    credential_fn: CredentialFn
    apply: bool
    existing_files: bool = False
    """A person says that the files of every folder may be there."""
    run: VolumeCommandRunner = run_on_volume
    mega: MegaReachability = field(default_factory=MegaReachability)


def init_folders(
    setup: FolderSetup,
    *,
    on_start: Callable[[SyncSlug], None] = lambda _: None,
    on_end: Callable[[FolderInit], None] = lambda _: None,
) -> list[FolderInit]:
    """Look at the folder of each cloud sync, and give it an id if it can have one."""
    results: list[FolderInit] = []
    # In turn: several syncs can have one folder, and so one id.
    for sync in setup.scope.cloud_syncs:
        on_start(sync.slug)
        before = [result.look for result in results if result.look is not None]
        result = _init(sync, before, setup)
        on_end(result)
        results.append(result)
    return results


def _init(
    sync: RcloneSyncConfig,
    before: Sequence[FolderLook],
    setup: FolderSetup,
) -> FolderInit:
    config, resolved = setup.config, setup.resolved
    folder = remote_path(sync, config)
    if location_excluded(host_volume(sync, config), resolved):
        return FolderInit(sync.slug, folder, FolderInitKind.NO_ANSWER)
    try:
        check = check_folder(
            sync,
            config,
            resolved,
            credential_fn=setup.credential_fn,
            run=setup.run,
            mega=setup.mega,
        )
        said = check.answer.sentinel
        if said is None:
            kind = _unanswered_kind(check.answer.state)
            return FolderInit(sync.slug, folder, kind, detail=check.answer.detail)
        look = tell_folder(sync, [said], before, config, setup.lock)
        names = tuple(n for n in check.names if not n.startswith(".nbkp-"))
        found = FolderInit(
            sync.slug,
            folder,
            folder_init_kind(
                look,
                has_files=bool(names),
                hides_names=check.hides_names,
                fills=is_export(sync, config),
                is_filled=_is_filled(sync, config),
                is_named=sync.slug in setup.scope.named_syncs,
                existing_files=setup.existing_files,
            ),
            look,
            names=names,
            hides_names=check.hides_names,
        )
        if not (setup.apply and found.kind is FolderInitKind.NOT_MARKED):
            return found
        return _mark(sync, found, check, before, setup)
    except CredentialError as e:
        kind = FolderInitKind.NO_CREDENTIAL
        return FolderInit(sync.slug, folder, kind, credential_error=e)


def _is_filled(sync: RcloneSyncConfig, config: Config) -> bool:
    """Return whether another sync copies to the folder that *sync* copies from."""
    folder = folder_of(sync, config)
    return any(destination_end(s, config) == folder for s in config.syncs.values())


def _mark(
    sync: RcloneSyncConfig,
    found: FolderInit,
    check: FolderCheck,
    before: Sequence[FolderLook],
    setup: FolderSetup,
) -> FolderInit:
    """Give the folder of *sync* an id, the one of its other sentinel if it has it."""
    config = setup.config
    own = folder_of(sync, config)
    here = [look.found.found_id for look in before if look.folder == own]
    other = identify([check.other_sentinel or ""], None, ()).found_id
    known = [i for i in (other, *here) if i is not None]
    answer = mark_folder(
        sync,
        config,
        setup.resolved,
        folder_id=known[0] if known else uuid4(),
        credential_fn=setup.credential_fn,
        run=setup.run,
        mega=setup.mega,
    )
    if answer.sentinel is None:
        kind = _unanswered_kind(answer.state)
        return replace(found, kind=kind, detail=answer.detail)
    look = tell_folder(sync, [answer.sentinel], before, config, setup.lock)
    is_there = look.found.found_id is not None
    kind = FolderInitKind.MARKED if is_there else FolderInitKind.REFUSED
    return replace(found, kind=kind, look=look)


def folder_init_kind(
    look: FolderLook,
    *,
    has_files: bool,
    hides_names: bool,
    fills: bool,
    is_filled: bool,
    is_named: bool,
    existing_files: bool,
) -> FolderInitKind:
    """
    Return what to do about a folder that is what *look* says.

    *fills* says that the sync copies to it, and *is_filled* that some sync does.
    *is_named* says that a person named the sync, and *existing_files* that they accept
    the files of every folder.
    """
    match look.found.status:
        case _ if look.unshareable:
            return FolderInitKind.CONFLICT
        case PlaceStatus.LOCKED | PlaceStatus.NOT_LOCKED:
            return FolderInitKind.THERE
        case PlaceStatus.WITHOUT_ID | PlaceStatus.LOST_ID | PlaceStatus.NOT_UNDERSTOOD:
            pass
        case _:
            return FolderInitKind.CONFLICT
    if not (fills or is_filled or has_files or hides_names):
        return FolderInitKind.EMPTY
    elif is_named:
        return FolderInitKind.NOT_MARKED
    elif look.found.status is PlaceStatus.LOST_ID:
        return FolderInitKind.LOST_ID
    elif look.found.status is PlaceStatus.NOT_UNDERSTOOD:
        return FolderInitKind.NOT_UNDERSTOOD
    elif hides_names:
        return FolderInitKind.HIDES_NAMES
    elif fills and has_files and not existing_files:
        return FolderInitKind.HAS_FILES
    else:
        return FolderInitKind.NOT_MARKED


def _unanswered_kind(state: ServiceState) -> FolderInitKind:
    """Return what to say of a folder whose sentinel was not looked at."""
    return (
        FolderInitKind.NO_ANSWER
        if state is ServiceState.NO_ANSWER
        else FolderInitKind.REFUSED
    )
