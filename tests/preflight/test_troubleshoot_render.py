"""
Rendering details of `preflight troubleshoot`.

Markup safety, suggested commands, warnings, and the JSON form.
"""

from io import StringIO
from pathlib import Path
from typing import Any, cast

import pytest
from rich.console import Console

from nbkp.cliwiring.invocation import Invocation
from nbkp.config import (
    LOCAL_HOST_SLUG,
    Config,
    LocalVolume,
    LuksEncryptionConfig,
    RemoteVolume,
    SshConnectionOptions,
    SshEndpoint,
    SshEndpointSlug,
    SyncSlug,
    UdisksMountConfig,
    VolumeSlug,
)
from nbkp.disks import MountToolCapabilities
from nbkp.preflight import (
    RemediationFacts,
    TroubleshootIssue,
    collect_issues,
)
from nbkp.preflight.output import (
    TroubleshootContext,
    format_human_troubleshoot,
    troubleshoot_json,
)
from nbkp.preflight.output.remediation.common import format_command
from nbkp.preflight.status.ssh import (
    HostToolCapabilities,
    SshEndpointDiagnostics,
    SshEndpointStatus,
    SshEndpointToolNeeds,
)
from nbkp.preflight.status.volume import (
    VolumeDiagnostics,
    VolumeErrorKind,
    VolumeStatus,
)
from nbkp.preflight.testkit import troubleshoot_config, troubleshoot_data
from nbkp.remote.endpoints import ResolvedEndpoint


def _render(
    vol_statuses: dict[VolumeSlug, VolumeStatus],
    config: Config,
    ctx: TroubleshootContext | None = None,
    ssh: dict[SshEndpointSlug, SshEndpointStatus] | None = None,
) -> str:
    buf = StringIO()
    Console(file=buf, width=200, color_system=None).print(
        format_human_troubleshoot(
            collect_issues(ssh or {}, vol_statuses, {}),
            ctx or TroubleshootContext(config=config, invocation=Invocation()),
        ),
    )
    return buf.getvalue()


