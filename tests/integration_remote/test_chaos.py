"""Integration tests: each fault of ``nbkp chaos``, on each layout of the drive."""

import sys
from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from nbkp.chaos.faults import FAULTS, SUCCEEDS, verify
from nbkp.chaos.lab import create_lab
from nbkp.chaos.layouts import DRIVE, Layout
from nbkp.cliwiring.runtime import Runtime
from nbkp.config import SshEndpoint
from nbkp.remote.testkit.throwaway import remove_disk
from nbkp.sync import RunOptions
from tests._runtimes import Capability

pytestmark = [pytest.mark.needs(Capability.THROWAWAY_DISKS), pytest.mark.weekly]

_NEEDS = {
    Layout.PLAIN: [],
    Layout.LUKS: [],
    Layout.LUKS_LVM: [Capability.REMOTE_LVM],
    Layout.LUKS_PARTITIONS: [Capability.REMOTE_INNER_PARTITIONS],
    Layout.VERACRYPT: [Capability.REMOTE_VERACRYPT],
    Layout.VERACRYPT_LVM: [Capability.REMOTE_VERACRYPT, Capability.REMOTE_LVM],
    Layout.VERACRYPT_PARTITIONS: [
        Capability.REMOTE_VERACRYPT,
        Capability.REMOTE_INNER_PARTITIONS,
    ],
}


@pytest.fixture
def endpoint(storage_endpoint: SshEndpoint) -> Generator[SshEndpoint]:
    disks = [DRIVE, f"{DRIVE}-clone"]
    for disk in disks:
        remove_disk(storage_endpoint, disk)
    yield storage_endpoint
    for disk in disks:
        remove_disk(storage_endpoint, disk)


@pytest.mark.parametrize(
    "layout",
    [
        pytest.param(layout, marks=[pytest.mark.needs(need) for need in needs])
        for layout, needs in _NEEDS.items()
    ],
)
def test_nbkp_takes_each_fault_well(
    layout: Layout,
    endpoint: SshEndpoint,
    tmp_path: Path,
) -> None:
    options = RunOptions(
        clock=lambda: datetime.now(UTC),
        platform=sys.platform,
        resolved_endpoints={},
    )
    ports = Runtime(environ={"XDG_STATE_HOME": str(tmp_path / "state")})
    lab = create_lab(endpoint, tmp_path, layout, options, ports)

    for name, fault in FAULTS.items():
        if fault.applies_to(layout):
            fault.cause(lab)
            taken = verify(lab, name)
            assert taken.passed, (name, taken)
            if name == "pull-out":
                # The drive is gone since then.
                again = verify(lab, name)
                assert again.passed, (name, again)
                assert again.expected == FAULTS["unplug"].expected

            fault.repair(lab)
            repaired = verify(lab, None)
            assert repaired.expected is SUCCEEDS
            assert repaired.passed, (name, repaired)
