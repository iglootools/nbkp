"""How many pytest workers a slow suite runs with, which depends on the runtime."""

from tests._runtimes import RuntimeKind, selected_runtime
from tests._runtimes.machine import start_hosts


def worker_count(containers: int) -> int:
    """
    Return the number of workers: *containers* on Docker, one per machine otherwise.

    A machine has one set of volumes, which allows one test at a time. This starts the
    machines when they are not up: it runs once, before the workers do.
    """
    match selected_runtime():
        case RuntimeKind.MACHINE:
            return start_hosts()
        case RuntimeKind.DOCKER_SYSTEMD | RuntimeKind.DOCKER_NOSYSTEMD:
            return containers
