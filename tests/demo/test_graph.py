"""Tests for the config of the demo's graph."""

from itertools import combinations
from pathlib import Path

import pytest

from nbkp.config import (
    Config,
    InPlaceSnapshotsEndpoint,
    SshEndpoint,
    SyncSlug,
    load_config,
)
from nbkp.config.testkit import write_config
from nbkp.demo.graph import (
    DRIVE_WRONG,
    DriveUuids,
    GraphPart,
    extend_chain_config,
    without_btrfs,
    without_wrong_drive,
)
from nbkp.sync.testkit.seed import build_chain_config

_DRIVES = DriveUuids(
    plugged_in="11111111-1111-1111-1111-111111111111",
    missing="22222222-2222-2222-2222-222222222222",
)

_FORGE = "http://127.0.0.1:3000"
_REPOSITORY_ID = "90af9a3fe7"


@pytest.fixture
def rsync_chain(tmp_path: Path) -> Config:
    return build_chain_config(
        tmp_path,
        SshEndpoint(slug="bastion", host="127.0.0.1"),
        SshEndpoint(slug="via-bastion", host="backup-server", proxy_jump="bastion"),
    )


class TestExtendChainConfig:
    @pytest.mark.parametrize(
        "parts",
        [
            parts
            for n in range(len(GraphPart) + 1)
            for parts in combinations(GraphPart, n)
        ],
        ids="+".join,
    )
    def test_any_parts_make_a_config_that_loads(
        self,
        parts: tuple[GraphPart, ...],
        tmp_path: Path,
        rsync_chain: Config,
    ) -> None:
        config = extend_chain_config(
            rsync_chain,
            parts,
            drives=_DRIVES,
            forge_url=_FORGE,
            repository_id=_REPOSITORY_ID,
        )

        assert config.syncs.items() >= rsync_chain.syncs.items()
        directory = write_config(tmp_path / "config", config)
        assert load_config(str(directory)) == config.with_in_place_snapshots()

    def test_without_parts_it_is_the_chain(self, rsync_chain: Config) -> None:
        assert extend_chain_config(rsync_chain, ()) == rsync_chain

    @pytest.mark.parametrize(
        ("parts", "sync"),
        [
            ({GraphPart.GIT, GraphPart.DRIVES}, "copy-repositories-to-drive"),
            ({GraphPart.FORGE, GraphPart.DRIVES}, "copy-forge-to-drive"),
            ({GraphPart.DATABASE, GraphPart.S3}, "upload-databases-to-s3"),
            ({GraphPart.DATABASE, GraphPart.RESTIC}, "back-up-databases-to-restic"),
            ({GraphPart.COMMAND, GraphPart.DRIVES}, "copy-packages-to-drive"),
        ],
    )
    def test_two_parts_meet_in_a_sync_that_neither_has_alone(
        self,
        parts: set[GraphPart],
        sync: str,
        rsync_chain: Config,
    ) -> None:
        def syncs(*only: GraphPart) -> set[str]:
            return {
                *extend_chain_config(
                    rsync_chain,
                    only,
                    drives=_DRIVES,
                    forge_url=_FORGE,
                    repository_id=_REPOSITORY_ID,
                ).syncs,
            }

        assert sync in syncs(*parts)
        assert not any(sync in syncs(part) for part in parts)


def test_what_comes_from_a_server_is_copied_further_from_its_snapshots(
    rsync_chain: Config,
) -> None:
    config = extend_chain_config(
        rsync_chain,
        [*GraphPart],
        drives=_DRIVES,
        forge_url=_FORGE,
        repository_id=_REPOSITORY_ID,
    ).with_in_place_snapshots()

    def engine_read_by(sync: str) -> str | None:
        source = config.syncs[SyncSlug(sync)].source
        assert source is not None
        endpoint = config.sync_endpoints[source]
        assert isinstance(endpoint, InPlaceSnapshotsEndpoint)
        return endpoint.snapshot_mode

    assert engine_read_by("copy-repositories-to-drive") == "btrfs"
    assert engine_read_by("copy-forge-to-drive") == "btrfs"
    assert engine_read_by("copy-packages-to-drive") == "btrfs"
    assert engine_read_by("upload-databases-to-s3") == "reflink"
    assert engine_read_by("back-up-databases-to-restic") == "reflink"


class TestWithoutSpecialRights:
    @pytest.fixture
    def config(self, rsync_chain: Config) -> Config:
        return extend_chain_config(
            without_btrfs(rsync_chain),
            [*GraphPart],
            forge_url=_FORGE,
            repository_id=_REPOSITORY_ID,
            privileged=False,
        )

    def test_nothing_has_to_be_mounted(self, config: Config) -> None:
        assert all(volume.mount is None for volume in config.volumes.values())
        assert all(v.in_place_snapshots is None for v in config.volumes.values())
        engines = {e.snapshot_mode for e in config.sync_endpoints.values()}
        assert engines == {"none", "hard-link"}

    def test_it_keeps_every_sync_but_those_through_btrfs(
        self,
        config: Config,
        rsync_chain: Config,
    ) -> None:
        full = extend_chain_config(
            rsync_chain,
            [*GraphPart],
            drives=_DRIVES,
            forge_url=_FORGE,
            repository_id=_REPOSITORY_ID,
        )
        assert {*full.syncs} - {*config.syncs} == {"step-5", "step-6"}

    def test_each_step_starts_where_the_one_before_ends(self, config: Config) -> None:
        steps = [config.syncs[SyncSlug(f"step-{n}")] for n in range(1, 5)]
        assert [s.destination for s in steps[:-1]] == [s.source for s in steps[1:]]

    def test_it_loads(self, config: Config, tmp_path: Path) -> None:
        directory = write_config(tmp_path / "config", config)
        assert load_config(str(directory)) == config


def test_the_wrong_drive_is_left_out_with_what_goes_there(rsync_chain: Config) -> None:
    config = extend_chain_config(rsync_chain, [*GraphPart], drives=_DRIVES)

    seedable = without_wrong_drive(config)

    assert {*config.volumes} - {*seedable.volumes} == {DRIVE_WRONG}
    assert {*config.syncs} - {*seedable.syncs} == {f"copy-to-{DRIVE_WRONG}"}
