"""Tests that a shell accepts the script that sets up a host."""

import os
import subprocess

import pytest

from nbkp.config import LocalVolume, VolumeSlug
from nbkp.mountengine.udisks.auth import UdisksFeature
from nbkp.mountengine.udisks.host_setup import generate_setup_script
from nbkp.mountengine.udisks.hosts import LinuxHost

_HOST = LinuxHost(
    endpoints=(),
    reached_by=LocalVolume(slug="docs", path="/mnt/docs"),
    grants={"o'brien $(id)": frozenset(UdisksFeature)},
    volumes=dict.fromkeys(UdisksFeature, (VolumeSlug("docs"),)),
    uses_veracrypt=True,
    uses_btrfs=True,
    discovers_btrfs=True,
)


def _sh(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["sh", *args],
        input=generate_setup_script(_HOST),
        capture_output=True,
        text=True,
        check=False,
    )


def test_it_is_valid() -> None:
    result = _sh("-n")
    assert (result.returncode, result.stderr) == (0, "")


@pytest.mark.skipif(os.geteuid() == 0, reason="root could run all of it")
def test_it_does_nothing_without_root() -> None:
    result = _sh("-s")
    assert result.returncode == 1
    assert "Run this script as root" in result.stderr
