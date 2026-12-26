"""
What every runtime's storage host must be (docs/test-runtimes.md).

One that lacks some of it would not always fail the other tests: a root login, for one,
makes most of them pass more easily.
"""

import pytest

from nbkp.config import SshEndpoint
from nbkp.remote.testkit.constants import (
    REMOTE_BTRFS_PATH,
    REMOTE_XFS_NO_REFLINK_PATH,
    REMOTE_XFS_PATH,
)
from tests._storage_fixtures import ssh_exec


def test_the_user_has_no_rights_of_root(storage_endpoint: SshEndpoint) -> None:
    assert ssh_exec(storage_endpoint, "id -un").stdout == "testuser\n"
    assert ssh_exec(storage_endpoint, "id -u").stdout != "0\n"
    refused = ssh_exec(storage_endpoint, "sudo -n true", check=False)
    assert refused.returncode != 0


@pytest.mark.parametrize(
    ("path", "filesystem", "reflinks"),
    [
        (REMOTE_BTRFS_PATH, "btrfs", True),
        (REMOTE_XFS_PATH, "xfs", True),
        (REMOTE_XFS_NO_REFLINK_PATH, "xfs", False),
    ],
)
def test_a_volume_has_its_filesystem_and_the_user_can_write_to_it(
    path: str,
    filesystem: str,
    storage_endpoint: SshEndpoint,
    *,
    reflinks: bool,
) -> None:
    assert ssh_exec(storage_endpoint, f"stat -f -c %T {path}").stdout == (
        f"{filesystem}\n"
    )
    cloned = ssh_exec(
        storage_endpoint,
        f"cd {path} && echo a >probe && cp --reflink=always probe probe-clone;"
        " result=$?; rm -f probe probe-clone; exit $result",
        check=False,
    )
    assert (cloned.returncode == 0) == reflinks
