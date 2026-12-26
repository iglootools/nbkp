"""What must hold for every snapshot engine, a new one included."""

from pathlib import Path
from typing import get_args

import pytest

from nbkp.config import SnapshotEngine, SnapshotsConfig, SyncEndpoint
from nbkp.snapshotengine.engines import describe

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
