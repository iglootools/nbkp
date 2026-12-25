"""The storage container itself, started as `nbkp demo seed --docker` starts it."""

import time
import uuid
from pathlib import Path
from typing import cast

import docker as dockerlib
from docker.models.containers import Container

from nbkp.remote.testkit.docker import storage_container_spec

# They outlive the container otherwise.
_DETACH_LOOPS = """
for image in /srv/*.img; do
    for device in $(losetup --noheadings --output NAME --associated "$image"); do
        losetup --detach "$device"
    done
done
"""


def test_luks_set_up_at_startup_is_ready_for_udisks(
    docker_image: str,
    ssh_key_pair: tuple[Path, Path],
) -> None:
    """
    The LUKS volume is usable once sshd listens.

    The other tests set it up on demand, when udisks already runs. At startup, a setup
    that comes before udisks waits in vain for it, for longer than the demo waits for
    SSH.
    """
    spec = storage_container_spec(
        ssh_key_pair[1].read_text(),
        luks_mapper_name=f"test-enc-{uuid.uuid4().hex[:12]}",
        luks_enabled=True,
    )
    # docker leaves run() unannotated; retire the cast when it annotates it.
    container = cast(
        "Container",
        dockerlib.from_env().containers.run(
            docker_image,
            detach=True,
            privileged=spec.privileged,
            environment=spec.environment,
            volumes={
                host: {"bind": path, "mode": mode}
                for host, (path, mode) in spec.binds.items()
            },
        ),
    )
    try:
        logs = _logs_until_listening(container)
        available = container.exec_run(["cat", "/srv/luks-available"]).output
    finally:
        container.exec_run(["bash", "-c", _DETACH_LOOPS])
        container.remove(force=True, v=True)

    assert available.decode().strip() == "1", logs
    assert "udisks has no object" not in logs


def _logs_until_listening(container: Container) -> str:
    deadline = time.monotonic() + 150
    while time.monotonic() < deadline:
        logs = cast("bytes", container.logs()).decode()
        if "Server listening" in logs:
            return logs
        time.sleep(0.5)
    raise TimeoutError(container.logs().decode())
