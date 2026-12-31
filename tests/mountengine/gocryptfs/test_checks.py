"""Tests for what preflight reads of gocryptfs on a host."""

import pytest

from nbkp.config import LocalVolume
from nbkp.mountengine.capabilities import MountToolCapabilities
from nbkp.mountengine.engines import probe_mount_tools

_EVERY = frozenset({"gocryptfs", "fusermount3", "fusermount", "findmnt"})


def _probe(there: frozenset[str]) -> MountToolCapabilities:
    return probe_mount_tools(
        {"gocryptfs"},
        LocalVolume(slug="docs", path="/mnt/docs"),
        {},
        which=lambda command: f"/usr/bin/{command}" if command in there else None,
    )


@pytest.mark.parametrize(
    ("lacking", "found"),
    [
        (set[str](), (True, True, True)),
        ({"gocryptfs"}, (False, True, True)),
        # An older system only has the one without a number.
        ({"fusermount3"}, (True, True, True)),
        ({"fusermount3", "fusermount"}, (True, False, True)),
        ({"findmnt"}, (True, True, False)),
    ],
)
def test_looks_for_each_program(
    lacking: set[str],
    found: tuple[bool, bool, bool],
) -> None:
    tools = _probe(_EVERY - lacking)
    assert (tools.has_gocryptfs, tools.has_fusermount, tools.has_findmnt) == found
