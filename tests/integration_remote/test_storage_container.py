"""The storage container itself, started as `nbkp demo seed --docker` starts it."""

import uuid

import pytest

from nbkp.remote.testkit.docker import storage_container_spec
from tests._runtimes import KeyPair, StorageHosts
from tests._runtimes.capabilities import Capability
from tests._runtimes.docker_nosystemd import DockerNosystemdHosts


@pytest.mark.needs(Capability.DEMO_CONTAINER)
def test_luks_set_up_at_startup_is_ready_for_udisks(
    storage_hosts: StorageHosts,
    ssh_key_pair: KeyPair,
) -> None:
    """
    The LUKS volume is usable once sshd listens.

    The other tests set it up on demand, when udisks already runs. At startup, a setup
    that comes before udisks waits in vain for it, for longer than the demo waits for
    SSH.
    """
    assert isinstance(storage_hosts, DockerNosystemdHosts)
    spec = storage_container_spec(
        ssh_key_pair[1].read_text(),
        luks_mapper_name=f"test-enc-{uuid.uuid4().hex[:12]}",
        luks_enabled=True,
    )

    # It opens once sshd listens.
    with storage_hosts.open_container(spec) as container:
        logs = b"".join(container.get_logs()).decode()
        available = container.exec(["cat", "/srv/luks-available"]).output

    assert available.decode().strip() == "1", logs
    assert "udisks has no object" not in logs
