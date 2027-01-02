"""What several of the tests on local directories need."""

from collections.abc import Iterator

import pytest

from tests.rclone_config import Storage, serving_storage


@pytest.fixture(scope="session")
def storage(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Storage]:
    """Serve the temporary directories of the tests, for rclone to reach."""
    root = tmp_path_factory.getbasetemp()
    with serving_storage(root, tmp_path_factory.mktemp("rclone")) as storage:
        yield storage
