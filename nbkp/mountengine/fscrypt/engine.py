"""Finding, unlocking and locking a folder that fscrypt encrypts."""

import re
import subprocess
from dataclasses import dataclass

from nbkp.config import CredentialId, FscryptMountConfig, Volume
from nbkp.mountengine.capabilities import MountToolCapabilities
from nbkp.mountengine.errors import DeviceProbeError
from nbkp.mountengine.folder_create import FSCRYPT, NOT_ENCRYPTED
from nbkp.mountengine.folders import FolderEngine, FolderState, RunFn

# fscrypt exits with 1 whatever fails. It is not translated.
_UNLOCKED = re.compile(r"^Unlocked: +(Yes|No|Partially)\b", re.MULTILINE)
_WRONG_PASSPHRASE = "incorrect key provided"  # noqa: S105 -- what it prints
_BUSY = "still open"


@dataclass(frozen=True)
class FscryptFolder:
    """A folder that fscrypt encrypts, whose files show in it once it is unlocked."""

    config: FscryptMountConfig
    path: str

    @property
    def tool(self) -> str:
        """Return the name of the program that opens it."""
        return FSCRYPT

    @property
    def folder(self) -> str:
        """Return the path of the folder, where its files show too."""
        return self.path

    @property
    def passphrase_id(self) -> CredentialId:
        """Return the id of its passphrase."""
        return self.config.passphrase_id

    @property
    def open_command(self) -> list[str]:
        """Return what unlocks it. It reads stdin when that is no terminal."""
        return [FSCRYPT, "unlock", "--quiet", self.path]

    def build_close_command(self, opened_at: str) -> list[str]:
        """Return what locks it, as the user who unlocked it."""
        return [FSCRYPT, "lock", "--quiet", opened_at]

    def read(self, run: RunFn) -> FolderState:
        """Return its state, as fscrypt tells it."""
        if run(["test", "-d", self.path], idempotent=True).returncode != 0:
            return FolderState(present=False)
        result = run([FSCRYPT, "status", self.path], idempotent=True)
        if result.returncode != 0 and NOT_ENCRYPTED.search(result.stderr):
            return FolderState(present=False)
        found = _UNLOCKED.search(result.stdout)
        if result.returncode != 0 or found is None:
            command = f"{FSCRYPT} status"
            raise DeviceProbeError(command, result.returncode, result.stderr)
        return FolderState(
            present=True,
            opened_at=self.path if found[1] == "Yes" else None,
            is_half_closed=found[1] == "Partially",
        )

    def is_wrong_passphrase(self, result: subprocess.CompletedProcess[str]) -> bool:
        """Return whether unlocking it failed on the passphrase alone."""
        return result.returncode != 0 and _WRONG_PASSPHRASE in result.stderr

    def is_busy(self, result: subprocess.CompletedProcess[str]) -> bool:
        """Return whether locking it failed on a file that is open."""
        # The message is wrapped, at a width that depends on nothing known here.
        said = " ".join(result.stderr.split())
        return result.returncode != 0 and _BUSY in said

    def lacks_tools(self, tools: MountToolCapabilities) -> bool:
        """Return whether *tools* say that the host cannot read or open it."""
        return False in {tools.has_fscrypt, tools.fscrypt_set_up}


def fscrypt_engine(config: FscryptMountConfig) -> FolderEngine:
    """Return the engine that unlocks the folder at the path of a volume."""

    def folder_of(volume: Volume) -> FscryptFolder:
        # The config requires one with this engine.
        return FscryptFolder(config, volume.path or "")

    return FolderEngine(folder_of)
