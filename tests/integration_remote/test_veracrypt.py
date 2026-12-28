"""
Integration tests: a VeraCrypt volume, which nbkp unlocks through udisks over D-Bus.

VeraCrypt itself creates the volumes, on the storage host: cryptsetup, which udisks
uses, opens them but cannot create one.
"""

import uuid
from collections.abc import Callable, Generator

import pytest
from pydantic import SecretStr

from nbkp.config import (
    Config,
    RemoteVolume,
    SshEndpoint,
    UdisksMountConfig,
    VeraCryptEncryptionConfig,
    VolumeSlug,
)
from nbkp.disks.mounting import mount_volumes, umount_volumes
from nbkp.disks.output import mount_failure_detail, umount_failure_detail
from nbkp.disks.session import managed_mount
from nbkp.disks.status import check_mount_status
from nbkp.mountengine.results import MountFailureKind, UmountResult
from tests._runtimes import Capability
from tests._storage_fixtures import (
    resolved_endpoints_for,
    ssh_exec,
    ssh_run,
    udisks_diagnostics,
)
from tests._storage_fixtures.drives import assert_all_match

pytestmark = pytest.mark.needs(Capability.REMOTE_VERACRYPT)

_PASSWORD = "test-passphrase"
# Not 485, which is the same as none.
_PIM = 500
_CASCADE = "AES-Twofish-Serpent"

type CreateVolume = Callable[..., str]
"""Creates a volume, given its ``pim`` and its ``encryption``, and returns its path."""


def _password(_id: str) -> SecretStr:
    return SecretStr(_PASSWORD)


class _Host:
    """The storage host, with one VeraCrypt volume."""

    def __init__(self, endpoint: SshEndpoint, mount: UdisksMountConfig) -> None:
        self.endpoint = endpoint
        self.mount = mount
        self.volume = RemoteVolume(slug="vc", ssh_endpoint=endpoint.slug, mount=mount)
        self.config = Config(
            ssh_endpoints={endpoint.slug: endpoint},
            volumes={"vc": self.volume},
        )
        self.resolved = resolved_endpoints_for(endpoint, self.volume)

    def state(self) -> tuple[bool | None, bool | None, bool | None]:
        """Return whether the volume is attached, unlocked and mounted."""
        caps = check_mount_status(self.volume, self.mount, self.resolved)
        return caps.attached, caps.unlocked, caps.mounted

    def back_up(self) -> UmountResult:
        """Mount the volume, write to it, and leave it as it was found."""
        ends: list[UmountResult] = []
        with managed_mount(
            self.config,
            self.resolved,
            _password,
            on_umount_end=lambda _, result: ends.append(result),
        ) as (config, _):
            path = config.volumes[VolumeSlug("vc")].path
            assert path is not None, udisks_diagnostics(self.endpoint, self.volume)
            ssh_exec(self.endpoint, f"echo kept > '{path}/file'")
            assert ssh_run(self.endpoint, ["cat", f"{path}/file"]).stdout == "kept\n"
            assert self.state()[1:] == (True, True)
            assert_all_match(self.endpoint, self.config)
        [end] = ends
        return end


@pytest.fixture
def create(storage_endpoint: SshEndpoint) -> Generator[CreateVolume]:
    """Return what creates a volume on the host, which is removed after the test."""
    # A space, as nothing keeps a user from having one.
    path = f"/home/testuser/vera crypt {uuid.uuid4().hex}.hc"

    def create_volume(*, pim: int | None = None, encryption: str = "AES") -> str:
        ssh_run(
            storage_endpoint,
            [
                *("veracrypt", "--text", "--non-interactive", "--create", path),
                *("--size=1M", "--quick", "--volume-type=normal", "--filesystem=FAT"),
                *(f"--encryption={encryption}", "--hash=SHA-512", f"--pim={pim or 0}"),
                *("--keyfiles=", f"--password={_PASSWORD}"),
                "--random-source=/dev/urandom",
            ],
        )
        return path

    yield create_volume
    ssh_run(storage_endpoint, ["rm", "-f", path])


