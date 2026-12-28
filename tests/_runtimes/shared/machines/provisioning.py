"""Sets up a machine as a storage host, from here."""

import hashlib
import subprocess
from collections.abc import Sequence
from pathlib import Path

from nbkp.disks import UdisksFeature, generate_polkit_rules
from nbkp.remote.testkit.machine import RootShell, machine_scripts, provision_machine
from tests._runtimes.shared.machines.state import PROJECT_ROOT, MachineState

_BREAKABLE_VOLUME = PROJECT_ROOT / "tests/_runtimes/shared/breakable-volume.sh"
_SET_UP_LVM = Path(__file__).resolve().parent / "set-up-lvm.sh"


def provisioning_fingerprint() -> str:
    """Return what changes when a machine set up before must be set up again."""
    parts = [
        *machine_scripts().values(),
        _BREAKABLE_VOLUME.read_text(encoding="utf-8"),
        _SET_UP_LVM.read_text(encoding="utf-8"),
        _polkit_rules(),
    ]
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def _polkit_rules() -> str:
    """Return the rule nbkp tells users to install, to check that it is enough."""
    return generate_polkit_rules(
        {"testuser": list(UdisksFeature)},
        # Those of the tests that make partitions inside an encrypted volume.
        [
            "CRYPT-TCRYPT-",
            "CRYPT-LUKS2-70617274000040008000000000000010-",
            "CRYPT-LUKS2-70617274000040008000000000000020-",
        ],
    )


def provision(machine: MachineState, port: int, as_root: Sequence[str]) -> None:
    """
    Set up *machine*, whose sshd is on *port*, any number of times.

    *as_root* is the command that runs another one as root there.
    """
    private, public = machine.key_pair
    machine.directory.mkdir(parents=True, exist_ok=True)
    if not private.exists():
        subprocess.run(
            [
                *("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "nbkp-test"),
                *("-f", str(private)),
            ],
            check=True,
        )

    authorized_key = public.read_text(encoding="utf-8").strip()
    root = RootShell(tuple(as_root))
    provision_machine(root, authorized_key, _polkit_rules())
    root.run(_SET_UP_LVM.read_text(encoding="utf-8"))
    breakable_volume = _BREAKABLE_VOLUME.read_text(encoding="utf-8")
    root.write("/breakable-volume.sh", breakable_volume, "755")
    machine.record(port, provisioning_fingerprint())
