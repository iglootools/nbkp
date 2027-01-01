"""
Disks of the storage host that are image files, to create drives on and to break.

Each command goes through ``/throwaway-disk.sh``, which only knows the disks that it
made itself, so none of this can reach a real one.
"""

import subprocess
import uuid
from collections.abc import Generator
from contextlib import contextmanager

from nbkp.config import SshEndpoint
from nbkp.remote.fabricssh import run_remote_command
from nbkp.remote.testkit.docker import ssh_run

_SCRIPT = ["sudo", "/throwaway-disk.sh"]


@contextmanager
def throwaway_disk(
    endpoint: SshEndpoint,
    name: str,
    sector_size: int = 512,
) -> Generator[str]:
    """Attach a blank disk, and yield the link to find it by."""
    remove_disk(endpoint, name)
    try:
        yield attach_disk(endpoint, name, sector_size)
    finally:
        remove_disk(endpoint, name)


def attach_disk(endpoint: SshEndpoint, name: str, sector_size: int = 512) -> str:
    """Plug in a disk, a blank one if it is new, and return the link to find it by."""
    attach = [*_SCRIPT, "attach", name, str(sector_size)]
    return ssh_run(endpoint, attach).stdout.strip()


def format_disk(endpoint: SshEndpoint, name: str, label: str) -> str:
    """Put an ext4 filesystem of the user on a disk, and return its UUID."""
    return ssh_run(endpoint, [*_SCRIPT, "format", name, label]).stdout.strip()


def detach_disk(endpoint: SshEndpoint, name: str) -> None:
    """Pull the cable of a disk, whatever is mounted on it."""
    ssh_run(endpoint, [*_SCRIPT, "detach", name])


def detach_disk_after_transfer(endpoint: SshEndpoint, name: str) -> None:
    """Pull the cable of a disk when the next transfer to or from the host ends."""
    ssh_run(endpoint, [*_SCRIPT, "pull-out", name])


def is_attached(endpoint: SshEndpoint, disk: str) -> bool:
    """Whether the disk is plugged in, by the link that :func:`attach_disk` gave."""
    return ssh_run(endpoint, ["test", "-e", disk], check=False).returncode == 0


def clone_disk(endpoint: SshEndpoint, name: str, clone: str) -> None:
    """Make *clone* a copy of all that a disk holds. It is not plugged in yet."""
    ssh_run(endpoint, [*_SCRIPT, "clone", name, clone])


def make_image(endpoint: SshEndpoint, name: str) -> str:
    """Detach a disk, and return the path of the image that it is."""
    return ssh_run(endpoint, [*_SCRIPT, "image", name]).stdout.strip()


def remove_disk(endpoint: SshEndpoint, name: str) -> None:
    """Pull the cable of a disk, if there is one, and delete it."""
    ssh_run(endpoint, [*_SCRIPT, "remove", name])


def run_as_root(
    endpoint: SshEndpoint,
    script: str,
    typed: str = "",
) -> subprocess.CompletedProcess[str]:
    """Run *script* as somebody does who read it, answering its questions."""
    path = f"/tmp/nbkp-{uuid.uuid4().hex}.sh"  # noqa: S108 -- of the test host
    write = ["sh", "-c", 'umask 077; cat >"$1"', "sh", path]
    run_remote_command(endpoint, write, stdin=script).check_returncode()
    try:
        return run_remote_command(endpoint, [*_SCRIPT, "run", path], stdin=typed)
    finally:
        ssh_run(endpoint, ["rm", path])
