import json
import subprocess

import pytest

from nbkp.config import (
    LocalVolume,
    LuksEncryptionConfig,
    UdisksMountConfig,
)
from nbkp.mountengine.errors import DeviceProbeError
from nbkp.mountengine.udisks.detection import (
    ActiveMount,
    detect_device_present,
    discover_cleartext_device,
    find_mount,
    find_mountpoint,
    resolve_effective_path,
    resolve_target_device,
    settle_udev,
)
from nbkp.mountengine.udisks.device import CleartextDevice, UuidDevice
from tests.fakes import FakeCommandRunner, completed

_UUID = "5941f273-f73c-44c5-a3ef-fae7248db1b6"
_DEVICE = UuidDevice(_UUID)
_CLEARTEXT = CleartextDevice("/dev/mapper/x")
_FINDMNT = [
    "findmnt",
    "--source",
    f"/dev/disk/by-uuid/{_UUID}",
    "-n",
    "--nofsroot",
    "-o",
    "SOURCE,TARGET",
]


def _local_vol(path: str | None = "/mnt/disk") -> LocalVolume:
    if path is None:
        return LocalVolume(
            slug="disk",
            mount=UdisksMountConfig(device_uuid=_UUID),
        )
    return LocalVolume(slug="disk", path=path)


def _mount_config(*, encrypted: bool) -> UdisksMountConfig:
    if encrypted:
        return UdisksMountConfig(
            device_uuid=_UUID,
            encryption=LuksEncryptionConfig(passphrase_id="disk"),
        )
    return UdisksMountConfig(device_uuid=_UUID)


def _lsblk(stdout: str) -> FakeCommandRunner:
    return FakeCommandRunner().on("lsblk", returns=completed(0, stdout))


class TestSettleUdev:
    def test_runs_udevadm_settle_with_a_timeout(self) -> None:
        run = FakeCommandRunner()
        settle_udev(_local_vol(), {}, run=run)
        [cmd] = run.commands
        assert cmd[:2] == ["udevadm", "settle"]
        assert any(arg.startswith("--timeout=") for arg in cmd)

    def test_a_timeout_is_ignored(self) -> None:
        """The probe after it decides: a busy udev queue must not fail the mount."""
        run = FakeCommandRunner().on("udevadm", returns=completed(1))
        settle_udev(_local_vol(), {}, run=run)

    @pytest.mark.parametrize("returncode", [126, 127])
    def test_a_udevadm_the_shell_cannot_run_is_a_probe_failure(
        self,
        returncode: int,
    ) -> None:
        run = FakeCommandRunner().on(
            "udevadm",
            returns=completed(returncode, stderr="udevadm: command not found"),
        )
        with pytest.raises(DeviceProbeError, match="udevadm settle"):
            settle_udev(_local_vol(), {}, run=run)

    def test_a_missing_local_udevadm_propagates(self) -> None:
        run = FakeCommandRunner().on("udevadm", returns=FileNotFoundError("udevadm"))
        with pytest.raises(FileNotFoundError):
            settle_udev(_local_vol(), {}, run=run)


class TestDetectDevicePresent:
    def test_device_present_when_test_succeeds(self) -> None:
        run = FakeCommandRunner().on("test", returns=completed(0))
        assert detect_device_present(_local_vol(), _DEVICE, {}, run=run)

    def test_not_present(self) -> None:
        run = FakeCommandRunner().on("test", returns=completed(1))
        assert not detect_device_present(_local_vol(), _DEVICE, {}, run=run)

    def test_passes_correct_command(self) -> None:
        run = FakeCommandRunner()
        detect_device_present(_local_vol(), _DEVICE, {}, run=run)
        assert run.commands == [["test", "-e", _DEVICE.path]]


