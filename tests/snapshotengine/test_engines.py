"""What must hold for every snapshot engine, a new one included."""

from datetime import UTC, datetime
from pathlib import Path
from typing import get_args

import pytest

from nbkp.config import (
    LocalVolume,
    RemoteVolume,
    SnapshotEngine,
    SnapshotsConfig,
    SshEndpoint,
    SshEndpointSlug,
    SyncEndpoint,
    VolumeSlug,
)
from nbkp.preflight.status.ssh import SshEndpointStatus, SshEndpointToolNeeds
from nbkp.preflight.volume_checks import observe_ssh_endpoint
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.snapshotengine.engines import describe
from tests import every_host
from tests.fakes import FakeCommandRunner
from tests.fixtures.config import two_volume_config
from tests.preflight.fake_hosts import healthy_host, local_tools

_ENGINES = get_args(SnapshotEngine)
_ROOT = Path(__file__).parents[2]


@pytest.mark.parametrize("engine", _ENGINES)
def test_an_engine_snapshots_staging_when_the_config_says_it_has_one(
    engine: SnapshotEngine,
) -> None:
    endpoint = SyncEndpoint(
        slug="dst",
        volume="usb",
        snapshots=SnapshotsConfig(engine=engine),
    )
    assert endpoint.has_staging == (describe(engine).create_snapshot is not None)


@pytest.mark.parametrize(
    ("engine", "program"),
    [
        (engine, program)
        for engine in _ENGINES
        for program in describe(engine).programs
        if program not in every_host.PROGRAMS
    ],
)
def test_preflight_refuses_a_host_without_a_program_the_engine_runs(
    engine: SnapshotEngine,
    program: str,
) -> None:
    """One it does not look for fails in the middle of a run instead of before it."""

    def errors(*missing: str) -> list[str]:
        return [
            *SshEndpointStatus.from_diagnostics(
                SshEndpointSlug("localhost"),
                observe_ssh_endpoint(
                    LocalVolume(slug="usb", path="/mnt/usb"),
                    {},
                    run=healthy_host(),
                    which=local_tools(missing=missing),
                ),
                SshEndpointToolNeeds(snapshot_engines=frozenset({engine})),
            ).errors,
        ]

    assert errors() == []
    assert errors(program) != []


def _program_of(cmd: list[str]) -> str:
    """Return the program *cmd* runs, which for zfs is below a script and its limit."""
    return cmd[5] if cmd[:2] == ["sh", "-c"] else cmd[0]


@pytest.mark.parametrize("engine", _ENGINES)
def test_an_engine_names_every_program_it_runs(engine: SnapshotEngine) -> None:
    sync, config = two_volume_config(
        dst=RemoteVolume(slug="dst", ssh_endpoint="nas", path="/srv"),
        ssh_endpoints=[SshEndpoint(slug="nas", host="nas.local")],
        dst_snapshots=SnapshotsConfig(engine=engine),
    )
    resolved = resolve_all_endpoints(config)
    description = describe(engine)
    run = FakeCommandRunner()
    if description.create_snapshot is not None:
        description.create_snapshot(
            sync,
            config,
            now=datetime(2026, 1, 1, tzinfo=UTC),
            platform="linux",
            resolved_endpoints=resolved,
            run=run,
        )
    description.delete_snapshot(
        "/srv/snapshots/2026-01-01T00:00:00.000Z",
        config.volumes[VolumeSlug("dst")],
        resolved,
        run=run,
    )

    programs = {_program_of(cmd) for cmd in run.commands}
    assert programs
    assert programs <= {*description.programs}


@pytest.mark.parametrize("engine", _ENGINES)
@pytest.mark.parametrize(
    "document",
    [
        "README.md",
        "docs/domain.md",
        "docs/features.md",
        "docs/usage.md",
        "docs/internals.md",
    ],
)
def test_an_engine_is_documented_where_users_choose_one(
    document: str,
    engine: SnapshotEngine,
) -> None:
    text = (_ROOT / document).read_text(encoding="utf-8").lower()
    assert engine in text.replace("hard link", "hard-link")
