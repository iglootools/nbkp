"""
Tests for the in-place snapshots in the commands that take, show and prune them.

``snapshots create`` takes them alone, and ``run`` before it copies the sources, both
against a fake NAS.
"""

import json
from collections.abc import Callable
from io import StringIO
from pathlib import Path

import pytest
from rich.console import Console

from nbkp.cli import app
from nbkp.config import (
    Config,
    RemoteVolume,
    RetentionConfig,
    VolumeInPlaceSnapshotsConfig,
    VolumeSlug,
)
from nbkp.config.output import format_human_config
from nbkp.config.testkit import write_config
from nbkp.remote.resolution import resolve_all_endpoints
from tests.fakes import FakeCommandRunner, FakeRsync, completed, fake_runtime
from tests.fixtures.cli import runner
from tests.nas import healthy_nas, nas_config
from tests.preflight.fake_hosts import FAILS

_PLACE = "/data/.nbkp-snapshots"


@pytest.fixture(autouse=True)
def in_tmp_path(tmp_path: Path, chdir: Callable[[Path], None]) -> None:
    """Run every test from ``tmp_path``, where it writes the config."""
    chdir(tmp_path)


def _config(*, enabled: bool = True) -> Config:
    """Return photos and music on ``/data`` of the NAS, copied to ``/backup``."""
    config = nas_config(syncs=("photos", "music"))
    data = RemoteVolume(
        slug="data",
        ssh_endpoint="nas",
        path="/data",
        in_place_snapshots=VolumeInPlaceSnapshotsConfig(
            engine="reflink",
            retention_rules=RetentionConfig(last=2),
        ),
    )
    return config.model_copy(
        update={
            "volumes": {**config.volumes, VolumeSlug("data"): data},
            "syncs": {
                slug: sync.model_copy(update={"enabled": enabled})
                for slug, sync in config.syncs.items()
            },
        },
    )


def _invoke(
    config: Config,
    *args: str,
    run: FakeCommandRunner | None = None,
    rsync: FakeRsync | None = None,
) -> tuple[int, str]:
    write_config(Path(), config)
    result = runner.invoke(
        app,
        [*args, "-c", "."],
        obj=fake_runtime(run=run or healthy_nas(), rsync=rsync),
    )
    return result.exit_code, result.output


def _outcomes(output: str) -> dict[str, str]:
    return {r["sync_slug"]: r["outcome"] for r in json.loads(output)["results"]}


def _copied(run: FakeCommandRunner) -> list[str]:
    """Return what a snapshot was taken of, in order."""
    return [
        argument.removesuffix("/.")
        for command in run.commands
        if command[0] == "cp"
        for argument in command
        if argument.endswith("/.")
    ]


@pytest.mark.parametrize("enabled", [True, False], ids=["read", "syncs disabled"])
def test_create_takes_a_snapshot_of_each_source_and_copies_nothing(
    *,
    enabled: bool,
) -> None:
    run, rsync = healthy_nas(), FakeRsync()
    config = _config(enabled=enabled)

    exit_code, output = _invoke(
        config,
        *("snapshots", "create", "-o", "json"),
        run=run,
        rsync=rsync,
    )

    assert exit_code == 0, output
    assert set(_outcomes(output)) == {"snapshot-photos-src", "snapshot-music-src"}
    assert _copied(run) == ["/data/photos", "/data/music"]
    assert not rsync.calls


def test_create_touches_only_the_drives_of_the_sources() -> None:
    run = healthy_nas()

    exit_code, output = _invoke(
        _config(),
        *("snapshots", "create", "-e", "photos-src", "-o", "json"),
        run=run,
    )

    assert exit_code == 0, output
    assert _copied(run) == ["/data/photos"]
    assert [v["slug"] for v in json.loads(output)["volumes"]] == ["data"]
    assert not any("/backup" in part for command in run.commands for part in command)


