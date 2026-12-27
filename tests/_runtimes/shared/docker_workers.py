"""How many workers the Docker runtimes run."""

import sys

import docker as dockerlib

from nbkp.remote.testkit.docker import check_docker
from tests._runtimes import SuiteDemand
from tests._runtimes.sizing import container_workers, docker_shortage, this_computer


def provide_docker_workers(demand: SuiteDemand) -> int:
    """Return how many this computer and Docker take, and say when Docker is short."""
    check_docker()
    cores = int(dockerlib.from_env().info()["NCPU"])
    computer = this_computer(sys.platform)
    if (shortage := docker_shortage(computer, cores, demand.tests)) is not None:
        print(f"Warning: {shortage}", file=sys.stderr)  # noqa: T201 -- pytest shows no warning this early
    return container_workers(computer, cores)
