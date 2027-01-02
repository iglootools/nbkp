"""The commands that `preflight troubleshoot` starts with."""

from dataclasses import replace
from io import StringIO

import pytest
from rich.console import Console

from nbkp.cliwiring.invocation import Invocation
from nbkp.config import (
    CloudFolder,
    CommandSyncConfig,
    Config,
    LocalVolume,
    RcloneService,
    RcloneSyncConfig,
    RemoteVolume,
    ServiceSlug,
    SnapshotsConfig,
    SshEndpoint,
    SyncEndpoint,
    SyncSlug,
)
from nbkp.identity.cloud import FolderLook
from nbkp.identity.findings import IdentityFindings
from nbkp.identity.lock_update import LockUpdate
from nbkp.identity.places import FoundPlace, PlaceStatus
from nbkp.lockfile import Lock
from nbkp.policy import Severity
from nbkp.preflight import Layer, TroubleshootIssue
from nbkp.preflight.output import TroubleshootContext, format_human_troubleshoot
from nbkp.preflight.output.shortcuts import shortcuts_for
from nbkp.preflight.status.endpoint import DestinationEndpointErrorKind
from nbkp.preflight.status.ssh import (
    SshEndpointDiagnostics,
    SshEndpointErrorKind,
    SshEndpointStatus,
)
from nbkp.preflight.status.sync import SyncErrorKind
from nbkp.remote.resolution import resolve_all_endpoints

_SYNC = CommandSyncConfig(slug="dump", destination="to", command=["pg_dump"])
_CONFIG = Config(
    ssh_endpoints={"nas": SshEndpoint(slug="nas", host="nas.example.com")},
    volumes={
        "usb": LocalVolume(slug="usb", path="/mnt/usb"),
        "backups": RemoteVolume(slug="backups", ssh_endpoint="nas", path="/srv"),
    },
    sync_endpoints={
        "to": SyncEndpoint(
            slug="to",
            volume="backups",
            snapshots=SnapshotsConfig(engine="zfs"),
        ),
    },
    services={"cloud": RcloneService(slug="cloud", type="rclone", remote="cloud")},
    syncs={"dump": _SYNC},
)


def _context(*, local_is_linux: bool = True) -> TroubleshootContext:
    return TroubleshootContext(
        config=_CONFIG,
        invocation=Invocation(locations=("home",)),
        resolved_endpoints=resolve_all_endpoints(_CONFIG),
        local_is_linux=local_is_linux,
    )


def _of_host(slug: str, error: SshEndpointErrorKind) -> TroubleshootIssue:
    status = SshEndpointStatus(
        slug=slug,
        diagnostics=SshEndpointDiagnostics(),
        errors=[error],
    )
    layer = Layer.SSH_ENDPOINT
    return TroubleshootIssue(layer, slug, error, Severity.ERROR, ssh_status=status)


def _of_destination(error: DestinationEndpointErrorKind) -> TroubleshootIssue:
    layer = Layer.DESTINATION_ENDPOINT
    return TroubleshootIssue(layer, "to", error, Severity.ERROR, sync=_SYNC)


def _missing(program: str) -> TroubleshootIssue:
    return TroubleshootIssue(
        Layer.SYNC,
        "dump",
        SyncErrorKind.ENGINE_TOOL_UNAVAILABLE,
        Severity.ERROR,
        sync=_SYNC,
        missing_programs=(program,),
    )


_SET_UP_NAS = "nbkp hosts setup-script --host nas --copy"


def test_each_command_is_there_once_and_the_host_comes_first() -> None:
    issues = [
        _of_destination(DestinationEndpointErrorKind.SENTINEL_NOT_FOUND),
        _of_destination(DestinationEndpointErrorKind.SNAPSHOTS_DIR_NOT_FOUND),
        _of_host("nas", SshEndpointErrorKind.RSYNC_NOT_FOUND),
        _missing("pg_dump"),
    ]

    commands = [shortcut.command for shortcut in shortcuts_for(issues, _context())]

    assert commands == [_SET_UP_NAS, "nbkp init --volume backups -l home"]


@pytest.mark.parametrize(
    "issue",
    [
        # Neither is anything that the script installs.
        _of_host("nas", SshEndpointErrorKind.ZFS_NOT_FOUND),
        _missing("my-own-tool"),
        # It takes root, which nbkp has not.
        _of_destination(DestinationEndpointErrorKind.STAGING_NOT_FOUND),
        # Which snapshot it is to name depends on those that are there.
        _of_destination(DestinationEndpointErrorKind.LATEST_SYMLINK_NOT_FOUND),
    ],
)
def test_what_a_command_does_not_fix_has_none(issue: TroubleshootIssue) -> None:
    assert shortcuts_for([issue], _context()) == []


_UPLOAD = RcloneSyncConfig(slug="upload", destination="cloud", source="to", path="")


@pytest.mark.parametrize(
    ("status", "commands"),
    [
        (PlaceStatus.WITHOUT_ID, ["nbkp init --sync upload --dry-run -l home"]),
        (PlaceStatus.LOST_ID, []),
        (PlaceStatus.ANOTHER, []),
        (PlaceStatus.NOT_UNDERSTOOD, []),
    ],
)
def test_only_a_cloud_folder_that_never_had_an_id_has_a_command(
    status: PlaceStatus,
    commands: list[str],
) -> None:
    issue = TroubleshootIssue(
        Layer.SYNC,
        "upload",
        SyncErrorKind.SERVICE_ID_CONFLICT,
        Severity.ERROR,
        sync=_UPLOAD,
    )
    look = FolderLook(
        SyncSlug("upload"),
        CloudFolder(ServiceSlug("cloud"), ""),
        "cloud:",
        ".nbkp-dst",
        FoundPlace(status),
    )
    context = replace(
        _context(),
        identity=IdentityFindings((), LockUpdate(Lock(), services=(look,))),
    )
    assert [s.command for s in shortcuts_for([issue], context)] == commands


def test_a_mac_has_no_setup_script() -> None:
    issues = [_of_host("localhost", SshEndpointErrorKind.RSYNC_NOT_FOUND)]

    assert shortcuts_for(issues, _context(local_is_linux=False)) == []
    assert len(shortcuts_for(issues, _context())) == 1


def test_they_come_before_the_fix_of_each_issue() -> None:
    issues = [_of_host("nas", SshEndpointErrorKind.RSYNC_NOT_FOUND)]
    text = StringIO()

    Console(file=text, width=100).print(format_human_troubleshoot(issues, _context()))

    shown = text.getvalue()
    assert shown.index(_SET_UP_NAS) < shown.index("sudo apt install rsync")
