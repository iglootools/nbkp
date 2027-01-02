"""The versions of the programs that engines run on a host."""

import re
from collections.abc import Mapping, Sequence
from typing import NamedTuple, override

from pydantic import BaseModel, ConfigDict

_VERSION = re.compile(r"(\d+(?:\.\d+)+)(?:(a|b|rc)(\d+))?")


class Version(NamedTuple):
    """The version of a program. Two compare as the programs do: the older is less."""

    release: tuple[int, ...]
    stage: str = "released"
    """``a``, ``b`` or ``rc`` before the release. In the alphabet too, each comes before
    the next, and before ``released``."""
    number: int = 0
    """Which one of its stage it is."""

    @override
    def __str__(self) -> str:
        release = ".".join(str(part) for part in self.release)
        return (
            release
            if self.stage == "released"
            else f"{release}{self.stage}{self.number}"
        )


class OutdatedProgram(BaseModel):
    """A program that a host has, in a version without all that an engine uses."""

    model_config = ConfigDict(frozen=True)

    name: str
    version: str
    minimum_version: str


def parse_version(output: str) -> Version | None:
    """Return the first version in what ``--version`` printed, if there is one."""
    found = _VERSION.search(output)
    if found is None:
        return None
    release = tuple(int(part) for part in found[1].split("."))
    return Version(release, found[2], int(found[3])) if found[2] else Version(release)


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
            version=str(min(versions)),
            minimum_version=str(minimum),
        )
        for name, minimum in minimum_versions.items()
        if (versions := [host[name] for host in hosts if name in host])
        and min(versions) < minimum
    )
