"""Tests for the preflight checks of destinations with ZFS snapshots."""

import os
import subprocess
from pathlib import Path

import pytest

from nbkp.config import (
    InPlaceSnapshotsEndpoint,
    LocalVolume,
    SnapshotsConfig,
    SshEndpointSlug,
    SyncEndpoint,
)
from nbkp.fsprotocol import ZFS_PERMISSIONS_MISSING_SCRIPT
from nbkp.preflight import (
    DestinationEndpointDiagnostics,
    DestinationEndpointErrorKind,
    DestinationEndpointStatus,
    HostToolCapabilities,
    SshEndpointDiagnostics,
    SshEndpointStatus,
    VolumeCapabilities,
    VolumeDiagnostics,
    VolumeStatus,
)
from nbkp.preflight.endpoint_checks import observe_destination_endpoint
from tests.fakes import FakeCommandRunner, completed

_SNAPSHOTS_TARGET = "staging/.zfs/snapshot"
_VOLUME = LocalVolume(slug="tank", path="/tank")
_ENDPOINT = SyncEndpoint(
    slug="ep",
    volume="tank",
    snapshots=SnapshotsConfig(engine="zfs"),
)
_CAPABILITIES = VolumeCapabilities(
    sentinel_exists=True,
    is_btrfs_filesystem=False,
    hardlink_supported=True,
    reflink_supported=False,
    btrfs_user_subvol_rm=False,
)
_TOOLS = HostToolCapabilities(
    has_rsync=True,
    rsync_version_ok=True,
    has_btrfs=False,
    has_stat=True,
    has_findmnt=True,
    has_zfs=True,
)


def _errors(
    tmp_path: Path,
    *,
    listing: str | None = "tank/ep/staging\thidden\n",
    permissions_missing: bool = False,
    is_dataset_root: bool = True,
    link: str | None = _SNAPSHOTS_TARGET,
    endpoint: SyncEndpoint = _ENDPOINT,
) -> list[DestinationEndpointErrorKind]:
    """Return the errors of a destination in *tmp_path*, with these answers from zfs."""
    staging = tmp_path / "staging"
    staging.mkdir()
    (tmp_path / ".nbkp-dst").touch()
    (tmp_path / "latest").symlink_to("/dev/null")
    if is_dataset_root:
        (tmp_path / _SNAPSHOTS_TARGET).mkdir(parents=True)
    if link is None:
        (tmp_path / "snapshots").mkdir()
    else:
        (tmp_path / "snapshots").symlink_to(link)
    volume = LocalVolume(slug="tank", path=str(tmp_path))
    run = (
        FakeCommandRunner()
        .on(
            "zfs",
            "list",
            returns=completed(1) if listing is None else completed(stdout=listing),
        )
        .on("sh", returns=completed(0 if permissions_missing else 1))
    )
    return _status(
        observe_destination_endpoint(
            endpoint,
            volume,
            _CAPABILITIES,
            {},
            host_tools=_TOOLS,
            run=run,
        ),
        endpoint,
    ).errors


def _status(
    diagnostics: DestinationEndpointDiagnostics,
    endpoint: SyncEndpoint = _ENDPOINT,
) -> DestinationEndpointStatus:
    return DestinationEndpointStatus.from_diagnostics(
        endpoint,
        VolumeStatus(
            slug="tank",
            config=_VOLUME,
            ssh_endpoint_status=SshEndpointStatus.from_diagnostics(
                slug=SshEndpointSlug("localhost"),
                diagnostics=SshEndpointDiagnostics(host_tools=_TOOLS),
            ),
            diagnostics=VolumeDiagnostics(capabilities=_CAPABILITIES),
            errors=[],
        ),
        diagnostics,
    )


def test_a_dataset_set_up_as_documented_is_accepted(tmp_path: Path) -> None:
    assert _errors(tmp_path) == []


def test_staging_off_zfs_is_refused(tmp_path: Path) -> None:
    errors = _errors(tmp_path, listing=None, is_dataset_root=False)
    assert errors == [DestinationEndpointErrorKind.STAGING_NOT_ZFS_DATASET]