def _volume_status(
    vol: LocalVolume | RemoteVolume,
    error: VolumeErrorKind,
) -> VolumeStatus:
    return VolumeStatus(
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


class TestMarkupSafety:
    def test_bracketed_path_is_printed_verbatim(self) -> None:
        """Regression: config paths were interpolated into markup strings."""
        vol = LocalVolume(slug="v", path="/mnt/[bold]disk")
        config = Config(volumes={"v": vol})
        out = _render(
            {VolumeSlug("v"): _volume_status(vol, VolumeErrorKind.SENTINEL_NOT_FOUND)},
            config,
        )
        assert "/mnt/[bold]disk" in out

    def test_bracketed_passphrase_id_is_printed_verbatim(self) -> None:
        vol = LocalVolume(
            slug="v",
            path="/mnt/v",
            mount=UdisksMountConfig(
                device_uuid="5941f273-f73c-44c5-a3ef-fae7248db1b6",
                encryption=LuksEncryptionConfig(passphrase_id="id[red]x"),
            ),
        )
        config = Config(volumes={"v": vol})
        out = _render(
            {
                VolumeSlug("v"): _volume_status(
                    vol,
                    VolumeErrorKind.PASSPHRASE_NOT_AVAILABLE,
                ),
            },
            config,
        )
        assert "keyring set nbkp 'id[red]x'" in out


class TestSuggestedCommands:
    def test_a_command_wider_than_the_terminal_is_whole(self) -> None:
        words = [f"--option-{number}" for number in range(20)]
        buf = StringIO()
        Console(file=buf, width=40, color_system=None).print(
            format_command(" ".join(words)),
        )
        assert buf.getvalue().split() == words

    def test_mount_suggestion_carries_invocation_flags(self) -> None:
        vol = LocalVolume(
            slug="usb",
            path="/mnt/usb",
            mount=UdisksMountConfig(device_uuid="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"),
        )
        config = Config(volumes={"usb": vol})
        ctx = TroubleshootContext(
            config=config,
            invocation=Invocation(
                config_path=Path("/home/me/nbkp"),
                locations=("home",),
                cwd=Path("/home/me"),
            ),
        )
        out = _render(
            {
                VolumeSlug("usb"): _volume_status(
                    vol,
                    VolumeErrorKind.VOLUME_NOT_MOUNTED,
                ),
            },
            config,
            ctx,
        )
        assert "nbkp disks mount -v usb -c nbkp -l home" in out

    @pytest.mark.parametrize("host", ["localhost", "nas"])
    def test_polkit_fix_generates_the_rule_of_the_host(self, host: str) -> None:
        mount = UdisksMountConfig(device_uuid="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
        vol: LocalVolume | RemoteVolume = (
            LocalVolume(slug="usb", mount=mount)
            if host == "localhost"
            else RemoteVolume(slug="usb", ssh_endpoint=host, mount=mount)
        )
        config = Config(
            ssh_endpoints={"nas": SshEndpoint(slug="nas", host="nas.lan")},
            volumes={"usb": vol},
        )
        statuses = {
            VolumeSlug("usb"): _volume_status(
                vol,
                VolumeErrorKind.POLKIT_RULES_MISSING,
            ),
        }
        ctx = TroubleshootContext(
            invocation=Invocation(),
            config=config,
            resolved_endpoints={
                VolumeSlug("usb"): ResolvedEndpoint(
                    server=config.ssh_endpoints[SshEndpointSlug("nas")],
                ),
            },
        )
        out = _render(statuses, config, ctx)
        assert f"nbkp hosts setup --host {host}" in out
        assert "/etc/polkit-1/rules.d/50-nbkp.rules" in out


def _warning_ssh_status() -> SshEndpointStatus:
    return SshEndpointStatus.from_diagnostics(
        slug=SshEndpointSlug("localhost"),
        diagnostics=SshEndpointDiagnostics(
            host_tools=HostToolCapabilities(
                has_rsync=True,
                rsync_version_ok=True,
                has_btrfs=True,
                has_stat=True,
                has_findmnt=True,
            ),
            mount_tools=MountToolCapabilities(
                has_udisksctl=True,
                udisksd_running=True,
                has_btrfs_module=False,
                has_findmnt=True,
                has_lsblk=True,
            ),
        ),
        needs=SshEndpointToolNeeds(
            mount_engines=frozenset({"udisks"}),
            has_btrfs_mount=True,
        ),
    )


class TestWarnings:
    def test_warning_rendered_with_advice(self) -> None:
        out = _render({}, Config(), ssh={LOCAL_HOST_SLUG: _warning_ssh_status()})
        assert "warning: udisks2 btrfs module not installed" in out
        assert "udisks2-btrfs" in out
        assert "No issues found" not in out

    def test_json_marks_warning_kind(self) -> None:
        issues = collect_issues({LOCAL_HOST_SLUG: _warning_ssh_status()}, {}, {})
        data = troubleshoot_json(
            issues,
            TroubleshootContext(invocation=Invocation(), config=Config()),
            has_fatal_errors=False,
        )
        [issue] = _json_issues(data)
        assert issue["kind"] == "warning"
        assert issue["code"] == "UDISKS_BTRFS_MODULE_MISSING"
        assert "udisks2-btrfs" in issue["remediation"]


def _json_issues(data: dict[str, object]) -> list[dict[str, Any]]:
    issues = data["issues"]
    assert isinstance(issues, list)
    return cast("list[dict[str, Any]]", issues)


class TestLatestSnapshotWritable:
    def _issues_and_ctx(self) -> tuple[list[TroubleshootIssue], TroubleshootContext]:
        config = troubleshoot_config()
        sync = troubleshoot_data(config).sync_statuses[
            SyncSlug("latest-snapshot-writable")
        ]
        return (
            collect_issues({}, {}, {sync.slug: sync}),
            TroubleshootContext(
                invocation=Invocation(),
                config=config,
                facts=RemediationFacts(),
            ),
        )

    def test_fix_makes_the_snapshot_read_only_again(self) -> None:
        issues, ctx = self._issues_and_ctx()
        data = troubleshoot_json(issues, ctx, has_fatal_errors=False)
        [issue] = _json_issues(data)
        assert (issue["kind"], issue["code"], issue["severity"]) == (
            "warning",
            "LATEST_SNAPSHOT_WRITABLE",
            "warning",
        )
        assert (
            "btrfs property set /mnt/usb-16/snapshots/2024-01-01T00:00:00.000Z ro true"
            in issue["remediation"]
        )


class TestAuthFailedFix:
    def _render_auth_failed(self, endpoint: SshEndpoint) -> str:
        config = Config(ssh_endpoints={endpoint.slug: endpoint})
        status = SshEndpointStatus.from_diagnostics(
            slug=endpoint.slug,
            diagnostics=SshEndpointDiagnostics(
                ssh_reachable=False,
                ssh_auth_failed=True,
                ssh_error="host key for nas.lan not found in known_hosts",
            ),
        )
        return _render({}, config, ssh={endpoint.slug: status})

    def test_suggests_accepting_an_unknown_host_key(self) -> None:
        out = self._render_auth_failed(
            SshEndpoint(slug="nas", host="nas.lan", port=2222, user="bk"),
        )
        assert "If the host key is not known yet" in out
        assert "ssh -p 2222 bk@nas.lan true" in out
        assert "ssh-keygen -R '[nas.lan]:2222'" in out

    def test_targets_the_configured_known_hosts_file(self) -> None:
        out = self._render_auth_failed(
            SshEndpoint(
                slug="nas",
                host="nas.lan",
                connection_options=SshConnectionOptions(
                    known_hosts_file="/etc/nbkp/known_hosts",
                ),
            ),
        )
        assert "ssh -o UserKnownHostsFile=/etc/nbkp/known_hosts nas.lan true" in out
        assert "ssh-keygen -f /etc/nbkp/known_hosts -R nas.lan" in out
