"""The folders that the tests of the ids share."""

from pathlib import Path

import pytest

from tests.identity.places import PlacesSetup


@pytest.fixture
def setup(tmp_path: Path) -> PlacesSetup:
    return PlacesSetup(tmp_path)


@pytest.fixture
def locked(setup: PlacesSetup) -> PlacesSetup:
    setup.init_all()
    result = setup.record()
    assert result.exit_code == 0, result.output
    return setup
