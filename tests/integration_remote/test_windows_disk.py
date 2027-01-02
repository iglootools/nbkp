"""
Integration tests: backups to encrypted storage that Windows provides.

A disk that it attaches and detaches, and a disk image on one of its drives.
"""

import stat
import subprocess
import sys
from collections.abc import Generator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import SecretStr

from nbkp.backup.pipeline import run_backup
from nbkp.cliwiring.runtime import Runtime
from nbkp.config import (
    Config,
    CredentialProvider,
    LocalVolume,
    LuksEncryptionConfig,
    RemoteVolume,
    RsyncSyncConfig,
    SnapshotsConfig,
    SshEndpoint,
    SyncEndpoint,
    UdisksMountConfig,
)
from nbkp.lockfile import LOCK_FILE
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.sync import RunOptions, SyncOutcome
from nbkp.sync.testkit.seed import create_seed_sentinels
from tests._runtime import Capability
from tests._runtime.wsl2 import WITHOUT_PERMISSIONS
from tests._runtime.wsl2.disk import WindowsDisk, open_windows_disk
from tests._storage_fixtures import LUKS_PASSPHRASE

pytestmark = pytest.mark.needs(Capability.WINDOWS_DISK)

_ATTACHED = [SyncOutcome.SUCCESS, SyncOutcome.SUCCESS]
# The second sync reads what the first brings, so it does not run without it.
_NOT_ATTACHED = [SyncOutcome.SKIPPED, SyncOutcome.CANCELLED]

# Each reads the passphrase from its input. $1 is the device, and $2 the owner of the
# filesystem.
_FORMAT = """
set -euo pipefail
cryptsetup luksFormat --batch-mode --pbkdf pbkdf2 --pbkdf-force-iterations 1000 "$1" -
"""
_FILL = """
set -euo pipefail
cryptsetup open "$1" nbkp-windows-disk -
root=$(mktemp -d)
mkfs.ext4 -q /dev/mapper/nbkp-windows-disk
mount /dev/mapper/nbkp-windows-disk "$root"
identify() { printf 'version: 3\\nid: "%s"\\n' "$(cat /proc/sys/kernel/random/uuid)"; }
identify > "$root"/.nbkp-vol
identify | tee "$root"/.nbkp-src > "$root"/.nbkp-dst
mkdir "$root"/snapshots
ln -s /dev/null "$root"/latest
chown -Rh "$2:$2" "$root"
umount "$root"
cryptsetup close nbkp-windows-disk
cryptsetup luksUUID "$1"
"""
_ATTACH_IMAGE = 'truncate --size 32M "$1" && losetup --find --show "$1"'
_COUNT_LINKS = """
set -euo pipefail
device=$(losetup --find --show "$1")
cryptsetup open "$device" nbkp-windows-disk -
root=$(mktemp -d)
mount -o ro /dev/mapper/nbkp-windows-disk "$root"
stat --format %h "$root"/snapshots/*/data
umount "$root"
cryptsetup close nbkp-windows-disk
losetup --detach "$device"
"""


@dataclass(frozen=True)
class _EncryptedDisk:
    disk: WindowsDisk
    luks_uuid: str


@pytest.fixture
def encrypted_disk(storage_endpoint: SshEndpoint) -> Generator[_EncryptedDisk]:
    """Create a disk with a LUKS container that holds a volume, detached."""
    assert storage_endpoint.user is not None
    with open_windows_disk() as disk:
        device = disk.attach()
        _run_as_root(_FORMAT, device)
        luks_uuid = _run_as_root(_FILL, device, storage_endpoint.user)
        disk.detach()
        yield _EncryptedDisk(disk, luks_uuid)


def _run_as_root(script: str, *args: str) -> str:
    return subprocess.run(
        ["sudo", "bash", "-c", script, "bash", *args],
        input=LUKS_PASSPHRASE,
        check=True,
        stdout=subprocess.PIPE,
        text=True,
    ).stdout.strip()


