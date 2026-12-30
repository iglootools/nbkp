"""Tests for nbkp.disks.mounting: which volumes a pass acts on, and in which order."""

import subprocess
from itertools import permutations

import paramiko
import pytest
from pydantic import SecretStr

from nbkp.config import (
    Config,
    LocalVolume,
    LuksEncryptionConfig,
    RemoteVolume,
    RsyncSyncConfig,
    SshEndpoint,
    SyncEndpoint,
    UdisksMountConfig,
    Volume,
    VolumeSlug,
)
from nbkp.disks.mounting import (
    mount_volumes,
    umount_volumes,
)
from nbkp.disks.plan import plan_lifecycle
from nbkp.disks.selection import mount_count
from nbkp.mountengine.capabilities import MountCapabilities
from nbkp.remote.endpoints import EndpointFilter, ResolvedEndpoints
from nbkp.remote.resolution import resolve_all_endpoints
from tests.fakes import FakeCommandRunner, completed

_ENC_UUID = "5941f273-f73c-44c5-a3ef-fae7248db1b6"
_USB_UUID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"

# ``lsblk``'s answer for an unlocked LUKS container.
_UNLOCKED = completed(0, f"sdb part\nluks-{_ENC_UUID} crypt\n")


def _mounted_at(
    path: str,
    source: str = f"/dev/mapper/luks-{_ENC_UUID}",
) -> subprocess.CompletedProcess[str]:
    return completed(0, f"{source} {path}\n")


def _encrypted_vol() -> LocalVolume:
    return LocalVolume(
        slug="encrypted",
        path="/mnt/encrypted",
        mount=UdisksMountConfig(
            device_uuid=_ENC_UUID,
            encryption=LuksEncryptionConfig(passphrase_id="encrypted"),
        ),
    )


def _unencrypted_vol() -> LocalVolume:
    return LocalVolume(
        slug="usb",
        path="/mnt/usb",
        mount=UdisksMountConfig(device_uuid=_USB_UUID),
    )


def _config_with_mount() -> Config:
    return Config(
        volumes={
            "enc": _encrypted_vol(),
            "usb": _unencrypted_vol(),
            "plain": LocalVolume(slug="plain", path="/mnt/plain"),
        },
        sync_endpoints={
            "ep-enc": SyncEndpoint(slug="ep-enc", volume="enc"),
            "ep-usb": SyncEndpoint(slug="ep-usb", volume="usb"),
            "ep-plain": SyncEndpoint(slug="ep-plain", volume="plain"),
        },
        syncs={
            "s1": RsyncSyncConfig(slug="s1", source="ep-enc", destination="ep-usb"),
            "s2": RsyncSyncConfig(slug="s2", source="ep-usb", destination="ep-plain"),
        },
    )


class TestMountVolumes:
    def test_only_mount_config_volumes(self) -> None:
        cfg = _config_with_mount()
        run = (
            FakeCommandRunner()
            .on("lsblk", returns=_UNLOCKED)
            .on("findmnt", returns=_mounted_at("/mnt/x"))
        )
        results = mount_volumes(
            cfg,
            {},
            lambda _passphrase_id: SecretStr("pass"),
            run=run,
        )
        # Only 2 volumes have mount config (enc, usb), not plain.
        assert [r.volume_slug for r in results] == ["encrypted", "usb"]
        assert all(r.success for r in results)
        assert {c.volume.slug for c in run.calls} == {"encrypted", "usb"}

    def test_filter_by_name(self) -> None:
        cfg = _config_with_mount()
        run = FakeCommandRunner().on("findmnt", returns=_mounted_at("/mnt/usb"))
        results = mount_volumes(
            cfg,
            {},
            lambda _passphrase_id: SecretStr("pass"),
            names=[VolumeSlug("usb")],
            run=run,
        )
        assert [r.volume_slug for r in results] == ["usb"]
        assert {c.volume.slug for c in run.calls} == {"usb"}

    def test_returns_list(self) -> None:
        cfg = _config_with_mount()
        run = FakeCommandRunner().on("test", "-e", returns=completed(1))
        results = mount_volumes(
            cfg,
            {},
            lambda _passphrase_id: SecretStr("pass"),
            run=run,
        )
        assert isinstance(results, list)
        assert all(not r.success for r in results)


class TestUmountVolumes:
    def test_reverse_order(self) -> None:
        cfg = _config_with_mount()
        slugs: list[str] = []
        umount_volumes(
            cfg,
            {},
            on_umount_start=slugs.append,
            run=FakeCommandRunner(),
        )
        # Should be reversed: usb first, then enc.
        assert slugs == ["usb", "enc"]

    def test_returns_list(self) -> None:
        cfg = _config_with_mount()
        results = umount_volumes(cfg, {}, run=FakeCommandRunner())
        assert isinstance(results, list)
        assert len(results) == 2


