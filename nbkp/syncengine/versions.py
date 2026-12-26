"""The versions of the programs that engines run on a host."""

import re
from collections.abc import Mapping, Sequence

from pydantic import BaseModel, ConfigDict

type Version = tuple[int, ...]

_VERSION = re.compile(r"\d+(?:\.\d+)+")


class OutdatedProgram(BaseModel):
    """A program that a host has, in a version without all that an engine uses."""

    model_config = ConfigDict(frozen=True)

    name: str
    version: str
    minimum_version: str


def parse_version(output: str) -> Version | None:
    """Return the first version in what ``--version`` printed, if there is one."""
    found = _VERSION.search(output)
    return tuple(int(part) for part in found[0].split(".")) if found else None


def outdated(
    minimum_versions: Mapping[str, Version],
    hosts: Sequence[Mapping[str, Version]],
) -> tuple[OutdatedProgram, ...]:
    """
    Return the programs that one of the *hosts* has in too old a version.

    One whose version is unknown is not among them: it may well be recent enough.
    """
    return tuple(
        OutdatedProgram(
            name=name,
            version=_format(min(versions)),
            minimum_version=_format(minimum),
        )
        for name, minimum in minimum_versions.items()
        if (versions := [host[name] for host in hosts if name in host])
        and min(versions) < minimum
    )


def _format(version: Version) -> str:
    return ".".join(str(part) for part in version)
