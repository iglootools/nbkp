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
from typing import Protocol

import pytest

from nbkp.config import SshEndpoint

type KeyPair = tuple[Path, Path]
"""The private and the public key the tests log in with."""


class RuntimeKind(StrEnum):
    """What the tests run against, as `--test-runtime` names it."""

    DOCKER_SYSTEMD = "docker-systemd"
    DOCKER_NOSYSTEMD = "docker-nosystemd"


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
