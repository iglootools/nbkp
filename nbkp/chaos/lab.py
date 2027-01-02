"""A drive to break: made, prepared and backed up to as a user does, from a config."""

import hashlib
import os
import secrets
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Self

from pydantic import SecretStr

from nbkp.backup.pipeline import BackupPorts, run_backup
from nbkp.chaos.layouts import DRIVE, PASSPHRASE, PASSPHRASE_ID, Layout, mount_of
from nbkp.config import (
    Config,
    CredentialProvider,
    LocalVolume,
    RemoteVolume,
    RsyncSyncConfig,
    SnapshotsConfig,
    SshEndpoint,
    SyncEndpoint,
    VolumeSlug,
    load_config,
)
from nbkp.config.testkit import write_config
from nbkp.credentials import no_credential_fn
from nbkp.disks import creation_scripts, managed_mount, plan_creation
from nbkp.identity.init_handler import InitRequest, init_places
from nbkp.identity.scope import scope_of
from nbkp.lockfile import LOCK_FILE
from nbkp.preflight import VolumeErrorKind
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.remote.testkit.docker import ssh_run
from nbkp.remote.testkit.throwaway import attach_disk, run_as_root
from nbkp.sync import RunOptions, SyncFailureKind, SyncOutcome

_SOURCE = VolumeSlug("chaos-source")
_SUBDIR = "backups/files"
_FILE = "file"
_FILE_SIZE = 5_000_000


class LabError(RuntimeError):
    """The drive could not be made, broken or repaired."""


@dataclass(frozen=True)
class Reaction:
    """How nbkp took a run."""

    outcome: SyncOutcome | None
    """The sync's; ``None`` when nbkp refused to start it."""
    reasons: frozenset[VolumeErrorKind | SyncFailureKind]
    said: str = ""
    """What a tool printed about it."""


@dataclass(frozen=True)
class Lab:
    """
    A btrfs drive on a throwaway disk, and a backup that goes there.

    All about it is in *folder*, so that each command can pick it up again.
    """

    folder: Path
    config: Config
    options: RunOptions
    ports: BackupPorts

    @classmethod
    def load(cls, folder: Path, options: RunOptions, ports: BackupPorts) -> Self:
        """Return the one that :func:`create_lab` made in *folder*."""
        return cls(folder, load_config(config_dir(folder)), options, ports)

    @property
    def endpoint(self) -> SshEndpoint:
        """The host that the drive is plugged in to."""
        [endpoint] = self.config.ssh_endpoints.values()
        return endpoint

    @property
    def disk(self) -> str:
        """The link that the disk is found by."""
        return f"/dev/disk/by-id/nbkp-throwaway-{DRIVE}"

    def change_passphrase(self, passphrase: str) -> None:
        """Change the one that nbkp is given, and not that of the drive."""
        (self.folder / PASSPHRASE_ID).write_text(f"{passphrase}\n", encoding="utf-8")

    @contextmanager
    def mounted_drive(self) -> Generator[tuple[Config, str]]:
        """Mount the drive, and yield the config with its path, and the path."""
        failures = list[object]()
        resolved = resolve_all_endpoints(self.config)
        with managed_mount(
            self.config,
            resolved,
            lambda _: SecretStr(PASSPHRASE),
            on_mount_end=lambda _, result: (
                None if result.success else failures.append(result)
            ),
        ) as (mounted, _):
            if failures:
                message = f"The drive could not be mounted: {failures}"
                raise LabError(message)
            yield mounted, str(mounted.volumes[DRIVE].path)

    def backup(self) -> Reaction:
        """Run a backup of a file that changed, and return how it went."""
        self.change_source()
        options = replace(
            self.options,
            resolved_endpoints=resolve_all_endpoints(self.config),
        )
        done = run_backup(
            self.config,
            options,
            self.ports,
            lock_file=config_dir(self.folder) / LOCK_FILE,
        )
        errors = {
            error
            for status in done.pipeline.preflight.volume_statuses.values()
            for error in status.errors
        }
        match done.pipeline.results:
            case [result]:
                failure = {result.failure} if result.failure is not None else set()
                return Reaction(
                    result.outcome,
                    frozenset(errors | failure),
                    result.output,
                )
            case _:
                return Reaction(None, frozenset(errors))

    def change_source(self) -> None:
        """Write another file to back up."""
        # Random, as a filesystem that compresses would make room for anything else, and
        # of another size, as rsync skips a file of the same size and time.
        size = _FILE_SIZE + secrets.randbelow(_FILE_SIZE)
        (_source(self.folder) / _FILE).write_bytes(os.urandom(size))

    def is_backed_up(self) -> bool:
        """Whether the latest snapshot has what the last backup was to copy."""
        with self.mounted_drive() as (_, root):
            path = f"{root}/{_SUBDIR}/latest/{_FILE}"
            there = ssh_run(self.endpoint, ["sha256sum", path], check=False).stdout
        content = (_source(self.folder) / _FILE).read_bytes()
        return there.partition(" ")[0] == hashlib.sha256(content).hexdigest()


