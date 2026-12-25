"""
The runtimes of the slow suites: what serves as their storage host and bastion.

The tests reach both over SSH and know nothing else about them. Each runtime keeps
to itself what it takes to provide them, workarounds included. See
docs/test-runtimes.md.
"""

import os
from collections.abc import Mapping
from contextlib import AbstractContextManager
from enum import StrEnum
from pathlib import Path
from subprocess import CompletedProcess
from typing import Protocol

import pytest

from nbkp.config import SshEndpoint

type KeyPair = tuple[Path, Path]
"""The private and the public key the tests log in with."""


class RuntimeKind(StrEnum):
    """What the tests run against, as `NBKP_TEST_RUNTIME` names it."""

    DOCKER_SYSTEMD = "docker-systemd"
    DOCKER_NOSYSTEMD = "docker-nosystemd"
    MACHINE = "machine"


def selected_runtime(environ: Mapping[str, str] = os.environ) -> RuntimeKind:
    """
    Return the runtime `NBKP_TEST_RUNTIME` selects.

    A variable, not a pytest option: `mise run preflight` and the test tasks belong to
    iglootools, which passes the environment on but knows no such option.
    """
    name = environ.get("NBKP_TEST_RUNTIME") or RuntimeKind.DOCKER_SYSTEMD
    try:
        return RuntimeKind(name)
    except ValueError:
        known = ", ".join(RuntimeKind)
        message = f"NBKP_TEST_RUNTIME is {name!r}, not one of: {known}"
        raise pytest.UsageError(message) from None


class StorageHosts(Protocol):
    """What the fixtures ask of a runtime, each host up for as long as its block."""

    def open_key_pair(self) -> AbstractContextManager[KeyPair]:
        """Provide the keys that `testuser` accepts on both hosts."""
        ...

    def open_storage(self, key_pair: KeyPair) -> AbstractContextManager[SshEndpoint]:
        """Provide the host that holds the volumes."""
        ...

    def open_bastion(self, key_pair: KeyPair) -> AbstractContextManager[SshEndpoint]:
        """Provide a jump host that reaches the storage host as `backup-server`."""
        ...

    def run_pytest_on_host(self, *args: str) -> CompletedProcess[str]:
        """Run pytest on a storage host itself, from this checkout's files."""
        ...

    def prepare_disks(self, storage: SshEndpoint) -> None:
        """Set up the volumes nbkp mounts itself, where that is not done yet."""
        ...
