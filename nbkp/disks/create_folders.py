"""Which encrypted folders of the config are still to be created on Linux hosts."""

from collections.abc import Collection, Sequence
from functools import partial

from nbkp.config import (
    Config,
    FscryptMountConfig,
    GocryptfsMountConfig,
    SshEndpointSlug,
    Volume,
    VolumeSlug,
)
from nbkp.disks.creation import CREATABLE, Creation, CreationKind
from nbkp.disks.probing import ProbeProblem, by_host, probe_drive, user_on
from nbkp.disks.selection import lifecycle_volumes
from nbkp.mountengine.errors import DeviceProbeError
from nbkp.mountengine.folder_create import (
    FSCRYPT,
    FSCRYPT_FILESYSTEM,
    GOCRYPTFS_CONFIG_FILE,
    NewFolder,
)
from nbkp.mountengine.udisks.drive_layout import CreationProblem, CreationProblemKind
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints

type _FolderMount = GocryptfsMountConfig | FscryptMountConfig

# It can be installed later: what is there is then not known to be encrypted.
_FSCRYPT_STATUS = 'command -v fscrypt >/dev/null && fscrypt status "$1"'


def plan_folder_creation(
    config: Config,
    resolved: ResolvedEndpoints,
    names: list[VolumeSlug] | None = None,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> list[Creation]:
    """Return what can be created of the encrypted folders, changing nothing."""
    return [
        _plan(volume, _new_folder(volume, mount, resolved, ""), resolved, run)
        for volume, mount in _folders(config, resolved, names)
    ]


def new_folders(
    config: Config,
    resolved: ResolvedEndpoints,
    plan: Sequence[Creation],
    local_user: str,
) -> dict[SshEndpointSlug, list[NewFolder]]:
    """Return, by host, the folders that *plan* says can be created."""
    creatable = [c.volume_slug for c in plan if c.kind in CREATABLE]
    return by_host(
        [
            (volume, _new_folder(volume, mount, resolved, local_user))
            for volume, mount in _folders(config, resolved, creatable)
        ],
        resolved,
    )


def _folders(
    config: Config,
    resolved: ResolvedEndpoints,
    names: Collection[VolumeSlug] | None,
) -> list[tuple[Volume, _FolderMount]]:
    return [
        (volume, mount)
        for _, volume, mount in lifecycle_volumes(
            config,
            resolved,
            list(names) if names is not None else None,
        )
        if isinstance(mount, GocryptfsMountConfig | FscryptMountConfig)
    ]


def _new_folder(
    volume: Volume,
    mount: _FolderMount,
    resolved: ResolvedEndpoints,
    local_user: str,
) -> NewFolder:
    # The config requires a path with these engines.
    path = volume.path or ""
    return NewFolder(
        volume.slug,
        mount.encrypted_dir if isinstance(mount, GocryptfsMountConfig) else path,
        path,
        user_on(volume, resolved) or local_user,
        tool=mount.engine,
    )


def _plan(
    volume: Volume,
    folder: NewFolder,
    resolved: ResolvedEndpoints,
    run: VolumeCommandRunner,
) -> Creation:
    found = probe_drive(volume, partial(_read, volume, folder, resolved, run))
    match found:
        case ProbeProblem():
            return Creation(volume.slug, CreationKind.NOT_READ, found)
        case CreationProblem():
            return Creation(volume.slug, CreationKind.INCOMPLETE, found)
        case _:
            return Creation(volume.slug, found)


def _read(
    volume: Volume,
    folder: NewFolder,
    resolved: ResolvedEndpoints,
    run: VolumeCommandRunner,
) -> CreationKind | CreationProblem:
    """Return whether *folder* can be created. Raises :class:`DeviceProbeError`."""

    def read(*command: str, fine: Collection[int] = (0,)) -> tuple[bool, str]:
        result = run(list(command), volume, resolved, idempotent=True)
        if result.returncode not in fine:
            raise DeviceProbeError(command[0], result.returncode, result.stderr)
        return result.returncode == 0, result.stdout

    def test(option: str, path: str) -> bool:
        # It exits with 1 for what is not there.
        return read("test", option, path, fine=(0, 1))[0]

    def holds_files(path: str) -> bool:
        return test("-e", path) and read("ls", "-A", "--", path)[1] != ""

    # Only Linux has it, and nbkp opens such a folder on no other system.
    read("findmnt", "--version")
    is_fscrypt = folder.tool == FSCRYPT
    if (
        test("-d", folder.path)
        and read("sh", "-c", _FSCRYPT_STATUS, "sh", folder.path, fine=(0, 1, 127))[0]
        if is_fscrypt
        else test("-e", f"{folder.encrypted_dir}/{GOCRYPTFS_CONFIG_FILE}")
    ):
        return CreationKind.EXISTS
    elif not test("-d", folder.parent):
        return CreationKind.NOT_ATTACHED
    elif holds_files(folder.encrypted_dir) or holds_files(folder.path):
        return CreationKind.NOT_EMPTY
    elif is_fscrypt:
        command = ("findmnt", "--noheadings", "--output", "FSTYPE", "--target")
        filesystem = read(*command, folder.parent)[1].strip()
        return (
            CreationKind.READY
            if filesystem == FSCRYPT_FILESYSTEM
            else CreationProblem(CreationProblemKind.FSCRYPT_FILESYSTEM, filesystem)
        )
    elif test("-e", folder.new_dir):
        return CreationKind.UNFINISHED
    else:
        return CreationKind.READY
