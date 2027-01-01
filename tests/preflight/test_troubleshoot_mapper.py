"""
Tests for the cleartext-device name troubleshoot prints in fstab fixes.

``luks-<uuid>`` is only udisks's default name for an unlocked LUKS container: a
LUKS2 header label or an ``/etc/crypttab`` entry renames the mapper.  An fstab
line built from the container UUID therefore never matches on such a host, so
the fix prefers the device udisks actually created.

Discovery is a live probe (``lsblk``), done while *gathering* facts
(:func:`nbkp.preflight.gather_remediation_facts`, on a fake host here);
rendering only reads the gathered :class:`RemediationFacts`.
"""

from io import StringIO

import paramiko
import pytest
from rich.console import Console

from nbkp.cliwiring.invocation import Invocation
from nbkp.config import Config, LocalVolume, LuksEncryptionConfig, UdisksMountConfig
from nbkp.preflight import (
    RemediationFacts,
    TroubleshootIssue,
    collect_issues,
    gather_remediation_facts,
)
from nbkp.preflight.output import remediation as rem, troubleshoot as ts
from nbkp.preflight.status.ssh import SshEndpointDiagnostics, SshEndpointStatus
from nbkp.preflight.status.volume import (
    VolumeDiagnostics,
    VolumeErrorKind,
    VolumeStatus,
)
from tests.fakes import FakeCommandRunner, completed

_UUID = "5941f273-f73c-44c5-a3ef-fae7248db1b6"
_LABELLED = "/dev/mapper/seagate8tb-luks"


def _volume() -> LocalVolume:
    return LocalVolume(
        slug="seagate8tb",
        path="/mnt/seagate8tb",
        mount=UdisksMountConfig(
            device_uuid=_UUID,
            encryption=LuksEncryptionConfig(passphrase_id="seagate8tb"),
        ),
    )


def _mount(vol: LocalVolume) -> UdisksMountConfig:
    assert isinstance(vol.mount, UdisksMountConfig)
    return vol.mount


def _issues(vol: LocalVolume, error: VolumeErrorKind) -> list[TroubleshootIssue]:
    status = VolumeStatus(
        slug=vol.slug,
        config=vol,
        ssh_endpoint_status=SshEndpointStatus(
            slug="localhost",
            diagnostics=SshEndpointDiagnostics(),
            errors=[],
        ),
        diagnostics=VolumeDiagnostics(),
        errors=[error],
    )
    return collect_issues({}, {vol.slug: status}, {})


def _config(vol: LocalVolume) -> Config:
    return Config(volumes={vol.slug: vol})


class TestCleartextDeviceRendering:
    def test_prefers_the_discovered_mapper(self) -> None:
        """A LUKS2-labelled container unlocks as /dev/mapper/<label>."""
        vol = _volume()
        facts = RemediationFacts(cleartext_devices={vol.slug: _LABELLED})
        device, discovered = rem.cleartext_device(vol, _mount(vol), facts)
        assert device == _LABELLED
        assert discovered is True

    def test_falls_back_to_the_default_name_when_locked(self) -> None:
        """With no unlocked device to inspect, the derived name is all there is."""
        vol = _volume()
        device, discovered = rem.cleartext_device(
            vol,
            _mount(vol),
            RemediationFacts(),
        )
        assert device == f"/dev/mapper/luks-{_UUID}"
        assert discovered is False

    def test_does_not_derive_a_name_that_contradicts_discovery(self) -> None:
        """
        Regression: the UUID-derived name must not win over the real one.

        This is the bug the preference fixes — an fstab line naming
        /dev/mapper/luks-<uuid> on a host whose mapper is /dev/mapper/<label>
        silently never matches, so udisks mounts at /run/media instead.
        """
        vol = _volume()
        facts = RemediationFacts(cleartext_devices={vol.slug: _LABELLED})
        device, _ = rem.cleartext_device(vol, _mount(vol), facts)
        assert _UUID not in device

    def test_fstab_fix_renders_the_gathered_device(self) -> None:
        vol = _volume()
        ctx = rem.TroubleshootContext(
            invocation=Invocation(),
            config=Config(volumes={vol.slug: vol}),
            facts=RemediationFacts(cleartext_devices={vol.slug: _LABELLED}),
        )
        buf = StringIO()
        Console(file=buf, width=200, color_system=None).print(
            ts.format_issues(
                _issues(vol, VolumeErrorKind.FSTAB_MOUNTPOINT_MISMATCH),
                ctx,
            ),
        )
        out = buf.getvalue()
        assert f"{_LABELLED}  /mnt/seagate8tb" in out
        assert "The container is locked" not in out

    @pytest.mark.parametrize(
        ("mount", "spec"),
        [
            (UdisksMountConfig(device_uuid=_UUID), f"UUID={_UUID}"),
            (UdisksMountConfig(partition_uuid="A3AFAC02-02"), "PARTUUID=a3afac02-02"),
            (
                UdisksMountConfig(image="/srv/vm.img", logical_volume="vg/docs"),
                "/dev/mapper/vg-docs",
            ),
        ],
    )
    def test_fstab_fix_names_a_volume_without_encryption(
        self,
        mount: UdisksMountConfig,
        spec: str,
    ) -> None:
        vol = LocalVolume(slug="stick", path="/mnt/stick", mount=mount)
        ctx = rem.TroubleshootContext(invocation=Invocation(), config=_config(vol))
        buf = StringIO()
        Console(file=buf, width=200, color_system=None).print(
            ts.format_issues(
                _issues(vol, VolumeErrorKind.FSTAB_MOUNTPOINT_MISMATCH),
                ctx,
            ),
        )
        assert f" {spec}  /mnt/stick  " in buf.getvalue()


