import subprocess
from pathlib import Path

import pytest

from nbkp.config import (
    Config,
    LocalVolume,
    RemoteVolume,
    RsyncSyncConfig,
    SnapshotsConfig,
    SshEndpoint,
    SyncEndpoint,
    VolumeInPlaceSnapshotsConfig,
)
from nbkp.fsprotocol import DESTINATION_SENTINEL, LATEST_LINK, VOLUME_SENTINEL
from nbkp.sync.testkit.seed import create_seed_sentinels, seed_volume


def _config(local: Path, remote: Path) -> Config:
    return Config(
        ssh_endpoints={"host": SshEndpoint(slug="host", host="host")},
        volumes={
            "src": LocalVolume(slug="src", path=str(local)),
            "dst": RemoteVolume(slug="dst", ssh_endpoint="host", path=str(remote)),
        },
        sync_endpoints={
            "ep-src": SyncEndpoint(slug="ep-src", volume="src"),
            "ep-dst": SyncEndpoint(
                slug="ep-dst",
                volume="dst",
                subdir="sub dir",
                snapshots=SnapshotsConfig(engine="hard-link"),
            ),
        },
        syncs={"s": RsyncSyncConfig(slug="s", source="ep-src", destination="ep-dst")},
    )


def _run_here(_vol: object, command: list[str]) -> None:
    subprocess.run(command, check=True)


class TestRemoteSeeding:
    """
    The "remote" commands run locally, each path kept as one argument.

    Even a path with spaces and shell metacharacters.
    """

    def test_remote_sentinels_land_at_paths_with_shell_metacharacters(
        self,
        tmp_path: Path,
    ) -> None:
        remote = tmp_path / "my backups; touch pwned $(id)"
        create_seed_sentinels(_config(tmp_path / "src", remote), remote_exec=_run_here)

        assert (remote / VOLUME_SENTINEL).is_file()
        assert (remote / "sub dir" / DESTINATION_SENTINEL).is_file()
        assert (remote / "sub dir" / LATEST_LINK).is_symlink()
        assert sorted(p.name for p in tmp_path.iterdir()) == [remote.name, "src"]

    def test_remote_latest_link_is_kept_when_it_exists(self, tmp_path: Path) -> None:
        remote = tmp_path / "dst"
        latest = remote / "sub dir" / LATEST_LINK
        (latest.parent / "snapshots" / "1").mkdir(parents=True)
        latest.symlink_to("snapshots/1")

        create_seed_sentinels(_config(tmp_path / "src", remote), remote_exec=_run_here)

        assert latest.readlink() == Path("snapshots/1")

    @pytest.mark.parametrize("subdir", [None, "photos"])
    def test_what_btrfs_captures_is_made_a_subvolume_before_anything_else(
        self,
        subdir: str | None,
    ) -> None:
        config = Config(
            ssh_endpoints={"host": SshEndpoint(slug="host", host="host")},
            volumes={
                "hub": RemoteVolume(
                    slug="hub",
                    ssh_endpoint="host",
                    path="/srv/hub",
                    in_place_snapshots=VolumeInPlaceSnapshotsConfig(engine="btrfs"),
                ),
            },
            sync_endpoints={
                "folder": SyncEndpoint(slug="folder", volume="hub", subdir=subdir),
            },
        ).with_in_place_snapshots()
        commands: list[list[str]] = []

        create_seed_sentinels(
            config,
            remote_exec=lambda _vol, command: commands.append(command),
        )

        folder = "/srv/hub" if subdir is None else f"/srv/hub/{subdir}"
        assert commands[0] == ["mkdir", "-p", str(Path(folder).parent)]
        assert commands[1][-4:] == ["btrfs", "subvolume", "create", folder]

    def test_remote_sample_files_keep_their_content(self, tmp_path: Path) -> None:
        remote = tmp_path / "a b"
        volume = RemoteVolume(slug="dst", ssh_endpoint="host", path=str(remote))

        seed_volume(
            volume,
            big_file_size_bytes=3,
            remote_exec=lambda command: _run_here(None, command),
        )

        assert (remote / "sample.txt").read_text() == "Sample data for backup testing\n"
        assert (remote / "excluded" / "debug.log").is_file()
        assert (remote / "large-file.bin").stat().st_size == 3
