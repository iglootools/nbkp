"""
How many workers and VMs a computer takes, from what it has.

The ratios are measured: docs/test-runtimes.md, "How many workers".
"""

import os
from dataclasses import dataclass

_GIB = 1024**3
_GIB_PER_VM = 8
"""A VM has 2 GiB, so the VMs take a quarter of the memory at most."""


@dataclass(frozen=True)
class Computer:
    """What the computer that runs the tests has."""

    cores: int
    memory_gib: int
    is_mac: bool


def this_computer(platform: str) -> Computer:
    """Return what this computer has. *platform* is ``sys.platform``."""
    memory = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    return Computer(
        cores=os.cpu_count() or 1,
        memory_gib=round(memory / _GIB),
        is_mac=platform == "darwin",
    )


def container_workers(computer: Computer, docker_cores: int) -> int:
    """
    Return how many workers to run, each with containers of its own.

    On a Mac, what runs outside Docker's VM costs more than what runs in it, so the
    cores of either can be what limits them.
    """
    return min(_workers_docker_takes(docker_cores), _workers_it_takes(computer))


def docker_shortage(
    computer: Computer,
    docker_cores: int,
    at_most: int | None,
) -> str | None:
    """Say so when Docker's cores are why fewer workers run, of *at_most* wanted."""
    workers = _capped(container_workers(computer, docker_cores), at_most)
    wanted = _capped(_workers_it_takes(computer), at_most)
    if workers == wanted:
        return None
    enough = next(
        n for n in range(computer.cores + 1) if _workers_docker_takes(n) >= wanted
    )
    return (
        f"Docker has {docker_cores} of this computer's {computer.cores} cores, so the"
        f" tests run {workers} at a time instead of {wanted}. Give it {enough}."
    )


def vm_count(computer: Computer) -> int:
    """Return how many VMs to start, for a worker each."""
    by_memory = computer.memory_gib // _GIB_PER_VM
    return max(1, min(_two_per_three(computer.cores), by_memory))


def _workers_it_takes(computer: Computer) -> int:
    if computer.is_mac:
        return max(1, _two_per_three(computer.cores))
    return _workers_docker_takes(computer.cores)


def _workers_docker_takes(cores: int) -> int:
    return max(1, cores * 4 // 3)


def _two_per_three(cores: int) -> int:
    return cores * 2 // 3


def _capped(count: int, at_most: int | None) -> int:
    return count if at_most is None else min(count, at_most)
