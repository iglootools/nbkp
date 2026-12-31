"""An encrypted folder of the storage host, as the tests create and use it."""

import shlex
from dataclasses import dataclass

from pydantic import SecretStr

from nbkp.config import (
    Config,
    FscryptMountConfig,
    GocryptfsMountConfig,
    RemoteVolume,
    SshEndpoint,
    VolumeSlug,
)
from nbkp.disks.check import DriveCheckKind, check_drives
from nbkp.disks.create import creation_scripts, plan_creation
from nbkp.disks.create_folders import plan_folder_creation
from nbkp.disks.creation import CreationKind
from nbkp.disks.output import mount_failure_detail
from nbkp.disks.session import managed_mount
from nbkp.disks.status import check_mount_status
from nbkp.mountengine.results import MountResult, UmountResult
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.remote.testkit.throwaway import run_as_root
from tests._storage_fixtures import ssh_exec

PASSPHRASE = "it's a secret"
_DOCS = VolumeSlug("docs")


def answer_passphrase(_id: str) -> SecretStr:
    """Return the passphrase of every folder."""
    return SecretStr(PASSPHRASE)


@dataclass(frozen=True)
class EncryptedFolder:
    """An encrypted folder of the storage host, which may not be there yet."""

    endpoint: SshEndpoint
    mount: GocryptfsMountConfig | FscryptMountConfig
    path: str
    others: tuple[RemoteVolume, ...] = ()

    @property
    def volume(self) -> RemoteVolume:
        return RemoteVolume(
            slug=_DOCS,
            ssh_endpoint=self.endpoint.slug,
            path=self.path,
            mount=self.mount,
        )

    @property
    def config(self) -> Config:
        return Config(
            ssh_endpoints={self.endpoint.slug: self.endpoint},
            volumes={v.slug: v for v in (self.volume, *self.others)},
        )

    @property
    def encrypted_dir(self) -> str:
        """Return the folder that holds the encrypted files."""
        return (
            self.mount.encrypted_dir
            if isinstance(self.mount, GocryptfsMountConfig)
            else self.path
        )

    def kind(self) -> CreationKind:
        """Return what the script would do about it."""
        [creation] = plan_folder_creation(
            self.config,
            resolve_all_endpoints(self.config),
        )
        return creation.kind

    def script(self) -> str:
        """Return the script that creates it."""
        config, resolved = self.config, resolve_all_endpoints(self.config)
        plan = [
            *plan_creation(config, resolved),
            *plan_folder_creation(config, resolved),
        ]
        [script] = creation_scripts(config, resolved, plan, "nobody").values()
        return script

    def run(self, script: str) -> tuple[int, str]:
        """Run *script*, typing the passphrase twice."""
        done = run_as_root(self.endpoint, script, f"{PASSPHRASE}\n" * 2)
        return done.returncode, done.stdout + done.stderr

    def is_open(self) -> bool | None:
        """Return whether its files show, as nbkp finds it."""
        resolved = resolve_all_endpoints(self.config)
        caps = check_mount_status(self.volume, self.mount, resolved)
        assert caps.device_present is True
        assert caps.unlocked is caps.mounted
        return caps.mounted

    def back_up(self) -> UmountResult:
        """Open it, write to it, and leave it as it was found."""
        ends = dict[str, UmountResult]()
        with managed_mount(
            self.config,
            resolve_all_endpoints(self.config),
            answer_passphrase,
            on_mount_end=_assert_mounted,
            on_umount_end=lambda slug, result: ends.update({slug: result}),
        ):
            assert self.is_open() is True
            # As hard-link snapshots do.
            links = ssh_exec(
                self.endpoint,
                f"cd {shlex.quote(self.path)} && echo kept >file &&"
                " ln -f file linked && stat --format=%h file",
            )
            assert links.stdout == "2\n"
            [checked] = [
                check
                for check in check_drives(
                    self.config,
                    resolve_all_endpoints(self.config),
                )
                if check.volume_slug == _DOCS
            ]
            assert checked.kind is DriveCheckKind.CHECKED
        return ends[_DOCS]


def _assert_mounted(_slug: str, result: MountResult) -> None:
    assert result.success, mount_failure_detail(result)
