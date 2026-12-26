"""
The runtimes of the slow suites: what serves as their storage host and bastion.

The tests reach both over SSH and know nothing else about them. Each runtime keeps
in its own package what it takes to provide them, workarounds included, and shared/
holds what several use.
"""

from contextlib import AbstractContextManager
from pathlib import Path
from typing import Protocol

from nbkp.config import SshEndpoint

type KeyPair = tuple[Path, Path]
"""The private and the public key the tests log in with."""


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