def test_a_dry_run_of_create_takes_none() -> None:
    run = healthy_nas()

    exit_code, output = _invoke(
        _config(),
        *("snapshots", "create", "--dry-run", "-o", "json"),
        run=run,
    )

    assert exit_code == 0, output
    assert json.loads(output)["dry_run"] is True
    assert not _copied(run)


@pytest.mark.parametrize("args", [(), ("-e", "photos-src")], ids=["all", "named"])
def test_create_fails_when_it_takes_no_snapshot(args: tuple[str, ...]) -> None:
    """Whoever waits for it before something risky must not go on."""
    away = healthy_nas(
        FakeCommandRunner().on("test", "-f", "/data/.nbkp-vol", returns=FAILS),
    )

    exit_code, _ = _invoke(_config(), "snapshots", "create", *args, run=away)

    assert exit_code == 1


def test_create_names_the_endpoints_it_knows() -> None:
    exit_code, output = _invoke(_config(), "snapshots", "create", "-e", "photos-dst")

    assert exit_code == 2
    assert "Known endpoints: music-src, photos-src" in output


@pytest.mark.parametrize("args", [(), ("-o", "json")])
def test_create_without_any_configured_says_how_to(args: tuple[str, ...]) -> None:
    exit_code, output = _invoke(nas_config(), "snapshots", "create", *args)

    assert exit_code == 2
    assert "Add `in-place-snapshots` to a volume" in output


def test_run_takes_the_snapshot_that_a_selected_sync_reads() -> None:
    """Else it would copy the source as it was at the last run."""
    run, rsync = healthy_nas(), FakeRsync()

    exit_code, output = _invoke(
        _config(),
        *("run", "-s", "photos", "-o", "json"),
        run=run,
        rsync=rsync,
    )

    assert exit_code == 0, output
    assert _outcomes(output) == {"snapshot-photos-src": "success", "photos": "success"}
    assert _copied(run) == ["/data/photos"]


def test_show_tells_the_snapshots_of_a_source_from_a_backup() -> None:
    exit_code, output = _invoke(_config(), "snapshots", "show", "-o", "json")

    assert exit_code == 0, output
    assert {r["sync_slug"]: r["in_place"] for r in json.loads(output)} == {
        "snapshot-photos-src": True,
        "snapshot-music-src": True,
        "photos": False,
        "music": False,
    }


@pytest.mark.parametrize("command", ["show", "prune"])
def test_a_named_sync_is_the_only_one_reported(command: str) -> None:
    exit_code, output = _invoke(
        _config(),
        *("snapshots", command, "-s", "photos", "-o", "json"),
    )

    assert exit_code == 0, output
    assert [r["sync_slug"] for r in json.loads(output)] == ["photos"]


def test_prune_covers_the_snapshots_of_a_source() -> None:
    names = [f"2026-03-0{day}T10:00:00.000Z" for day in (1, 2, 3)]
    run = healthy_nas(
        FakeCommandRunner()
        .on(
            "ls",
            f"{_PLACE}/photos/snapshots",
            returns=completed(stdout="\n".join(names) + "\n"),
        )
        .on(
            "readlink",
            f"{_PLACE}/photos/latest",
            returns=completed(stdout=f"snapshots/{names[-1]}\n"),
        ),
    )

    exit_code, output = _invoke(
        _config(),
        *("snapshots", "prune", "-n", "-s", "snapshot-photos-src", "-o", "json"),
        run=run,
    )

    assert exit_code == 0, output
    [result] = json.loads(output)["results"]
    assert result["deleted"] == [f"{_PLACE}/photos/snapshots/{names[0]}"]


def test_config_show_says_where_they_are() -> None:
    buffer = StringIO()
    config = _config()
    Console(file=buffer, width=200).print(
        format_human_config(config, resolved_endpoints=resolve_all_endpoints(config)),
    )
    assert "reflink (keep 2 last) in .nbkp-snapshots" in buffer.getvalue()