def _config_with_excluded_remote_mount() -> tuple[Config, ResolvedEndpoints]:
    """
    Build ``usb`` (local) and ``nas-drive`` (remote, only reachable from home).

    Resolved under ``--exclude-location home``.
    """
    cfg = Config(
        ssh_endpoints={
            "nas": SshEndpoint(slug="nas", host="nas.lan", location="home"),
        },
        volumes={
            "nas-drive": RemoteVolume(
                slug="nas-drive",
                ssh_endpoint="nas",
                path="/mnt/nas-drive",
                mount=UdisksMountConfig(device_uuid=_ENC_UUID),
            ),
            "usb": _unencrypted_vol(),
        },
    )
    resolved = resolve_all_endpoints(
        cfg,
        EndpointFilter(exclude_locations=["home"]),
        ssh_config=paramiko.SSHConfig(),
        lookup=lambda _host: {"192.168.1.10"},
    )
    return cfg, resolved


class TestLocationExcludedVolumes:
    """A volume excluded by location has no endpoint: nothing may reach it."""

    def test_mount_skips_excluded_volume(self) -> None:
        cfg, resolved = _config_with_excluded_remote_mount()
        run = FakeCommandRunner().on("findmnt", returns=_mounted_at("/mnt/usb"))
        results = mount_volumes(
            cfg,
            resolved,
            lambda _passphrase_id: SecretStr("pass"),
            run=run,
        )
        assert [r.volume_slug for r in results] == ["usb"]
        assert {c.volume.slug for c in run.calls} == {"usb"}

    def test_umount_skips_excluded_volume(self) -> None:
        cfg, resolved = _config_with_excluded_remote_mount()
        run = FakeCommandRunner()
        results = umount_volumes(cfg, resolved, run=run)
        assert [r.volume_slug for r in results] == ["usb"]
        assert {c.volume.slug for c in run.calls} == {"usb"}

    def test_mount_count_leaves_out_excluded_volume(self) -> None:
        cfg, resolved = _config_with_excluded_remote_mount()
        assert mount_count(cfg, resolved) == 1

    @pytest.mark.parametrize("mounting", [True, False])
    def test_plan_skips_excluded_volume(self, *, mounting: bool) -> None:
        cfg, resolved = _config_with_excluded_remote_mount()
        probed: list[str] = []

        def probe(volume: Volume, *_: object) -> MountCapabilities:
            probed.append(volume.slug)
            return MountCapabilities(device_present=False)

        plans = plan_lifecycle(cfg, resolved, mounting=mounting, probe=probe)

        assert [p.volume_slug for p in plans] == ["usb"]
        assert probed == ["usb"]


def _image_vol(slug: str, image: str) -> LocalVolume:
    mount = UdisksMountConfig(image=image, device_uuid=_USB_UUID)
    return LocalVolume(slug=slug, mount=mount)


class _Host:
    """A host where the image of a volume is there once its holder is mounted."""

    def __init__(self, held_by: dict[str, str]) -> None:
        self.held_by = held_by
        self.mounted: list[str] = []

    def __call__(
        self,
        cmd: list[str],
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        stdin: str | None = None,
        idempotent: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        del resolved_endpoints, stdin, idempotent
        # Mounting itself fails at once, with no device or image: only the order counts.
        is_image = cmd[:2] == ["test", "-e"] and cmd[2].endswith(".img")
        holder = self.held_by.get(volume.slug)
        there = is_image and (holder is None or holder in self.mounted)
        return completed(0 if there or cmd[0] == "sh" else 1)


def test_images_in_images_on_a_drive_without_any_path() -> None:
    volumes = [
        LocalVolume(slug="usb", mount=UdisksMountConfig(device_uuid=_USB_UUID)),
        _image_vol("outer", "/run/media/me/usb/outer.img"),
        _image_vol("inner", "/run/media/me/outer/inner.img"),
        _image_vol("innermost", "/run/media/me/inner/innermost.img"),
    ]
    held_by = {"outer": "usb", "inner": "outer", "innermost": "inner"}
    for shuffled in permutations(volumes):
        host = _Host(held_by)
        config = Config(volumes={v.slug: v for v in shuffled})
        mount_volumes(
            config,
            {},
            lambda _: SecretStr("x"),
            on_mount_start=host.mounted.append,
            run=host,
        )
        assert host.mounted == ["usb", "outer", "inner", "innermost"]


def test_an_image_that_is_nowhere_does_not_hold_up_the_others() -> None:
    gone = _image_vol("gone", "/run/media/me/usb/gone.img")
    there = _image_vol("there", "/run/media/me/usb/there.img")
    host = _Host({"gone": "never"})
    config = Config(volumes={v.slug: v for v in (gone, there)})
    results = mount_volumes(
        config,
        {},
        lambda _: SecretStr("x"),
        on_mount_start=host.mounted.append,
        run=host,
    )
    assert host.mounted == ["there", "gone"]
    assert len(results) == 2