def _in_image(image: str, pim: int | None = None) -> UdisksMountConfig:
    return UdisksMountConfig(
        image=image,
        encryption=VeraCryptEncryptionConfig(passphrase_id="vc", pim=pim),
    )


class TestImage:
    @pytest.mark.parametrize(
        ("encryption", "pim"),
        [("AES", None), ("AES", _PIM), (_CASCADE, None)],
    )
    def test_is_left_detached(
        self,
        storage_endpoint: SshEndpoint,
        create: CreateVolume,
        encryption: str,
        pim: int | None,
    ) -> None:
        host = _Host(
            storage_endpoint,
            _in_image(create(pim=pim, encryption=encryption), pim),
        )
        assert host.state() == (False, False, False)
        end = host.back_up()
        assert end.success, umount_failure_detail(end)
        assert host.state() == (False, False, False)

    def test_mounting_it_twice_changes_nothing(
        self,
        storage_endpoint: SshEndpoint,
        create: CreateVolume,
    ) -> None:
        host = _Host(storage_endpoint, _in_image(create(encryption=_CASCADE)))
        first, second = (
            mount_volumes(host.config, host.resolved, _password)[0] for _ in range(2)
        )
        [end] = umount_volumes(host.config, host.resolved)
        assert first.success, mount_failure_detail(first)
        assert second.effective_path == first.effective_path
        assert end.success, umount_failure_detail(end)
        assert host.state() == (False, False, False)

    @pytest.mark.slow
    def test_a_wrong_pim_leaves_it_detached(
        self,
        storage_endpoint: SshEndpoint,
        create: CreateVolume,
    ) -> None:
        host = _Host(storage_endpoint, _in_image(create(), _PIM))
        with managed_mount(host.config, host.resolved, _password) as (_, seen):
            reason = seen[VolumeSlug("vc")].mount_failure_reason
            assert reason is MountFailureKind.UNLOCK_FAILED
        assert host.state() == (False, False, False)


# Prints the partition's UUID. The volume starts at its first sector, as VeraCrypt makes
# it.
_PARTITION_SCRIPT = """\
truncate -s 4M "$2"
echo '2048,2048' | /usr/sbin/sfdisk --quiet --label "$3" "$2"
dd if="$1" of="$2" bs=512 seek=2048 conv=notrunc status=none
udisksctl loop-setup --file "$2" --no-user-interaction >/dev/null
udevadm settle
for file in /sys/block/loop*/loop/backing_file; do
    [ "$(cat "$file" 2>/dev/null)" = "$2" ] || continue
    device=${file#/sys/block/}
    device=/dev/${device%%/*}
    echo "$device"
    lsblk -no PARTUUID "${device}p1"
done
"""


@pytest.mark.parametrize("in_image", [False, True])
@pytest.mark.parametrize("label", ["gpt", "dos"])
def test_a_partition_is_left_locked(
    storage_endpoint: SshEndpoint,
    create: CreateVolume,
    label: str,
    *,
    in_image: bool,
) -> None:
    volume = create()
    drive = f"/home/testuser/drive-{uuid.uuid4().hex}.img"
    found = ssh_run(
        storage_endpoint,
        ["sh", "-c", _PARTITION_SCRIPT, "sh", volume, drive, label],
    )
    device, partition_uuid = found.stdout.split()
    # The script attaches it: nbkp leaves it so.
    attached = True if in_image else None
    try:
        host = _Host(
            storage_endpoint,
            UdisksMountConfig(
                image=drive if in_image else None,
                partition_uuid=partition_uuid.upper(),
                encryption=VeraCryptEncryptionConfig(passphrase_id="vc"),
            ),
        )
        assert host.state() == (attached, False, False)
        end = host.back_up()
        assert end.success, umount_failure_detail(end)
        assert host.state() == (attached, False, False)
    finally:
        ssh_run(
            storage_endpoint,
            ["udisksctl", "loop-delete", "-b", device, "--no-user-interaction"],
        )
        ssh_run(storage_endpoint, ["rm", drive])
