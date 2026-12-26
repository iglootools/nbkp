"""What this checkout knows of the machines it provisioned, in .cache/test-machine/."""

from dataclasses import dataclass
from pathlib import Path

from tests._runtimes import KeyPair

PROJECT_ROOT = Path(__file__).resolve().parents[3]
STATES_DIR = Path(".cache/test-machine")
"""In a checkout, a directory per machine it knows of, named after its number."""
_STATES = PROJECT_ROOT / STATES_DIR


@dataclass(frozen=True)
class MachineState:
    """The key and the port of a machine, numbered from 0 as the workers are."""

    number: int

    @property
    def directory(self) -> Path:
        """Where they are kept."""
        return _STATES / str(self.number)

    @property
    def key_pair(self) -> KeyPair:
        """The key `testuser` accepts there."""
        return self.directory / "id_ed25519", self.directory / "id_ed25519.pub"

    def port(self) -> int:
        """Return the port of its sshd, on this computer."""
        return int(self._port_file.read_text(encoding="utf-8"))

    def is_provisioned(self) -> bool:
        """Tell whether it is ready for the tests."""
        return self._port_file.is_file()

    def was_provisioned_with(self, fingerprint: str) -> bool:
        """Tell whether it was set up as *fingerprint* stands for."""
        path = self._fingerprint_file
        return path.is_file() and path.read_text(encoding="utf-8") == fingerprint

    def record(self, port: int, fingerprint: str) -> None:
        """Declare it ready: the tests run a worker per machine that is."""
        self._fingerprint_file.write_text(fingerprint, encoding="utf-8")
        self._port_file.write_text(f"{port}\n", encoding="utf-8")

    @property
    def _port_file(self) -> Path:
        return self.directory / "port"

    @property
    def _fingerprint_file(self) -> Path:
        return self.directory / "fingerprint"


def provisioned_machines() -> list[MachineState]:
    """Return the machines that are ready for the tests, or were."""
    return [MachineState(int(p.parent.name)) for p in _STATES.glob("*/port")]


def forget_machines() -> None:
    """Declare none ready, so that one of an earlier start does not count."""
    for port_file in _STATES.glob("*/port"):
        port_file.unlink()
