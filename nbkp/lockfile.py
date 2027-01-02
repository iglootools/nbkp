"""
``nbkp.lock``, beside the config: the ids of the places that nbkp has seen.

It also says which places each destination is a copy of. It can be read, reviewed and
committed with the config.
"""

from collections.abc import Collection, Mapping
from enum import StrEnum, auto
from pathlib import Path
from typing import Literal, Self
from uuid import UUID

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError

from nbkp.config import SyncEndpointSlug, VolumeSlug
from nbkp.kebab import kebab

LOCK_FILE = "nbkp.lock"
"""Its name, in the directory of the config."""

_HEADER = """\
# The ids of the drives and folders of the config, and what each destination is a
# copy of. nbkp writes this file: do not edit it. Keep it with the config.
"""


class LockedPlace(BaseModel):
    """What is known of a volume or a sync endpoint."""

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

    def with_volume(self, slug: VolumeSlug, volume_id: UUID) -> Self:
        """Return this with *volume_id* for the volume *slug*."""
        volumes = {**self.volumes, slug: LockedPlace(id=volume_id)}
        return self.model_copy(update={"volumes": volumes})

    def with_endpoint(self, slug: SyncEndpointSlug, endpoint_id: UUID) -> Self:
        """Return this with *endpoint_id* for the sync endpoint *slug*."""
        before = self.sync_endpoints.get(slug)
        # Another folder under the same name is still meant to be the same copy.
        sources = before.sources if before is not None else ()
        place = LockedPlace(id=endpoint_id, sources=sources)
        return self._with_endpoints({**self.sync_endpoints, slug: place})

    def with_sources(self, slug: SyncEndpointSlug, sources: Collection[UUID]) -> Self:
        """Return this with *sources* for the destination *slug*, which has an id."""
        place = self.sync_endpoints[slug]
        changed = place.model_copy(update={"sources": tuple(sorted(sources))})
        return self._with_endpoints({**self.sync_endpoints, slug: changed})

    def without(
        self,
        volumes: Collection[VolumeSlug],
        endpoints: Collection[SyncEndpointSlug],
    ) -> Self:
        """Return this without the entries of *volumes* and *endpoints*."""
        kept = {s: p for s, p in self.volumes.items() if s not in volumes}
        left = {s: p for s, p in self.sync_endpoints.items() if s not in endpoints}
        return self.model_copy(update={"volumes": kept, "sync_endpoints": left})

    def _with_endpoints(
        self,
        endpoints: Mapping[SyncEndpointSlug, LockedPlace],
    ) -> Self:
        return self.model_copy(update={"sync_endpoints": endpoints})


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