def test_a_directory_of_a_dataset_mounted_above_is_refused(tmp_path: Path) -> None:
    """Its snapshots would hold the whole dataset, and show up elsewhere."""
    errors = _errors(tmp_path, listing="tank\thidden\n", is_dataset_root=False)
    assert errors == [DestinationEndpointErrorKind.STAGING_NOT_ZFS_DATASET]


@pytest.mark.parametrize(
    ("snapdir", "is_dataset_root"),
    [("visible", True), ("disabled", False)],
)
def test_a_snapdir_that_is_not_hidden_is_refused(
    tmp_path: Path,
    snapdir: str,
    *,
    is_dataset_root: bool,
) -> None:
    errors = _errors(
        tmp_path,
        listing=f"tank/ep/staging\t{snapdir}\n",
        is_dataset_root=is_dataset_root,
    )
    assert errors == [DestinationEndpointErrorKind.ZFS_SNAPDIR_NOT_HIDDEN]


@pytest.mark.parametrize("written", [True, False])
def test_only_a_folder_that_a_sync_writes_has_to_hide_its_snapshots(
    tmp_path: Path,
    *,
    written: bool,
) -> None:
    """A mirror would try to delete the ``.zfs`` that the folder shows."""
    endpoint = InPlaceSnapshotsEndpoint(
        slug="ep",
        volume="tank",
        subdir=_ENDPOINT.subdir,
        snapshots=SnapshotsConfig(engine="zfs"),
        captures="staging",
        written=written,
    )
    errors = _errors(tmp_path, listing="tank/ep\tvisible\n", endpoint=endpoint)
    refused = DestinationEndpointErrorKind.ZFS_SNAPDIR_NOT_HIDDEN in errors
    assert refused is written


def test_missing_permissions_are_refused(tmp_path: Path) -> None:
    errors = _errors(tmp_path, permissions_missing=True)
    assert errors == [DestinationEndpointErrorKind.ZFS_PERMISSIONS_MISSING]


@pytest.mark.parametrize("link", [None, "staging"])
def test_snapshots_must_link_to_those_of_the_dataset(
    tmp_path: Path,
    link: str | None,
) -> None:
    errors = _errors(tmp_path, link=link)
    assert errors == [DestinationEndpointErrorKind.SNAPSHOTS_NOT_ZFS_LINK]


class TestPermissionsScript:
    """``ZFS_PERMISSIONS_MISSING_SCRIPT``, run by ``sh`` with a stand-in ``zfs``."""

    def _is_missing(self, tmp_path: Path, granted: str, *, uid: int = 1000) -> bool:
        for name, script in {
            "id": f"echo {uid}",
            "zfs": f"""\
case "$1" in
    list) echo tank/mount/staging ;;
    allow) cat <<'EOF'
---- Permissions on tank/mount/staging ------
{granted}
EOF
    ;;
esac""",
        }.items():
            tool = tmp_path / name
            tool.write_text(f"#!/bin/sh\n{script}\n")
            tool.chmod(0o755)
        result = subprocess.run(
            ["sh", "-c", ZFS_PERMISSIONS_MISSING_SCRIPT, "sh", "/tank/mount/staging"],
            check=False,
            env={"PATH": f"{tmp_path}:{os.environ['PATH']}"},
        )
        return result.returncode == 0

    @pytest.mark.parametrize(
        ("granted", "missing"),
        [
            ("", True),
            ("\tuser me destroy,snapshot", True),
            ("\tuser me destroy,mount,snapshot", False),
            ("\tuser me destroy,mount\n\tgroup users snapshot", False),
            ("\tuser me @backup", False),
        ],
    )
    def test_reports_only_what_nobody_was_granted(
        self,
        tmp_path: Path,
        granted: str,
        *,
        missing: bool,
    ) -> None:
        assert self._is_missing(tmp_path, granted) is missing

    def test_root_needs_none(self, tmp_path: Path) -> None:
        assert self._is_missing(tmp_path, "", uid=0) is False
