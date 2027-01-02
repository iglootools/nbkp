"""
``nbkp.lock``, beside the config: the ids of the places that nbkp has seen.

It also says which places each destination is a copy of. It can be read, reviewed and
committed with the config.
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from enum import StrEnum, auto
from pathlib import Path
from typing import Annotated, Literal, Self, override
from uuid import UUID

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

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


@dataclass(frozen=True, order=True)
class Repository:
    """An encrypted repository, which has the name of its service."""

    service: ServiceSlug

    @override
    def __str__(self) -> str:
        """Return how messages call it."""
        return self.service


@dataclass(frozen=True, order=True)
class ServiceSource:
    """All that a service has, known by its address, such as a database server."""

    service: ServiceSlug

    @override
    def __str__(self) -> str:
        """Return how messages call it."""
        return self.service


@dataclass(frozen=True, order=True)
class GitServer:
    """A git server that a sync has the URLs of, and that has no name in the config."""

    host: str

    @override
    def __str__(self) -> str:
        """Return how messages call it."""
        return f"the git server {self.host}"


@dataclass(frozen=True)
class Commands:
    """
    Whatever the commands of the user fetch, as one source.

    nbkp cannot tell what that is. It can tell that it is none of the others.
    """

    @override
    def __str__(self) -> str:
        """Return how messages call it."""
        return "what a command fetches"


type PlaceSlug = SyncEndpointSlug | CloudFolder | ServiceSource | GitServer | Commands
"""What has an id that nbkp made, and a sync can copy from or to."""

type EndSlug = PlaceSlug | Repository
"""What a sync can copy from, or to."""

type RepositoryId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
"""What restic made up for a repository, and stored in it."""


class LockedPlace(BaseModel):
    """What is known of a volume, a sync endpoint, or a source on a service."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    sources: tuple[UUID, ...] = ()
    """The places that it is a copy of, for a destination."""
    address: str | None = None
    """Where it is, when nbkp cannot write the id there, and so made it up."""


class LockedRepository(LockedPlace):
    """
    What is known of an encrypted repository.

    nbkp made up its ``id``, like every other one, so that the sources of what is copied
    are all of one kind. For one on a volume, the sync endpoint has the sources.
    """

    model_config = ConfigDict(populate_by_name=True)

    repository_id: RepositoryId = Field(alias="repository-id")
    """What tells it from another one: nbkp can write nothing of its own there."""


type OnService = CloudFolder | Repository | ServiceSource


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
    services: Mapping[
        ServiceSlug,
        LockedRepository | LockedPlace | Mapping[str, LockedPlace],
    ] = {}
    """Each repository and server, and the cloud folders of the others, by path."""
    git_servers: Mapping[str, LockedPlace] = {}
    """By host."""
    commands: LockedPlace | None = None

    @property
    def cloud_folders(self) -> dict[CloudFolder, LockedPlace]:
        """Return every cloud folder that has an entry."""
        return {
            CloudFolder(service, path): place
            for service, folders in self.services.items()
            if not isinstance(folders, LockedPlace)
            for path, place in folders.items()
        }

    @property
    def repositories(self) -> dict[Repository, LockedRepository]:
        """Return every repository that has an entry."""
        return {
            Repository(service): entry
            for service, entry in self.services.items()
            if isinstance(entry, LockedRepository)
        }

    @property
    def service_sources(self) -> dict[ServiceSource, LockedPlace]:
        """Return every service that is a source as a whole, and has an entry."""
        return {
            ServiceSource(service): entry
            for service, entry in self.services.items()
            if isinstance(entry, LockedPlace)
            and not isinstance(entry, LockedRepository)
        }

    def end(self, slug: EndSlug) -> LockedPlace | None:
        """Return the entry of what a sync copies from or to, if it has one."""
        match slug:
            case CloudFolder():
                return self.cloud_folders.get(slug)
            case Repository():
                return self.repositories.get(slug)
            case ServiceSource():
                return self.service_sources.get(slug)
            case GitServer(host):
                return self.git_servers.get(host)
            case Commands():
                return self.commands
            case _:
                return self.sync_endpoints.get(slug)

    def with_volume(self, slug: VolumeSlug, volume_id: UUID) -> Self:
        """Return this with *volume_id* for the volume *slug*."""
        volumes = {**self.volumes, slug: LockedPlace(id=volume_id)}
        return self.model_copy(update={"volumes": volumes})

    def with_repository(
        self,
        slug: Repository,
        end_id: UUID,
        repository_id: RepositoryId,
    ) -> Self:
        """Return this with *end_id* for *slug*, which restic knows by another id."""
        before = self.repositories.get(slug)
        sources = before.sources if before is not None else ()
        return self._with_place(
            slug,
            LockedRepository(id=end_id, repository_id=repository_id, sources=sources),
        )

    def with_end(
        self,
        slug: PlaceSlug,
        end_id: UUID,
        address: str | None = None,
    ) -> Self:
        """Return this with *end_id*, and its *address*, for what a sync uses."""
        before = self.end(slug)
        # Another folder under the same name is still meant to be the same copy.
        sources = before.sources if before is not None else ()
        return self._with_place(
            slug,
            LockedPlace(id=end_id, sources=sources, address=address),
        )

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
                    {s: p for s, p in self._on_services.items() if s not in ends},
                ),
                "git_servers": {
                    host: place
                    for host, place in self.git_servers.items()
                    if GitServer(host) not in ends
                },
            },
        )

    @property
    def _on_services(self) -> dict[OnService, LockedPlace]:
        return {**self.cloud_folders, **self.repositories, **self.service_sources}

    def _with_place(self, slug: EndSlug, place: LockedPlace) -> Self:
        match slug:
            case CloudFolder() | Repository() | ServiceSource():
                ends = {**self._on_services, slug: place}
                return self.model_copy(update={"services": _by_service(ends)})
            case GitServer(host):
                servers = {**self.git_servers, host: place}
                return self.model_copy(update={"git_servers": servers})
            case Commands():
                return self.model_copy(update={"commands": place})
            case _:
                endpoints = {**self.sync_endpoints, slug: place}
                return self.model_copy(update={"sync_endpoints": endpoints})


def _by_service(
    ends: Mapping[OnService, LockedPlace],
) -> dict[ServiceSlug, LockedPlace | dict[str, LockedPlace]]:
    """Return *ends* as the file has them, sorted, without an empty service."""
    folders = sorted(end for end in ends if isinstance(end, CloudFolder))
    whole = {
        end.service: entry
        for end, entry in ends.items()
        if not isinstance(end, CloudFolder)
    }
    return {
        service: whole[service]
        if service in whole
        else {f.path: ends[f] for f in folders if f.service == service}
        for service in sorted({end.service for end in ends})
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
