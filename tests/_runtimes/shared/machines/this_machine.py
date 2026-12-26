"""Makes the machine that runs the tests the storage host too."""

import subprocess

from tests._runtimes.shared.machines.provisioning import provision
from tests._runtimes.shared.machines.state import MachineState

# Not 22: a test writes known_hosts entries as [host]:port, which ssh ignores for 22.
_PORT = 2222


def set_up_this_machine() -> None:
    """Add a user, filesystems and an sshd to the machine this runs on."""
    subprocess.run(["sudo", "mkdir", "-p", "/run/sshd"], check=True)
    subprocess.run(["sudo", "/usr/sbin/sshd", "-p", str(_PORT)], check=True)
    provision(MachineState(0), _PORT, as_root=["sudo"])
