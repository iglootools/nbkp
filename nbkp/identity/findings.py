"""What the checks before a run found of the places that its syncs use."""

from collections.abc import Collection
from dataclasses import dataclass, replace
from enum import StrEnum, auto
from functools import cached_property
from pathlib import Path

from nbkp.config import (
    BaseSyncConfig,
    Config,
    RcloneSyncConfig,
    SyncEndpointSlug,
    SyncSlug,
    VolumeSlug,
)
from nbkp.identity.cloud import FolderLook, destination_end, folder_of
from nbkp.identity.lock_update import LockUpdate, PlaceConflict, SourceConflict
from nbkp.identity.look import VolumeLook, VolumeLookKind
from nbkp.lockfile import EndSlug, LockFileError, write_lock_file


class RecordingKind(StrEnum):
    """What became of the places that are new to the lock."""

    LEFT_OUT = auto()
    """Nothing was to be written, as in a dry run."""
    RECORDED = auto()
    FAILED = auto()


@dataclass(frozen=True)
class Recording:
    """Whether the lock was written and, if not, why."""

    kind: RecordingKind = RecordingKind.LEFT_OUT
    detail: str = ""


class VolumeProblem(StrEnum):
    """Why no sync may use a volume that is there."""

    CONFLICT = auto()
    """It has no id, or not the one that it should."""
    UNKNOWN = auto()
    """Nothing could tell which drive it is."""


@dataclass(frozen=True)
class IdentityFindings:
    """Which places there are, next to those that the lock has."""

    looks: tuple[VolumeLook, ...]
    update: LockUpdate
    recording: Recording = Recording()

    @property
    def has_conflicts(self) -> bool:
        """Return whether something is left that a person has to handle."""
        return self.update.has_conflicts or any(
            volume_problem(look) is not None for look in self.looks
        )

    def look_of(self, slug: VolumeSlug) -> VolumeLook | None:
        """Return what was found on the volume *slug*, if it was looked at."""
        return next((look for look in self.looks if look.volume_slug == slug), None)

    def volume_conflict(self, slug: VolumeSlug) -> PlaceConflict | None:
        """Return why the volume *slug* is not the one of the lock, if it is not."""
        conflicts = (c for c in self.update.places if c.look.is_volume)
        return next((c for c in conflicts if c.look.name == slug), None)

    @cached_property
    def endpoint_conflicts(self) -> dict[SyncEndpointSlug, PlaceConflict]:
        """Return those whose folder is not the one of the lock, by endpoint."""
        return {
            SyncEndpointSlug(conflict.look.name): conflict
            for conflict in self.update.places
            if not conflict.look.is_volume
        }

    @cached_property
    def source_conflicts(self) -> dict[EndSlug, SourceConflict]:
        """Return, by destination, those that would be the copy of something else."""
        return {conflict.destination: conflict for conflict in self.update.sources}

    def folder_conflict(self, slug: SyncSlug) -> FolderLook | None:
        """Return why the sync *slug* may not use its cloud folder, if it may not."""
        return next((c for c in self.update.folders if c.sync_slug == slug), None)

    def source_conflict_of(
        self,
        sync: BaseSyncConfig,
        config: Config,
    ) -> SourceConflict | None:
        """Return why *sync* may not copy to its destination, if it may not."""
        destination = destination_end(sync, config)
        return (
            self.source_conflicts.get(destination) if destination is not None else None
        )

    def syncs_to_record(self, config: Config) -> frozenset[SyncSlug]:
        """Return the syncs of *config* that use a place that is new to the lock."""
        new: Collection[object] = {change.name for change in self.update.changes}
        return frozenset(
            slug
            for slug, sync in config.syncs.items()
            if any(
                endpoint.slug in new or endpoint.volume in new
                for endpoint in config.endpoints_of(sync)
            )
            or (isinstance(sync, RcloneSyncConfig) and folder_of(sync, config) in new)
        )


def volume_problem(look: VolumeLook) -> VolumeProblem | None:
    """Return why no sync may use the volume of *look*, ``None`` when they may."""
    match look.kind:
        case VolumeLookKind.READY:
            # The volume comes first, then the folders on it.
            is_conflict = look.places[0].found.is_conflict
            return VolumeProblem.CONFLICT if is_conflict else None
        case VolumeLookKind.ON_SYSTEM_DISK:
            # Only said of one that has no id.
            return VolumeProblem.CONFLICT
        case (
            VolumeLookKind.NOT_MOUNTED
            | VolumeLookKind.WRONG_DRIVE
            | VolumeLookKind.NO_FOLDER
            | VolumeLookKind.MOVED
            | VolumeLookKind.UNREACHABLE
            | VolumeLookKind.FAILED
        ):
            return VolumeProblem.UNKNOWN


def record(lock_file: Path, findings: IdentityFindings) -> IdentityFindings:
    """
    Add what is new to the file, and return *findings* with how that went.

    What conflicts is not in it: :attr:`~.lock_update.LockUpdate.lock` leaves it out.
    """
    if not findings.update.changes:
        return findings
    try:
        write_lock_file(lock_file, findings.update.lock)
    except LockFileError as e:
        recording = Recording(RecordingKind.FAILED, e.detail)
    else:
        recording = Recording(RecordingKind.RECORDED)
    return replace(findings, recording=recording)
