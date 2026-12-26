"""Tests for how many workers and VMs a computer gets."""

import pytest

from tests._runtimes.sizing import (
    Computer,
    container_workers,
    docker_shortage,
    vm_count,
)

_MAC = Computer(cores=12, memory_gib=64, is_mac=True)
_CI = Computer(cores=4, memory_gib=16, is_mac=False)


@pytest.mark.parametrize(
    ("computer", "docker_cores", "workers"),
    [
        (_MAC, 12, 8),
        (_MAC, 6, 8),
        (_MAC, 2, 2),
        (_CI, 4, 5),
        (Computer(cores=1, memory_gib=1, is_mac=True), 1, 1),
    ],
)
def test_the_workers_fit_the_computer_and_docker(
    computer: Computer,
    docker_cores: int,
    workers: int,
) -> None:
    assert container_workers(computer, docker_cores) == workers


def test_docker_is_short_when_its_cores_limit_the_workers() -> None:
    assert docker_shortage(_MAC, 2, None) == (
        "Docker has 2 of this computer's 12 cores, so the tests run 2 at a time"
        " instead of 8. Give it 6."
    )


@pytest.mark.parametrize(("docker_cores", "at_most"), [(12, None), (6, None), (3, 3)])
def test_docker_is_not_short_with_fewer_cores_but_enough(
    docker_cores: int,
    at_most: int | None,
) -> None:
    assert docker_shortage(_MAC, docker_cores, at_most) is None


@pytest.mark.parametrize(
    ("cores", "memory_gib", "vms"),
    [(12, 64, 8), (8, 16, 2), (4, 64, 2), (8, 4, 1)],
)
def test_the_vms_fit_the_cores_and_the_memory(
    cores: int,
    memory_gib: int,
    vms: int,
) -> None:
    computer = Computer(cores=cores, memory_gib=memory_gib, is_mac=True)
    assert vm_count(computer) == vms
