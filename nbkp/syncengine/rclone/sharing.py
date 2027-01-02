"""
Whether two syncs can write to the same folder on a service.

docs/internals.md, "Sharing a Folder on a Service".
"""

import re
from collections.abc import Iterable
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
    NOT_IN_CONFIG = auto()
    """The other one is no rclone export of this config: its filters are unknown."""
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


def compare_syncs(sync: RcloneSyncConfig, other: SyncSlug, config: Config) -> Sharing:
    """Return whether *sync* and *other* leave each other's files alone in a folder."""
    other_sync = config.syncs.get(other)
    if not isinstance(other_sync, RcloneSyncConfig) or not is_export(
        other_sync,
        config,
    ):
        return Sharing(SharingKind.NOT_IN_CONFIG)
    options = (*sync.options, *other_sync.options)
    changed = next((o for o in options if _CHANGES_NAMES.match(o)), None)
    if changed is not None:
        return Sharing(SharingKind.UNREADABLE, changed)
    try:
        found = find_common_file(_rules(sync, config), _rules(other_sync, config))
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


def is_declared(sync: RcloneSyncConfig, other: SyncSlug, config: Config) -> bool:
    """Return whether the user guarantees that *sync* and *other* can share."""
    other_sync = config.syncs.get(other)
    return other in sync.unsafe_share_folder_with or (
        isinstance(other_sync, RcloneSyncConfig)
        and sync.slug in other_sync.unsafe_share_folder_with
    )


def can_share(sync: RcloneSyncConfig, other: SyncSlug, config: Config) -> bool:
    """Return whether *sync* and *other* may both write to one folder."""
    return (
        is_declared(sync, other, config)
        or compare_syncs(sync, other, config).kind is SharingKind.SEPARATE
    )


def unsafe_owner(
    sync: RcloneSyncConfig,
    owners: Iterable[SyncSlug],
    config: Config,
) -> SyncSlug | None:
    """Return the first of *owners*, if any, that *sync* may not share a folder with."""
    others = (owner for owner in owners if owner != sync.slug)
    return next((o for o in others if not can_share(sync, o, config)), None)


def declared_overlaps(
    sync: RcloneSyncConfig,
    config: Config,
) -> tuple[tuple[SyncSlug, Sharing], ...]:
    """Return the syncs that *sync* shares with though both would write some file."""
    compared = (
        (slug, compare_syncs(sync, slug, config))
        for slug in config.syncs
        if slug != sync.slug and is_declared(sync, slug, config)
    )
    return tuple(
        (slug, sharing)
        for slug, sharing in compared
        if sharing.kind is SharingKind.OVERLAPPING
    )
