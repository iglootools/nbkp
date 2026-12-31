"""Finding, opening and closing a folder that gocryptfs encrypts."""

import json
import subprocess
from dataclasses import dataclass

from nbkp.config import CredentialId, GocryptfsMountConfig, Volume
from nbkp.mountengine.capabilities import MountToolCapabilities
from nbkp.mountengine.errors import DeviceProbeError
from nbkp.mountengine.folder_create import GOCRYPTFS, GOCRYPTFS_CONFIG_FILE
from nbkp.mountengine.folders import FolderEngine, FolderState, RunFn
from nbkp.mountengine.gocryptfs.checks import FUSERMOUNTS

_FILESYSTEM = "fuse.gocryptfs"

# Its exit codes are documented, and stay the same.
_WRONG_PASSPHRASE = 12

_NONE_FOUND = 1

# With the one of FUSE 3 when it is there: the other can be missing then.
_UNMOUNT_SCRIPT = (
    f'command -v {FUSERMOUNTS[0]} >/dev/null || exec {FUSERMOUNTS[1]} -u -- "$1"; '
    f'exec {FUSERMOUNTS[0]} -u -- "$1"'
)


@dataclass(frozen=True)
class GocryptfsFolder:
    """A folder that gocryptfs encrypts, and shows decrypted at *path*."""

    config: GocryptfsMountConfig
    path: str

    @property
    def tool(self) -> str:
        """Return the name of the program that opens it."""
        return GOCRYPTFS

    @property
    def folder(self) -> str:
        """Return the path of the folder with the encrypted files."""
        return self.config.encrypted_dir

    @property
    def passphrase_id(self) -> CredentialId:
        """Return the id of its passphrase."""
        return self.config.passphrase_id

    @property
    def open_command(self) -> list[str]:
        """Return what opens it. It reads stdin when that is no terminal."""
        return [GOCRYPTFS, "-q", "--", self.folder, self.path]

    def build_close_command(self, opened_at: str) -> list[str]:
        """Return what closes it, as the user who opened it."""
        return ["sh", "-c", _UNMOUNT_SCRIPT, "sh", opened_at]

    def read(self, run: RunFn) -> FolderState:
        """Return its state, from its config file and the mounts of the host."""
        config = f"{self.folder}/{GOCRYPTFS_CONFIG_FILE}"
        return FolderState(
            present=run(["test", "-e", config], idempotent=True).returncode == 0,
            opened_at=self._find_mountpoint(run),
        )

    def _find_mountpoint(self, run: RunFn) -> str | None:
        # The kernel has the path without any link, and gocryptfs keeps the source as
        # it was given.
        path, folder = (_without_links(p, run) for p in (self.path, self.folder))
        sources = {_as_source(self.folder), _as_source(folder)}
        targets = [
            mount["target"] for mount in _read_mounts(run) if mount["source"] in sources
        ]
        # It can be open in several places.
        return self.path if path in targets else next(iter(targets), None)

    def is_wrong_passphrase(self, result: subprocess.CompletedProcess[str]) -> bool:
        """Return whether opening it failed on the passphrase alone."""
        return result.returncode == _WRONG_PASSPHRASE

    def is_busy(self, result: subprocess.CompletedProcess[str]) -> bool:
        """Return whether closing it failed on a file that is open."""
        return result.returncode != 0 and "busy" in result.stderr

    def lacks_tools(self, tools: MountToolCapabilities) -> bool:
        """Return whether *tools* say that the host cannot read or open it."""
        return False in {tools.has_gocryptfs, tools.has_findmnt}


def _as_source(folder: str) -> str:
    """Return how gocryptfs names *folder* in the mounts: a comma would end it there."""
    return folder.replace(",", "_")


def _without_links(path: str, run: RunFn) -> str:
    # It fails when the folder around it is not there.
    result = run(["readlink", "-f", "--", path], idempotent=True)
    return result.stdout.removesuffix("\n") if result.returncode == 0 else path


def _read_mounts(run: RunFn) -> list[dict[str, str]]:
    """Return the open folders. Raises :class:`DeviceProbeError`."""
    command = "findmnt"
    result = run(
        [
            *(command, "--json", "--list", "--output", "SOURCE,TARGET"),
            *("--type", _FILESYSTEM),
        ],
        idempotent=True,
    )
    if result.returncode == _NONE_FOUND and not result.stdout.strip():
        return []
    try:
        return [
            {name: str(mount[name]) for name in ("source", "target")}
            for mount in json.loads(result.stdout)["filesystems"]
        ]
    except (json.JSONDecodeError, KeyError) as e:
        raise DeviceProbeError(command, result.returncode, result.stderr) from e


def gocryptfs_engine(config: GocryptfsMountConfig) -> FolderEngine:
    """Return the engine that opens the folder *config* names."""

    def folder_of(volume: Volume) -> GocryptfsFolder:
        # The config requires one with this engine.
        return GocryptfsFolder(config, volume.path or "")

    return FolderEngine(folder_of)