class TestDiscoverCleartextDevice:
    def test_passes_lsblk_command(self) -> None:
        run = _lsblk(f"luks-{_UUID} crypt\n")
        discover_cleartext_device(_local_vol(), _DEVICE, {}, run=run)
        assert run.commands == [
            ["lsblk", "-rno", "NAME,TYPE", _DEVICE.path],
        ]

    def test_returns_mapper_for_crypt_child(self) -> None:
        # lsblk lists the parent (the LUKS container) and its crypt child.
        run = _lsblk(f"sdb part\nluks-{_UUID} crypt\n")
        device = discover_cleartext_device(_local_vol(), _DEVICE, {}, run=run)
        assert device == CleartextDevice(f"/dev/mapper/luks-{_UUID}")

    @pytest.mark.parametrize(("cascade", "name"), [(True, "tcrypt-9"), (False, "x_1")])
    def test_the_last_device_of_a_cascade_is_the_volumes(
        self,
        name: str,
        *,
        cascade: bool,
    ) -> None:
        run = _lsblk("sdb1 part\nx_1 crypt\ntcrypt-9 crypt\n")
        device = discover_cleartext_device(
            _local_vol(),
            _DEVICE,
            {},
            cascade=cascade,
            run=run,
        )
        assert device == CleartextDevice(f"/dev/mapper/{name}")

    def test_locked_returns_none(self) -> None:
        # No crypt child: container is still locked.
        run = _lsblk("sdb disk\nsdb1 part\n")
        assert discover_cleartext_device(_local_vol(), _DEVICE, {}, run=run) is None

    def test_absent_device_returns_none(self) -> None:
        # lsblk exits 32 when none of the requested devices exists.
        run = FakeCommandRunner().on("lsblk", returns=completed(32))
        assert discover_cleartext_device(_local_vol(), _DEVICE, {}, run=run) is None

    def test_lsblk_failure_raises(self) -> None:
        # A failed probe is not "locked": callers must not act on a guess.
        run = FakeCommandRunner().on(
            "lsblk",
            returns=completed(127, stderr="lsblk: command not found"),
        )
        with pytest.raises(DeviceProbeError) as exc_info:
            discover_cleartext_device(_local_vol(), _DEVICE, {}, run=run)
        assert exc_info.value.returncode == 127


class TestResolveTargetDevice:
    def test_unencrypted_is_by_uuid(self) -> None:
        run = FakeCommandRunner()
        device = resolve_target_device(
            _local_vol(),
            _mount_config(encrypted=False),
            {},
            run=run,
        )
        assert device == _DEVICE
        assert run.commands == []

    def test_encrypted_discovers_cleartext(self) -> None:
        run = _lsblk(f"sdb part\nluks-{_UUID} crypt\n")
        device = resolve_target_device(
            _local_vol(),
            _mount_config(encrypted=True),
            {},
            run=run,
        )
        assert device == CleartextDevice(f"/dev/mapper/luks-{_UUID}")

    def test_encrypted_locked_returns_none(self) -> None:
        run = _lsblk("sdb part\n")
        assert (
            resolve_target_device(
                _local_vol(),
                _mount_config(encrypted=True),
                {},
                run=run,
            )
            is None
        )


class TestFindMountpoint:
    def test_passes_findmnt_command(self) -> None:
        run = FakeCommandRunner().on(
            "findmnt",
            returns=completed(0, "/dev/sdb1 /mnt/disk\n"),
        )
        find_mountpoint(_local_vol(), _CLEARTEXT, {}, run=run)
        assert run.commands == [
            [
                "findmnt",
                "--source",
                "/dev/mapper/x",
                "-n",
                "--nofsroot",
                "-o",
                "SOURCE,TARGET",
            ],
        ]

    def test_mounted_returns_target(self) -> None:
        run = FakeCommandRunner().on(
            "findmnt",
            returns=completed(0, "/dev/sdb1 /mnt/disk\n"),
        )
        assert find_mountpoint(_local_vol(), _CLEARTEXT, {}, run=run) == ("/mnt/disk")

    def test_unmounted_returns_none(self) -> None:
        run = FakeCommandRunner().on("findmnt", returns=completed(1))
        assert find_mountpoint(_local_vol(), _CLEARTEXT, {}, run=run) is None

    def test_empty_output_returns_none(self) -> None:
        run = FakeCommandRunner().on("findmnt", returns=completed(0, "\n"))
        assert find_mountpoint(_local_vol(), _CLEARTEXT, {}, run=run) is None

    @pytest.mark.parametrize(
        ("returncode", "stderr"),
        [
            (127, "findmnt: command not found"),
            (1, "findmnt: cannot open /proc/self/mountinfo"),
        ],
    )
    def test_findmnt_failure_raises(self, returncode: int, stderr: str) -> None:
        """A failed findmnt is not "not mounted": umount would skip the unmount."""
        run = FakeCommandRunner().on(
            "findmnt",
            returns=completed(returncode, stderr=stderr),
        )
        with pytest.raises(DeviceProbeError) as exc_info:
            find_mountpoint(_local_vol(), _CLEARTEXT, {}, run=run)
        assert (exc_info.value.command, exc_info.value.returncode) == (
            "findmnt",
            returncode,
        )


