"""The sentences about what nbkp can tell of two syncs in one folder on a service."""

from nbkp.config import SyncSlug
from nbkp.syncengine.rclone.sharing import Sharing, SharingKind


def sharing_reason(sharing: Sharing, other: SyncSlug) -> str:
    """Return why *other* may, or may not, be left in the same folder."""
    match sharing.kind:
        case SharingKind.SEPARATE:
            return f"no file can pass the filters of both this sync and {other}"
        case SharingKind.OVERLAPPING if sharing.same_as:
            return (
                f"this sync would write {sharing.detail!r} and {other}"
                f" {sharing.same_as!r}, for example, which are one file where the"
                " storage ignores case or how accents are encoded. If only the case"
                " differs, --ignore-case in the options of both has the filters ignore"
                " it too"
            )
        case SharingKind.OVERLAPPING:
            return (
                f"this sync and {other} would delete or overwrite each other's files:"
                f" the filters of both let {sharing.detail!r} through, for example"
            )
        case SharingKind.NOT_IN_CONFIG:
            return (
                f"{other} is no sync of this config that writes to a cloud folder, so"
                " nbkp cannot compare the filters"
            )
        case SharingKind.UNREADABLE:
            return (
                f"nbkp cannot compare this sync with {other}, as it does not know all"
                f" that {sharing.detail!r} does"
            )
        case SharingKind.TOO_COMPLEX:
            return f"the filters of this sync and {other} are too complex to compare"
