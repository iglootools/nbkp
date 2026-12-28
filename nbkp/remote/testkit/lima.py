"""
Virtual machines that stand for storage hosts, which Lima runs.

They are disposable: starting one that was deleted makes a new one.
"""

import subprocess

from nbkp.remote.testkit.machine import run_step

UBUNTU = "ubuntu-26.04"
"""The Ubuntu of GitHub's ubuntu-latest runner, on which CI runs the same tests."""

_START = [
    *("limactl", "start", "--tty=false"),
    # Lima waits 10 minutes by default. A VM that starts at all does within one.
    *("--timeout", "3m"),
]
_NEW_VM = [
    *("--cpus", "2", "--memory", "2", "--disk", "20", "--containerd", "none"),
    # None of the host's directories: everything goes over SSH.
    "--mount-none",
    # Over TCP, as with a real server: over vsock, systemd starts an sshd for each
    # connection, and some were dropped.
    *("--set", ".ssh.overVsock = false"),
    # Lima forwards every port a server listens on, and would take PostgreSQL's and
    # MariaDB's on this computer.
    *("--set", '.portForwards = [{"guestPortRange": [1, 65535], "ignore": true}]'),
]


def start_vm(name: str, *, quiet: bool = False) -> None:
    """
    Start the VM *name*, creating it if there is none.

    On a Mac, a VM sometimes never boots: its serial log stays empty. Deleting it and
    starting it again helps.

    Raises :class:`subprocess.CalledProcessError` when it does not boot.
    """
    exists = name in _limactl("list", "--quiet").splitlines()
    arguments = [name] if exists else ["--name", name, *_NEW_VM, f"template:{UBUNTU}"]
    run_step([*_START, *arguments], quiet=quiet)


def delete_vm(name: str, *, quiet: bool = False) -> None:
    """Delete the VM *name* with all that it holds, if there is one."""
    run_step(["limactl", "delete", "--force", name], quiet=quiet)


def ssh_port_of(name: str) -> int:
    """Return the port of this computer that leads to the sshd of the VM."""
    return int(_limactl("list", "--format", "{{.SSHLocalPort}}", name))


def as_root_on(name: str) -> tuple[str, ...]:
    """Return the command that runs another one as root on the VM."""
    return ("limactl", "shell", "--workdir", "/", name, "sudo")


def _limactl(*arguments: str) -> str:
    return subprocess.run(
        ["limactl", *arguments],
        check=True,
        stdout=subprocess.PIPE,
        text=True,
    ).stdout