class TestCleartextDeviceGathering:
    def test_gathers_the_discovered_mapper(self) -> None:
        vol = _volume()
        run = FakeCommandRunner().on(
            "lsblk",
            returns=completed(stdout="sdb1 part\nseagate8tb-luks crypt\n"),
        )
        facts = gather_remediation_facts(
            _issues(vol, VolumeErrorKind.FSTAB_MOUNTPOINT_MISMATCH),
            _config(vol),
            {},
            run=run,
        )
        assert facts.cleartext_devices == {vol.slug: _LABELLED}
        assert run.commands == [
            ["lsblk", "-rno", "NAME,TYPE", f"/dev/disk/by-uuid/{_UUID}"],
        ]

    def test_locked_container_is_not_discovered(self) -> None:
        vol = _volume()
        # A locked container has no crypt child.
        run = FakeCommandRunner().on("lsblk", returns=completed(stdout="sdb1 part\n"))
        facts = gather_remediation_facts(
            _issues(vol, VolumeErrorKind.MOUNT_FAILED),
            _config(vol),
            {},
            run=run,
        )
        assert facts.cleartext_devices == {}
        assert len(run.commands) == 1

    def test_only_probes_for_fixes_that_print_a_device(self) -> None:
        vol = _volume()
        run = FakeCommandRunner()
        facts = gather_remediation_facts(
            _issues(vol, VolumeErrorKind.UNLOCK_FAILED),
            _config(vol),
            {},
            run=run,
        )
        assert facts.cleartext_devices == {}
        assert run.commands == []

    def test_survives_a_missing_lsblk(self) -> None:
        """
        Troubleshoot output must never raise — it is the error path itself.

        `nbkp demo output` renders these fixes on machines with no udisks and no
        lsblk at all, so a discovery that explodes has to degrade to the derived
        name instead of propagating.
        """
        vol = _volume()
        run = FakeCommandRunner().on(
            "lsblk",
            returns=FileNotFoundError(2, "No such file or directory", "lsblk"),
        )
        facts = gather_remediation_facts(
            _issues(vol, VolumeErrorKind.FSTAB_MOUNTPOINT_MISMATCH),
            _config(vol),
            {},
            run=run,
        )
        assert facts.cleartext_devices == {}

    @pytest.mark.parametrize(
        "error",
        [paramiko.SSHException("channel closed"), EOFError("connection closed")],
    )
    def test_survives_a_failed_connection(self, error: Exception) -> None:
        vol = _volume()
        run = FakeCommandRunner().on("lsblk", returns=error)
        facts = gather_remediation_facts(
            _issues(vol, VolumeErrorKind.FSTAB_MOUNTPOINT_MISMATCH),
            _config(vol),
            {},
            run=run,
        )
        assert facts.cleartext_devices == {}

    def test_survives_a_failed_lsblk(self) -> None:
        vol = _volume()
        run = FakeCommandRunner().on(
            "lsblk",
            returns=completed(1, stderr="permission denied"),
        )
        facts = gather_remediation_facts(
            _issues(vol, VolumeErrorKind.FSTAB_MOUNTPOINT_MISMATCH),
            _config(vol),
            {},
            run=run,
        )
        assert facts.cleartext_devices == {}