def config_dir(folder: Path) -> Path:
    """Return the directory for ``--config``."""
    return folder / "config"


def _source(folder: Path) -> Path:
    return folder / "source"


def create_lab(
    endpoint: SshEndpoint,
    folder: Path,
    layout: Layout,
    options: RunOptions,
    ports: BackupPorts,
) -> Lab:
    """
    Make a drive on *endpoint*, and back up to it once.

    Raises :class:`LabError` when that does not work, as a fault would show nothing.
    """
    config_dir(folder).mkdir()
    _source(folder).mkdir()
    disk = attach_disk(endpoint, DRIVE)
    write_config(config_dir(folder), _config(endpoint, disk, folder, layout))
    lab = Lab.load(folder, options, ports)
    lab.change_passphrase(PASSPHRASE)
    _create_drive(lab)
    _prepare_volumes(lab)
    before = lab.backup()
    if before.outcome is not SyncOutcome.SUCCESS:
        message = f"The backup fails before anything is broken: {before}"
        raise LabError(message)
    return lab


def _config(
    endpoint: SshEndpoint,
    disk: str,
    folder: Path,
    layout: Layout,
) -> Config:
    return Config(
        credential_provider=CredentialProvider.COMMAND,
        credential_command=["cat", f"{folder}/{{id}}"],
        ssh_endpoints={endpoint.slug: endpoint},
        volumes={
            _SOURCE: LocalVolume(slug=_SOURCE, path=str(_source(folder))),
            DRIVE: RemoteVolume(
                slug=DRIVE,
                ssh_endpoint=endpoint.slug,
                mount=mount_of(layout, disk),
            ),
        },
        sync_endpoints={
            "from": SyncEndpoint(slug="from", volume=_SOURCE),
            "to": SyncEndpoint(
                slug="to",
                volume=DRIVE,
                subdir=_SUBDIR,
                snapshots=SnapshotsConfig(engine="btrfs"),
            ),
        },
        syncs={"chaos": RsyncSyncConfig(slug="chaos", source="from", destination="to")},
    )


def _create_drive(lab: Lab) -> None:
    resolved = resolve_all_endpoints(lab.config)
    plan = plan_creation(lab.config, resolved)
    [script] = creation_scripts(lab.config, resolved, plan, "").values()
    typed = f"{DRIVE}\n{PASSPHRASE}\n{PASSPHRASE}\n"
    done = run_as_root(lab.endpoint, script, typed)
    if done.returncode != 0:
        message = f"The drive could not be created: {done.stdout}{done.stderr}"
        raise LabError(message)


def _prepare_volumes(lab: Lab) -> None:
    lab.change_source()  # An empty source is not marked.
    with lab.mounted_drive() as (mounted, _):
        done = init_places(
            InitRequest(
                config_dir(lab.folder) / LOCK_FILE,
                scope_of(mounted, tuple(mounted.volumes), tuple(mounted.syncs)),
                everything=True,
                system_disk=(_SOURCE,),
            ),
            mounted,
            resolve_all_endpoints(lab.config),
            credential_fn=no_credential_fn,
        )
    if not done.is_done():
        message = f"The volumes could not be prepared: {done}"
        raise LabError(message)
