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
    LOCAL_BTRFS = "a btrfs volume where nbkp runs"
    LOCAL_XFS = "an XFS volume where nbkp runs"
    LOCAL_ZFS = "ZFS where nbkp runs"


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

    provide_machines: Callable[[], int] | None
    """
    Starts the machines the workers share out, and returns how many there are.

    None when each worker starts containers of its own.
    """

    def worker_count(self, containers: int) -> int:
        """
        Return the number of workers: *containers*, or one per machine.

        A machine has one set of volumes, which allows one test at a time. This starts
        the machines when they are not up: it runs once, before the workers do.
        """
        return containers if self.provide_machines is None else self.provide_machines()
