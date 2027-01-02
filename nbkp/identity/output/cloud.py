"""What ``nbkp init``, ``nbkp lock`` and preflight say of a cloud folder."""

from collections.abc import Sequence

from nbkp.fsprotocol import DESTINATION_SENTINEL, SOURCE_SENTINEL
from nbkp.identity.cloud import FolderLook
from nbkp.identity.places import PlaceStatus
from nbkp.lockfile import LOCK_FILE
from nbkp.syncengine.rclone.output import sharing_reason


def folder_conflict(look: FolderLook) -> str:
    """Return why a cloud folder is not the one of the lock, and what to do."""
    where, name_it = look.address, f"nbkp init --sync {look.sync_slug}"
    match look.found.status:
        case PlaceStatus.WITHOUT_ID:
            return (
                f"{where} has no id yet: see what is in it with {name_it} --dry-run."
                " If you gave it one, the path may be wrong, or something deleted"
                f" {look.sentinel}"
            )
        case PlaceStatus.LOST_ID:
            return (
                f"{where} has an id in {LOCK_FILE}, and none there: it is another"
                f" folder, or something deleted {look.sentinel}. If it is the right"
                f" one, give it an id with {name_it}"
            )
        case PlaceStatus.NOT_UNDERSTOOD:
            return (
                f"{where} has a {look.sentinel} that nbkp does not understand: somebody"
                " changed it, or a newer nbkp wrote it. If it is the right folder,"
                f" replace it with {name_it}"
            )
        case PlaceStatus.ANOTHER:
            return (
                f"{where} is not the one that the lock has: its id is"
                f" {look.found.found_id}. Correct the config. If it is meant to be"
                f" another one now, accept it with nbkp lock --sync {look.sync_slug}"
            )
        case PlaceStatus.TWO_IDS:
            return (
                f"{where} has one id in {SOURCE_SENTINEL} and another one in"
                f" {DESTINATION_SENTINEL}: delete the one that was copied there from"
                " elsewhere"
            )
        case _:
            return f"{where} could not be told from another folder"


def shared_unsafely_message(look: FolderLook) -> str:
    """Return why other syncs may not write to the same folder, and what to do."""
    others = ", ".join(other for other, _ in look.unshareable)
    why = "; ".join(sharing_reason(why, other) for other, why in look.unshareable)
    return (
        f"{look.address} is also the folder of {others}, and {why}. Give each a folder"
        " of its own, or change the filters so that no file passes those of both"
    )


def folder_conflicts(looks: Sequence[FolderLook]) -> list[str]:
    """Return a sentence for each thing that is wrong with the folders of *looks*."""
    return [
        f"{look.sync_slug}: {message}"
        for look in looks
        for message in (
            *([folder_conflict(look)] if look.found.is_conflict else []),
            *([shared_unsafely_message(look)] if look.unshareable else []),
        )
    ]
