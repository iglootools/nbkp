"""
``nbkp.lock``, beside the config: the ids of the places that nbkp has seen.

It also says which places each destination is a copy of. It can be read, reviewed and
committed with the config.
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from enum import StrEnum, auto
from pathlib import Path
from typing import Literal, Self, override
from uuid import UUID

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError

from nbkp.config import ServiceSlug, SyncEndpointSlug, VolumeSlug
from nbkp.kebab import kebab

LOCK_FILE = "nbkp.lock"
"""Its name, in the directory of the config."""

_HEADER = """\
# The ids of the drives and folders of the config, and what each destination is a
# copy of. nbkp writes this file: do not edit it. Keep it with the config.
"""


@dataclass(frozen=True, order=True)
class CloudFolder:
    """A folder on a cloud service, which has no name of its own in the config."""

    service: ServiceSlug
    path: str

    @override
    def __str__(self) -> str:
        """Return how messages call it, which no slug can be mistaken for."""
        return f"{self.service}:{self.path}"


type EndSlug = SyncEndpointSlug | CloudFolder
"""What a sync can copy from, or to."""


class LockedPlace(BaseModel):
    """What is known of a volume, a sync endpoint or a cloud folder."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    sources: tuple[UUID, ...] = ()
    """The places that it is a copy of, for a destination."""


class Lock(BaseModel):
    """All that nbkp has seen, by the name it has in the config."""

    # A field that this version does not know is refused: writing would lose it.
    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        alias_generator=lambda name: name.replace("_", "-"),
        populate_by_name=True,
    )

    version: Literal[1] = 1
    volumes: Mapping[VolumeSlug, LockedPlace] = {}
    sync_endpoints: Mapping[SyncEndpointSlug, LockedPlace] = {}
    services: Mapping[ServiceSlug, Mapping[str, LockedPlace]] = {}
    """The cloud folders of each, by their path there."""

    @property
    def cloud_folders(self) -> dict[CloudFolder, LockedPlace]:
        """Return every cloud folder that has an entry."""
        return {
            CloudFolder(service, path): place
            for service, folders in self.services.items()
            for path, place in folders.items()
        }

    def end(self, slug: EndSlug) -> LockedPlace | None:
        """Return the entry of what a sync copies from or to, if it has one."""
        match slug:
            case CloudFolder(service, path):
                folders = self.services.get(service)
                return folders.get(path) if folders is not None else None
            case _:
                return self.sync_endpoints.get(slug)

    def with_volume(self, slug: VolumeSlug, volume_id: UUID) -> Self:
        """Return this with *volume_id* for the volume *slug*."""
        volumes = {**self.volumes, slug: LockedPlace(id=volume_id)}
        return self.model_copy(update={"volumes": volumes})

    def with_end(self, slug: EndSlug, end_id: UUID) -> Self:
        """Return this with *end_id* for what a sync copies from or to."""
        before = self.end(slug)
        # Another folder under the same name is still meant to be the same copy.
        sources = before.sources if before is not None else ()
        return self._with_place(slug, LockedPlace(id=end_id, sources=sources))

    def with_sources(self, slug: EndSlug, sources: Collection[UUID]) -> Self:
        """Return this with *sources* for the destination *slug*, if it has an id."""
        place = self.end(slug)
        if place is None:
            return self
        changed = place.model_copy(update={"sources": tuple(sorted(sources))})
        return self._with_place(slug, changed)

    def without(
        self,
        volumes: Collection[VolumeSlug],
        ends: Collection[EndSlug],
    ) -> Self:
        """Return this without the entries of *volumes* and *ends*."""
        return self.model_copy(
            update={
                "volumes": {s: p for s, p in self.volumes.items() if s not in volumes},
                "sync_endpoints": {
                    s: p for s, p in self.sync_endpoints.items() if s not in ends
                },
                "services": _by_service(
                    {f: p for f, p in self.cloud_folders.items() if f not in ends},
                ),
            },
        )

    def _with_place(self, slug: EndSlug, place: LockedPlace) -> Self:
        match slug:
            case CloudFolder():
                folders = {**self.cloud_folders, slug: place}
                return self.model_copy(update={"services": _by_service(folders)})
            case _:
                endpoints = {**self.sync_endpoints, slug: place}
                return self.model_copy(update={"sync_endpoints": endpoints})


def _by_service(
    folders: Mapping[CloudFolder, LockedPlace],
) -> dict[ServiceSlug, dict[str, LockedPlace]]:
    """Return *folders* as the file has them, sorted, without an empty service."""
    return {
        service: {f.path: folders[f] for f in sorted(folders) if f.service == service}
        for service in sorted({folder.service for folder in folders})
    }


class LockFileErrorKind(StrEnum):
    """What went wrong with the lock file."""

    UNREADABLE = auto()
    INVALID = auto()
    """Somebody changed it, or a newer nbkp wrote it."""
    UNWRITABLE = auto()


class LockFileError(Exception):
    """The lock file at *path* cannot be used; *kind* says why."""

    def __init__(self, kind: LockFileErrorKind, path: Path, detail: str) -> None:
        """Build the error from its kind, the file and the underlying error."""
        super().__init__(f"{kebab(kind)}: {path}: {detail}")
        self.kind = kind
        self.path = path
        self.detail = detail


def read_lock_file(path: Path) -> Lock:
    """
    Return what the file at *path* says: nothing when there is no file.

    Raises :class:`LockFileError`.
    """
    try:
        content = yaml.safe_load(path.read_text(encoding="utf-8"))
        return Lock.model_validate({} if content is None else content)
    except FileNotFoundError:
        return Lock()
    except OSError as e:
        detail = e.strerror or str(e)
        raise LockFileError(LockFileErrorKind.UNREADABLE, path, detail) from e
    except (yaml.YAMLError, ValidationError, UnicodeDecodeError) as e:
        raise LockFileError(LockFileErrorKind.INVALID, path, str(e)) from e


def write_lock_file(path: Path, lock: Lock) -> None:
    """
    Write *lock* to the file at *path*, whole or not at all.

    A link there stays one, as that of a tool that manages the files of a user. Raises
    :class:`LockFileError`.
    """
    places = lock.model_dump(by_alias=True, mode="json", exclude_defaults=True)
    # By name, so that one more changes one place in the file.
    content = yaml.safe_dump(
        {
            "version": lock.version,
            **{key: dict(sorted(value.items())) for key, value in places.items()},
        },
        sort_keys=False,
    )
    try:
        target = path.resolve()
        written = target.with_name(f"{target.name}.new")
        written.write_text(_HEADER + content, encoding="utf-8")
        written.replace(target)
    except OSError as e:
        detail = e.strerror or str(e)
        raise LockFileError(LockFileErrorKind.UNWRITABLE, path, detail) from e
