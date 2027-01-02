"""Makes the machine that runs the tests the storage host too."""

import subprocess

from tests._runtime.shared.machines.provisioning import provision
from tests._runtime.shared.machines.state import MachineState

# Not 22: a test writes known_hosts entries as [host]:port, which ssh ignores for 22.
_PORT = 2222


def set_up_this_machine(*settings: str) -> None:
    """
    Add a user, filesystems and an sshd to the machine this runs on.

    *settings* are variables of the scripts that set it up, as ``NAME=value``.
    """
    subprocess.run(["sudo", "mkdir", "-p", "/run/sshd"], check=True)
    subprocess.run(["sudo", "/usr/sbin/sshd", "-p", str(_PORT)], check=True)
    # A runner of GitHub gives every user who logs in the XDG_CONFIG_HOME of its own
    # user. Borg makes a directory there, even to print its version, and others cannot.
    subprocess.run(
        ["sudo", "sed", "-i", "/^XDG_CONFIG_HOME=/d", "/etc/environment"],
        check=True,
    )
    provision(MachineState(0), _PORT, as_root=["sudo", "env", *settings])
