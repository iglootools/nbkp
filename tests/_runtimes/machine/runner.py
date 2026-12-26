"""
The GitHub Actions runner as the machine of the tests.

It is a VM with systemd already, thrown away after the job, so it needs no VM inside it.
"""

import subprocess

from tests._runtimes.machine.provisioning import provision
from tests._runtimes.machine.state import MachineState

# Not 22: a test writes known_hosts entries as [host]:port, which ssh ignores for 22.
_PORT = 2222


def set_up_runner() -> None:
    """Add a user, filesystems and an sshd to the machine this runs on."""
    subprocess.run(["sudo", "mkdir", "-p", "/run/sshd"], check=True)
    subprocess.run(["sudo", "/usr/sbin/sshd", "-p", str(_PORT)], check=True)
    provision(MachineState(0), _PORT, as_root=["sudo"])
