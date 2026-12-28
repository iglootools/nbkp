"""Tests for what preflight says about the in-place snapshots, and suggests."""

import subprocess
from io import StringIO
from pathlib import Path

import pytest
from rich.console import Console, Group

from nbkp.cliwiring.invocation import Invocation
from nbkp.config import (
    Config,
    GithubSyncConfig,
    InPlaceSnapshotEngine,
    InPlaceSnapshotsConfig,
    LocalVolume,
    RsyncSyncConfig,
    SyncConfig,
    SyncEndpoint,
    SyncEndpointSlug,
    SyncSlug,
    VolumeInPlaceSnapshotsConfig,
    VolumeSlug,
)
from nbkp.fsprotocol import OTHER_FILESYSTEMS_SCRIPT
from nbkp.preflight import (
    DestinationEndpointErrorKind,
    InPlaceSnapshotsSuggestion,
    SourceEndpointErrorKind,
    SyncStatus,
    VolumeCapabilities,
    VolumeStatus,
    check_all_syncs,
    has_fatal_errors,
    suggest_in_place_snapshots,
)
from nbkp.preflight.cli.check_cmd import check_json
from nbkp.preflight.output.suggestions import format_suggestions
from nbkp.preflight.status.result import PreflightResult
from tests.fakes import FakeCommandRunner, completed
from tests.fixtures.preflight import (
    destination_status,
    localhost_ssh_status,
    preflight,
    source_status,
    vol_status,
)
from tests.preflight.fake_hosts import healthy_host, local_tools

_TAKING, _READING = SyncSlug("snapshot-photos"), SyncSlug("photos")


def _config(
    tmp_path: Path,
    engine: InPlaceSnapshotEngine | None,
    *,
    opt_out: bool = False,
) -> Config:
    return Config(
        volumes={
            "drive": LocalVolume(
                slug="drive",
                path=str(tmp_path / "drive"),
                in_place_snapshots=(
                    VolumeInPlaceSnapshotsConfig(engine=engine)
                    if engine is not None
                    else None
                ),
            ),
            "backup": LocalVolume(slug="backup", path=str(tmp_path / "backup")),
        },
        sync_endpoints={
            "photos": SyncEndpoint(
                slug="photos",
                volume="drive",
                subdir="photos",
                in_place_snapshots=False if opt_out else None,
            ),
            "copy": SyncEndpoint(slug="copy", volume="backup"),
        },
        syncs={
            "photos": RsyncSyncConfig(
                slug="photos",
                source="photos",
                destination="copy",
            ),
        },
    ).with_in_place_snapshots()


def _set_up(tmp_path: Path, *, snapshots: bool = True) -> None:
    drive, backup = tmp_path / "drive", tmp_path / "backup"
    (drive / "photos").mkdir(parents=True)
    backup.mkdir()
    for marker in (
        drive / ".nbkp-vol",
        drive / "photos" / ".nbkp-src",
        backup / ".nbkp-vol",
        backup / ".nbkp-dst",
    ):
        marker.touch()
    if snapshots:
        place = drive / ".nbkp-snapshots" / "photos"
        (place / "snapshots").mkdir(parents=True)
        (place / "latest").symlink_to("/dev/null")
        (place / ".nbkp-src").touch()
        (place / ".nbkp-dst").touch()


def _check(
    config: Config,
    run: FakeCommandRunner | None = None,
    *,
    fs_type: str = "btrfs",
) -> PreflightResult:
    return check_all_syncs(
        config,
        resolved_endpoints={},
        run=healthy_host(run, fs_type=fs_type),
        which=local_tools(),
        platform="linux",
    )


def _errors(statuses: dict[SyncSlug, SyncStatus]) -> list[DestinationEndpointErrorKind]:
    return destination_status(statuses[_TAKING]).errors


@pytest.mark.parametrize("engine", ["reflink", "btrfs"])
def test_a_source_that_is_set_up_has_no_error(
    tmp_path: Path,
    engine: InPlaceSnapshotEngine,
) -> None:
    _set_up(tmp_path)
    result = _check(_config(tmp_path, engine))
    assert not has_fatal_errors(result.sync_statuses)
    assert all(status.active for status in result.sync_statuses.values())