class TestFindMount:
    """
    A btrfs filesystem on several devices, mounted by another than its link's.

    ``findmnt --source <by-uuid link>`` then finds nothing.
    """

    @staticmethod
    def _host(btrfs: subprocess.CompletedProcess[str]) -> FakeCommandRunner:
        return (
            FakeCommandRunner()
            .on("findmnt", "--source", returns=completed(1))
            .on("findmnt", "-t", "btrfs", returns=btrfs)
        )

    @staticmethod
    def _btrfs_mounts(*uuids: str | None) -> subprocess.CompletedProcess[str]:
        mounts = [
            {"uuid": uuid, "source": f"/dev/sd{letter}", "target": f"/mnt/{letter}"}
            for uuid, letter in zip(uuids, "abc", strict=False)
        ]
        return completed(0, json.dumps({"filesystems": mounts}))

    def test_mount_is_reported_by_its_node_not_its_link(self) -> None:
        """Regression: udev can repoint the link before udisks resolves it."""
        run = FakeCommandRunner().on(
            "findmnt",
            returns=completed(0, "/dev/sdb1 /mnt/my disk\n"),
        )
        assert find_mount(_local_vol(), _DEVICE, {}, run=run) == ActiveMount(
            device="/dev/sdb1",
            mountpoint="/mnt/my disk",
        )
        assert run.commands == [_FINDMNT]

    def test_btrfs_mounted_by_another_device_is_found_by_uuid(self) -> None:
        run = self._host(self._btrfs_mounts(None, "another-uuid", _UUID))
        assert find_mount(_local_vol(), _DEVICE, {}, run=run) == ActiveMount(
            device="/dev/sdc",
            mountpoint="/mnt/c",
        )

    @pytest.mark.parametrize(
        "uuids",
        [pytest.param((), id="none"), pytest.param(("another-uuid",), id="another")],
    )
    def test_other_btrfs_mounts_are_not_the_volume(self, uuids: tuple[str]) -> None:
        run = self._host(self._btrfs_mounts(*uuids))
        assert find_mount(_local_vol(), _DEVICE, {}, run=run) is None

    def test_host_without_btrfs_mounts_returns_none(self) -> None:
        run = self._host(completed(1))
        assert find_mount(_local_vol(), _DEVICE, {}, run=run) is None

    def test_failed_btrfs_query_raises(self) -> None:
        run = self._host(completed(1, stderr="findmnt: cannot open mountinfo"))
        with pytest.raises(DeviceProbeError):
            find_mount(_local_vol(), _DEVICE, {}, run=run)


class TestResolveEffectivePath:
    def test_declared_path_is_authoritative(self) -> None:
        # Option A: volume.path declared — returned directly, no probing.
        run = FakeCommandRunner()
        path = resolve_effective_path(
            _local_vol("/mnt/disk"),
            _mount_config(encrypted=False),
            {},
            run=run,
        )
        assert path == "/mnt/disk"
        assert run.commands == []

    def test_discovered_path_when_omitted(self) -> None:
        # Option B: no volume.path — discover via findmnt.
        run = FakeCommandRunner().on(
            "findmnt",
            returns=completed(0, "/dev/sdb1 /run/media/backup/label\n"),
        )
        path = resolve_effective_path(
            _local_vol(None),
            _mount_config(encrypted=False),
            {},
            run=run,
        )
        assert path == "/run/media/backup/label"
        assert run.commands == [_FINDMNT]

    def test_omitted_path_device_locked_returns_none(self) -> None:
        run = _lsblk("sdb part\n")
        assert (
            resolve_effective_path(
                _local_vol(None),
                _mount_config(encrypted=True),
                {},
                run=run,
            )
            is None
        )
        # No cleartext device: nothing to look up a mountpoint for.
        assert run.commands_starting_with("findmnt") == []

    def test_omitted_path_unmounted_returns_none(self) -> None:
        run = FakeCommandRunner().on("findmnt", returns=completed(1))
        assert (
            resolve_effective_path(
                _local_vol(None),
                _mount_config(encrypted=False),
                {},
                run=run,
            )
            is None
        )