def test_the_disk_is_backed_up_to_while_windows_attaches_it(
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
    encrypted_disk: _EncryptedDisk,
) -> None:
    config = _config(
        tmp_path,
        storage_endpoint,
        _encrypted(device_uuid=encrypted_disk.luks_uuid),
    )
    (tmp_path / "src" / "data").write_text("content")

    assert _run(config, tmp_path) == _NOT_ATTACHED

    encrypted_disk.disk.attach()
    assert _run(config, tmp_path) == _ATTACHED
    assert (tmp_path / "back" / "data").read_text() == "content"

    # The run has unmounted and locked it, or it could not go.
    encrypted_disk.disk.detach()
    assert _run(config, tmp_path) == _NOT_ATTACHED


def test_an_image_on_a_windows_drive_keeps_what_the_drive_does_not(
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
) -> None:
    """The drive is mounted as WSL does by default, so it keeps no permissions."""
    assert storage_endpoint.user is not None
    directory = Path(
        _run_as_root('mktemp -d -p "$1"', str(WITHOUT_PERMISSIONS / "Users/Public")),
    )
    try:
        image = str(directory / "backups.img")
        device = _run_as_root(_ATTACH_IMAGE, image)
        _run_as_root(_FORMAT, device)
        luks_uuid = _run_as_root(_FILL, device, storage_endpoint.user)
        _run_as_root('losetup --detach "$1"', device)
        mount = _encrypted(device_uuid=luks_uuid, image=image)
        config = _config(tmp_path, storage_endpoint, mount)
        data = tmp_path / "src" / "data"
        data.write_text("content")
        data.chmod(0o640)

        for _ in range(2):
            assert _run(config, tmp_path) == _ATTACHED

        assert stat.S_IMODE((tmp_path / "back" / "data").stat().st_mode) == 0o640
        # Both snapshots have the same file.
        assert _run_as_root(_COUNT_LINKS, image).split() == ["2", "2"]
    finally:
        _run_as_root('rm -rf "$1"', str(directory))


def _encrypted(*, device_uuid: str, image: str | None = None) -> UdisksMountConfig:
    return UdisksMountConfig(
        device_uuid=device_uuid,
        image=image,
        encryption=LuksEncryptionConfig(passphrase_id="windows-disk"),
    )


def _config(
    tmp_path: Path,
    endpoint: SshEndpoint,
    mount: UdisksMountConfig,
) -> Config:
    """Return a sync from ``src`` to the disk, and one from the disk to ``back``."""
    config = Config(
        credential_provider=CredentialProvider.PROMPT,
        ssh_endpoints={endpoint.slug: endpoint},
        volumes={
            "src": LocalVolume(slug="src", path=str(tmp_path / "src")),
            "disk": RemoteVolume(
                slug="disk",
                ssh_endpoint=endpoint.slug,
                mount=mount,
            ),
            "back": LocalVolume(slug="back", path=str(tmp_path / "back")),
        },
        sync_endpoints={
            "src": SyncEndpoint(slug="src", volume="src"),
            "disk": SyncEndpoint(
                slug="disk",
                volume="disk",
                snapshots=SnapshotsConfig(engine="hard-link"),
            ),
            "back": SyncEndpoint(slug="back", volume="back"),
        },
        syncs={
            "backup": RsyncSyncConfig(
                slug="backup",
                source="src",
                destination="disk",
            ),
            "restore": RsyncSyncConfig(
                slug="restore",
                source="disk",
                destination="back",
            ),
        },
    )
    # Those of the disk are on it already.
    create_seed_sentinels(config)
    return config


def _run(config: Config, tmp_path: Path) -> list[SyncOutcome]:
    outcome = run_backup(
        config,
        RunOptions(
            clock=lambda: datetime.now(UTC),
            platform=sys.platform,
            resolved_endpoints=resolve_all_endpoints(config),
        ),
        Runtime(prompt_credential=lambda _: SecretStr(LUKS_PASSPHRASE)),
        lock_file=tmp_path / LOCK_FILE,
    )
    return [result.outcome for result in outcome.pipeline.results]