def test_a_place_that_is_not_set_up_fails_the_syncs_that_read_it(
    tmp_path: Path,
) -> None:
    """The drive is there, so passing over its syncs would lose backups in silence."""
    _set_up(tmp_path, snapshots=False)
    statuses = _check(_config(tmp_path, "reflink")).sync_statuses
    assert _errors(statuses) == [
        DestinationEndpointErrorKind.IN_PLACE_SNAPSHOTS_NOT_SET_UP,
    ]
    assert source_status(statuses[_READING]).errors == [
        SourceEndpointErrorKind.IN_PLACE_SNAPSHOTS_NOT_SET_UP,
    ]
    assert has_fatal_errors(statuses)


def test_a_plain_folder_is_told_before_anything_is_set_up(tmp_path: Path) -> None:
    """The user may then choose another engine first."""
    _set_up(tmp_path, snapshots=False)
    run = FakeCommandRunner().on("stat", "-c", "%i", returns=completed(stdout="5\n"))
    assert _errors(_check(_config(tmp_path, "btrfs"), run).sync_statuses) == [
        DestinationEndpointErrorKind.IN_PLACE_SNAPSHOTS_NOT_SET_UP,
        DestinationEndpointErrorKind.FOLDER_NOT_BTRFS_SUBVOLUME,
    ]


def test_a_source_that_holds_another_filesystem_is_refused(tmp_path: Path) -> None:
    _set_up(tmp_path)
    inside = f"{tmp_path}/drive/photos/phone"
    run = FakeCommandRunner().on(
        "sh",
        "-c",
        OTHER_FILESYSTEMS_SCRIPT,
        returns=completed(stdout=f"{inside}\n"),
    )
    statuses = _check(_config(tmp_path, "reflink"), run).sync_statuses
    diagnostics = destination_status(statuses[_TAKING]).diagnostics
    assert _errors(statuses) == [DestinationEndpointErrorKind.FOLDER_HOLDS_FILESYSTEMS]
    assert diagnostics is not None
    assert diagnostics.capture is not None
    assert diagnostics.capture.other_filesystems == (inside,)


@pytest.mark.parametrize(
    ("engine", "fs_type", "expected"),
    [
        ("btrfs", "xfs", DestinationEndpointErrorKind.VOL_NOT_BTRFS),
        ("reflink", "ext2/ext3", DestinationEndpointErrorKind.VOL_NO_REFLINK_SUPPORT),
    ],
)
def test_a_filesystem_without_the_engine_is_refused(
    tmp_path: Path,
    engine: InPlaceSnapshotEngine,
    fs_type: str,
    expected: DestinationEndpointErrorKind,
) -> None:
    _set_up(tmp_path)
    result = _check(_config(tmp_path, engine), fs_type=fs_type)
    assert _errors(result.sync_statuses) == [expected]


def _volume(config: Config, **capabilities: object) -> dict[VolumeSlug, VolumeStatus]:
    slug = VolumeSlug("drive")
    probed = VolumeCapabilities.model_validate(
        {
            "sentinel_exists": True,
            "is_btrfs_filesystem": False,
            "hardlink_supported": True,
            "reflink_supported": False,
            "btrfs_user_subvol_rm": False,
            **capabilities,
        },
    )
    status = vol_status(slug, config, localhost_ssh_status())
    assert status.diagnostics is not None
    diagnostics = status.diagnostics.model_copy(update={"capabilities": probed})
    return {slug: status.model_copy(update={"diagnostics": diagnostics})}


@pytest.mark.parametrize(
    ("capabilities", "engines"),
    [
        (
            {"is_btrfs_filesystem": True, "reflink_supported": True},
            ("btrfs", "reflink"),
        ),
        ({"reflink_supported": True}, ("reflink",)),
        ({"filesystem_type": "zfs"}, ("zfs",)),
        ({"filesystem_type": "ext2/ext3"}, ()),
    ],
)
def test_suggests_the_engines_that_the_filesystem_has(
    tmp_path: Path,
    capabilities: dict[str, object],
    engines: tuple[str, ...],
) -> None:
    config = _config(tmp_path, None)
    suggestions = suggest_in_place_snapshots(config, _volume(config, **capabilities))
    assert [s.engines for s in suggestions] == [engines] * bool(engines)


@pytest.mark.parametrize(
    ("engine", "opt_out"),
    [("reflink", False), (None, True)],
    ids=["has some", "opted out"],
)
def test_suggests_nothing_to_who_already_decided(
    tmp_path: Path,
    engine: InPlaceSnapshotEngine | None,
    *,
    opt_out: bool,
) -> None:
    config = _config(tmp_path, engine, opt_out=opt_out)
    assert (
        suggest_in_place_snapshots(config, _volume(config, reflink_supported=True))
        == []
    )


