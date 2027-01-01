"""
The runtimes of the slow suites: what serves as their storage host and bastion.

The tests reach both over SSH and know nothing else about them. Each runtime keeps
in its own package what it takes to provide them, workarounds included, and shared/
holds what several use. See docs/test-runtimes.md.
"""

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from subprocess import CompletedProcess
from typing import Protocol

import pytest

from nbkp.config import SshEndpoint

type KeyPair = tuple[Path, Path]
"""The private and the public key the tests log in with."""


class RuntimeKind(StrEnum):
    """What the tests run against, as `--test-runtime` names it."""

    DOCKER_SYSTEMD = "docker-systemd"
    DOCKER_NOSYSTEMD = "docker-nosystemd"
    MACHINE = "machine"
    WSL2 = "wsl2"


DEFAULT_RUNTIME = RuntimeKind.DOCKER_SYSTEMD
"""The default of plain pytest; iglootools has its own copy, in pyproject.toml."""


def add_runtime_option(parser: pytest.Parser) -> None:
    """Add `--test-runtime`, which iglootools gives to the suites that need one."""
    # Plain strings: pytest-xdist sends the options to its workers, but no enum.
    parser.addoption(
        "--test-runtime",
        choices=[kind.value for kind in RuntimeKind],
        default=DEFAULT_RUNTIME.value,
        help="what the integration and end-to-end tests run against"
        " (docs/test-runtimes.md)",
    )


def selected_runtime(config: pytest.Config) -> RuntimeKind:
    """Return the runtime `--test-runtime` selects."""
    return RuntimeKind(config.getoption("--test-runtime"))


class Capability(StrEnum):
    """What a test can need of the runtime. The value completes "it needs ..."."""

    STORAGE_HOST = "a storage host and a bastion, over SSH"
    REMOTE_ZFS = "ZFS on the storage host"
    REMOTE_VERACRYPT = "a kernel that unlocks VeraCrypt volumes, on the storage host"
    REMOTE_LVM = "disk images with LVM, on the storage host"
    REMOTE_INNER_PARTITIONS = (
        "encrypted disk images with partitions inside, on the storage host"
    )
    REMOTE_FSCRYPT = "a kernel that encrypts folders of ext4, on the storage host"
    THROWAWAY_DISKS = "blank disks to partition, on the storage host"
    REMOTE_S3 = "an S3 server to start on the storage host"
    REMOTE_FORGEJO = "a Forgejo server to start on the storage host"
    LOCAL_BTRFS = "a btrfs volume where nbkp runs"
    LOCAL_XFS = "an XFS volume where nbkp runs"
    LOCAL_ZFS = "ZFS where nbkp runs"
    LOCAL_WINDOWS_DRIVE = "a Windows drive where nbkp runs"
    WINDOWS_DISK = "a disk and a drive of Windows on the storage host"
    KEYRING = "a system keyring where nbkp runs"


class StorageHosts(Protocol):
    """What the fixtures ask of a runtime, each host up for as long as its block."""

    def open_key_pair(self) -> AbstractContextManager[KeyPair]:
        """Provide the keys that `testuser` accepts on both hosts."""
        ...

    def open_storage(self, key_pair: KeyPair) -> AbstractContextManager[SshEndpoint]:
        """Provide the host that holds the volumes, and those nbkp mounts itself."""
        ...

    def open_bastion(self, key_pair: KeyPair) -> AbstractContextManager[SshEndpoint]:
        """Provide a jump host that reaches the storage host as `backup-server`."""
        ...

    def run_pytest_beside_volumes(self, *args: str) -> CompletedProcess[str]:
        """Run pytest on a storage host itself, from this checkout's files."""
        ...


@dataclass(frozen=True)
class SuiteDemand:
    """What a suite asks of the runtime before it starts."""

    tests: int | None = None
    """How many tests it has to run at once, or None for more than any computer can."""

    extras: bool = True
    """
    Whether it uses what only some tests do: databases, rclone, ZFS, LVM and VeraCrypt.

    CI installs them for each job, and waits minutes for them when a mirror is slow.
    """


@dataclass(frozen=True)
class Runtime:
    """
    What a runtime consists of, which its package defines as ``RUNTIME``.

    No field has a default, so that the type check fails when a runtime leaves one out.
    """

    open_hosts: Callable[[Path, str], AbstractContextManager[StorageHosts]]
    """
    Makes its hosts ready to start, for as long as the block.

    Takes a directory common to the workers of this run, and to no other run, and the
    worker's name.
    """

    provides: frozenset[Capability]
    """
    What a test can count on.

    A promise: a test that needs it then runs, and fails when it is not there after all,
    so that a runtime cannot lose something and its tests skip without a word.
    """

    provide_workers: Callable[[SuiteDemand], int]
    """
    Returns how many workers can run, given what the suite asks for.

    A machine has one set of volumes, which allows one test at a time: a runtime whose
    workers share machines out starts those that are not up. It runs once, before the
    workers do.
    """

    def worker_count(self, demand: SuiteDemand) -> int:
        """Return the number of workers to run, one per test at most."""
        available = self.provide_workers(demand)
        return available if demand.tests is None else min(available, demand.tests)
