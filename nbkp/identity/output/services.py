"""What ``nbkp lock`` and preflight say of what a sync has on its service."""

from collections.abc import Sequence

from nbkp.identity.cloud import FolderLook
from nbkp.identity.output.cloud import folder_conflict, folder_conflicts
from nbkp.identity.services import AddressLook, RepositoryLook, ServiceLook
from nbkp.lockfile import CloudFolder


def service_conflict(look: ServiceLook) -> str:
    """Return why it is not the one of the lock, and what to do."""
    match look:
        case FolderLook():
            return folder_conflict(look)
        case AddressLook(end=CloudFolder()) if look.locked_address is None:
            return (
                f"{look.address} had an id that nbkp wrote there, and its service is"
                " now read-only. If it is the same folder, accept it with nbkp lock"
                f" --service {look.service}"
            )
        case AddressLook():
            return (
                f"{look.end} is at {look.address}, and was at {look.locked_address}"
                " before. Correct the config. If it moved, and has the same data,"
                f" accept it with nbkp lock --service {look.service}. If it is another"
                " one, give it another name in the config"
            )
        case RepositoryLook():
            return (
                f"{look.address} is another repository than the one that the lock has:"
                f" its id is {look.found.found_id}. Correct the config. If you replaced"
                f" it, accept the new one with nbkp lock --service {look.end.service}"
            )


def service_conflicts(looks: Sequence[ServiceLook]) -> list[str]:
    """Return a sentence for each thing that is wrong with what *looks* found."""
    return [
        message
        for look in looks
        for message in (
            folder_conflicts([look])
            if isinstance(look, FolderLook)
            else [f"{look.sync_slug}: {service_conflict(look)}"]
        )
    ]


def unshareable_with(look: ServiceLook | None) -> list[str]:
    """Return the other syncs that may not write to the folder that *look* found."""
    unshareable = look.unshareable if isinstance(look, FolderLook) else ()
    return [other for other, _ in unshareable]
