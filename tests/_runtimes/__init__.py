"""
Where the storage host and the bastion of the slow suites run.

The tests reach both over SSH and know nothing else about them. Each runtime keeps
to itself what it takes to provide them, workarounds included. See "Test runtimes" in
docs/guidelines/testing.md.
"""

from contextlib import AbstractContextManager
from enum import StrEnum, auto
from pathlib import Path
from typing import Protocol

from nbkp.config import SshEndpoint

type KeyPair = tuple[Path, Path]
"""The private and the public key the tests log in with."""


class RuntimeKind(StrEnum):
    """Which runtime `pytest --runtime` selects."""

    DOCKER = auto()
    DOCKER_SYSTEMD = "docker-systemd"
    SYSTEMD = auto()


class StorageRuntime(Protocol):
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

    def prepare_disks(self, storage: SshEndpoint) -> None:
        """Set up the volumes nbkp mounts itself, where that is not done yet."""
        ...
