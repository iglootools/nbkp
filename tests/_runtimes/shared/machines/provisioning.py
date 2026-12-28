"""Sets up a machine as a storage host, from here."""

import hashlib
import subprocess
from collections.abc import Sequence
from pathlib import Path

from nbkp.disks import UdisksFeature, generate_polkit_rules
from nbkp.remote.testkit.docker import DOCKER_DIR
from tests._runtimes.shared.machines.state import PROJECT_ROOT, MachineState

_PROVISION = DOCKER_DIR / "provision-storage-host.sh"
_BREAKABLE_VOLUME = PROJECT_ROOT / "tests/_runtimes/shared/breakable-volume.sh"
_THROWAWAY_DISK = DOCKER_DIR / "throwaway-disk.sh"
_INSTALL_VERACRYPT = Path(__file__).resolve().parent / "install-veracrypt.sh"
_SET_UP_LVM = Path(__file__).resolve().parent / "set-up-lvm.sh"


def provisioning_fingerprint() -> str:
    """Return what changes when a machine set up before must be set up again."""
    parts = [*_scripts(), _polkit_rules()]
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def _scripts() -> tuple[str, str, str, str, str]:
    return (
        _PROVISION.read_text(encoding="utf-8"),
        _BREAKABLE_VOLUME.read_text(encoding="utf-8"),
        _THROWAWAY_DISK.read_text(encoding="utf-8"),
        _INSTALL_VERACRYPT.read_text(encoding="utf-8"),
        _SET_UP_LVM.read_text(encoding="utf-8"),
    )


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
    (
        provision_storage_host,
        breakable_volume,
        throwaway_disk,
        install_veracrypt,
        set_up_lvm,
    ) = _scripts()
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

    def run_as_root(*command: str, stdin: str) -> None:
        subprocess.run([*as_root, *command], input=stdin, text=True, check=True)

    run_as_root(
        *("bash", "-s", "--", public.read_text(encoding="utf-8").strip()),
        stdin=provision_storage_host,
    )
    run_as_root("bash", "-s", stdin=install_veracrypt)
    run_as_root("bash", "-s", stdin=set_up_lvm)
    for path, script in (
        ("/breakable-volume.sh", breakable_volume),
        ("/throwaway-disk.sh", throwaway_disk),
    ):
        write = f"cat >{path} && chmod 755 {path}"
        run_as_root("bash", "-c", write, stdin=script)
    run_as_root(
        *("bash", "-c", "cat >/etc/polkit-1/rules.d/50-nbkp.rules"),
        stdin=_polkit_rules(),
    )
    machine.record(port, provisioning_fingerprint())
