"""Finds the runtime `--test-runtime` selects: the module that knows them all."""

from typing import assert_never

from tests._runtimes import (
    Runtime,
    RuntimeKind,
    docker_nosystemd,
    docker_systemd,
    machine,
)


def runtime_of(kind: RuntimeKind) -> Runtime:
    """Return the runtime named *kind*. The type check fails when one is missing."""
    match kind:
        case RuntimeKind.DOCKER_SYSTEMD:
            return docker_systemd.RUNTIME
        case RuntimeKind.DOCKER_NOSYSTEMD:
            return docker_nosystemd.RUNTIME
        case RuntimeKind.MACHINE:
            return machine.RUNTIME
        case _:
            assert_never(kind)