def _suggested(tmp_path: Path, sync: SyncConfig) -> list[SyncEndpointSlug]:
    """Return what is suggested when only *sync* uses ``photos``."""
    config = _config(tmp_path, None).model_copy(update={"syncs": {sync.slug: sync}})
    volumes = _volume(config, reflink_supported=True)
    return [
        slug
        for suggestion in suggest_in_place_snapshots(config, volumes)
        for slug in suggestion.endpoints
    ]


def test_suggests_them_for_what_a_service_fills(tmp_path: Path) -> None:
    """It may be the only copy there is."""
    sync = GithubSyncConfig(slug="github", service="github", destination="photos")
    assert _suggested(tmp_path, sync) == ["photos"]


def test_suggests_none_for_a_mirror_that_nothing_reads(tmp_path: Path) -> None:
    sync = RsyncSyncConfig(slug="mirror", source="copy", destination="photos")
    assert "photos" not in _suggested(tmp_path, sync)


_SUGGESTION = InPlaceSnapshotsSuggestion(
    volume=VolumeSlug("drive"),
    filesystem="btrfs",
    engines=("btrfs", "reflink"),
    endpoints=(SyncEndpoint(slug="photos", volume="drive").slug,),
)


def test_a_suggestion_says_what_to_add_and_run() -> None:
    buffer = StringIO()
    lines = format_suggestions([_SUGGESTION], Invocation())
    Console(file=buffer, width=200).print(Group(*lines))
    text = buffer.getvalue()
    assert "in-place-snapshots: {engine: btrfs, max-snapshots: 10}" in text
    assert "nbkp syncs init -v drive --apply" in text
    assert "do not replace a backup" in text


def test_the_settings_of_a_suggestion_are_accepted() -> None:
    settings = {"engine": "btrfs", "max-snapshots": 10}
    assert InPlaceSnapshotsConfig.model_validate(settings).engine == "btrfs"


def test_json_lists_suggestions() -> None:
    assert check_json(preflight({}, {}), [_SUGGESTION])["suggestions"] == [
        {
            "kind": "in-place-snapshots",
            "volume": "drive",
            "filesystem": "btrfs",
            "engines": ["btrfs", "reflink"],
            "endpoints": ["photos"],
        },
    ]


class TestOtherFilesystemsScript:
    """``OTHER_FILESYSTEMS_SCRIPT``, run by ``sh`` with a stand-in ``mount``."""

    def _found(self, tmp_path: Path, line: str, *, itself: str = "no") -> list[str]:
        source = (tmp_path / "my photos").resolve()
        source.mkdir(exist_ok=True)
        tools = tmp_path / "bin"
        tools.mkdir()
        mount = tools / "mount"
        mount.write_text(
            f"#!/bin/sh\ncat <<'EOF'\n{line.format(source=source)}\nEOF\n",
        )
        mount.chmod(0o755)
        result = subprocess.run(
            ["sh", "-c", OTHER_FILESYSTEMS_SCRIPT, "sh", str(source), itself, "no"],
            check=True,
            capture_output=True,
            text=True,
            env={"PATH": f"{tools}:/usr/bin:/bin"},
        )
        return [
            found.removeprefix(str(source)) or "."
            for found in result.stdout.split("\n")
        ][:-1]

    @pytest.mark.parametrize(
        "line",
        [
            "/dev/sdb1 on {source}/a phone type ext4 (rw,relatime)",
            "/dev/disk4s1 on {source}/a phone (apfs, local, journaled)",
        ],
        ids=["linux", "macos"],
    )
    def test_finds_what_is_mounted_below(self, tmp_path: Path, line: str) -> None:
        assert self._found(tmp_path, line) == ["/a phone"]

    @pytest.mark.parametrize(
        "line",
        [
            "/dev/sdb1 on {source}-old/phone type ext4 (rw)",
            "tank@a on {source}/.zfs/snapshot/a type zfs (ro)",
        ],
        ids=["a folder named alike", "a snapshot of ZFS"],
    )
    def test_passes_over_what_is_not_in_it(self, tmp_path: Path, line: str) -> None:
        assert self._found(tmp_path, line) == []

    @pytest.mark.parametrize(("itself", "found"), [("yes", ["."]), ("no", [])])
    def test_the_source_itself_counts_when_asked(
        self,
        tmp_path: Path,
        itself: str,
        found: list[str],
    ) -> None:
        line = "/dev/sdb1 on {source} type ext4 (rw)"
        assert self._found(tmp_path, line, itself=itself) == found
