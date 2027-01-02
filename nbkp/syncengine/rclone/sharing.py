"""
Whether two syncs can write to the same folder on a service.

docs/internals.md, "Sharing a Folder on a Service".
"""

import re
from dataclasses import dataclass
from enum import StrEnum, auto

from nbkp.config import Config, RcloneSyncConfig, SyncSlug
from nbkp.syncengine.rclone.engine import filter_rules, is_export
from nbkp.syncengine.rclone.filters import (
    FilterRules,
    UnreadableFiltersError,
    find_common_file,
)

# What writes files under other names than those that the filters let through.
_CHANGES_NAMES = re.compile(
    r"--(backup-dir|name-transform|suffix(-keep-extension)?)(=|$)"
    r"|--ignore-case=(?!(true|false)$)",
)
_IGNORE_CASE = re.compile(r"--ignore-case(=(true|false))?")


class SharingKind(StrEnum):
    """What nbkp can tell about two syncs in one folder."""

    SEPARATE = auto()
    """No file can pass the filters of both: neither touches what the other wrote."""
    OVERLAPPING = auto()
    """Both would write, or delete, the file in the detail."""
    UNREADABLE = auto()
    """nbkp does not know all that the rule or the option in the detail does."""
    TOO_COMPLEX = auto()


@dataclass(frozen=True)
class Sharing:
    """What nbkp can tell about two syncs in one folder, and why."""

    kind: SharingKind
    detail: str = ""
    same_as: str = ""
    """The other name of the file in the detail, for a storage that ignores case, or how
    accents are encoded, when only such a file passes both filters."""


def compare_syncs(
    sync: RcloneSyncConfig,
    other: RcloneSyncConfig,
    config: Config,
) -> Sharing:
    """Return whether the exports *sync* and *other* leave each other's files alone."""
    options = (*sync.options, *other.options)
    changed = next((o for o in options if _CHANGES_NAMES.match(o)), None)
    if changed is not None:
        return Sharing(SharingKind.UNREADABLE, changed)
    try:
        found = find_common_file(_rules(sync, config), _rules(other, config))
    except UnreadableFiltersError as e:
        kind = SharingKind.UNREADABLE if e.rule else SharingKind.TOO_COMPLEX
        return Sharing(kind, e.rule)
    if found is None:
        return Sharing(SharingKind.SEPARATE)
    path, same = found
    return Sharing(SharingKind.OVERLAPPING, path, same if same != path else "")


def _rules(sync: RcloneSyncConfig, config: Config) -> FilterRules:
    # rclone takes the last one.
    asked = [option for option in sync.options if _IGNORE_CASE.fullmatch(option)]
    ignores_case = bool(asked) and not asked[-1].endswith("=false")
    return FilterRules(filter_rules(sync, config), ignores_case)


def is_declared(sync: RcloneSyncConfig, other: RcloneSyncConfig) -> bool:
    """Return whether the user guarantees that *sync* and *other* can share."""
    return (
        other.slug in sync.unsafe_share_folder_with
        or sync.slug in other.unsafe_share_folder_with
    )


def can_share(sync: RcloneSyncConfig, other: RcloneSyncConfig, config: Config) -> bool:
    """Return whether *sync* and *other* may both write to one folder."""
    return (
        is_declared(sync, other)
        or compare_syncs(sync, other, config).kind is SharingKind.SEPARATE
    )


def exports_of(config: Config) -> tuple[RcloneSyncConfig, ...]:
    """Return the syncs that write to a cloud folder, also those that are disabled."""
    return tuple(
        sync
        for sync in config.syncs.values()
        if isinstance(sync, RcloneSyncConfig) and is_export(sync, config)
    )


def declared_overlaps(
    sync: RcloneSyncConfig,
    config: Config,
) -> tuple[tuple[SyncSlug, Sharing], ...]:
    """Return the syncs that *sync* shares with though both would write some file."""
    compared = (
        (other.slug, compare_syncs(sync, other, config))
        for other in exports_of(config)
        if other.slug != sync.slug and is_declared(sync, other)
    )
    return tuple(
        (slug, sharing)
        for slug, sharing in compared
        if sharing.kind is SharingKind.OVERLAPPING
    )
