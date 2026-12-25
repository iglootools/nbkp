"""
Integration tests: a network that goes silent ends a sync, instead of hanging it.

It is what a laptop leaving its Wi-Fi does: nothing says that the connection is over.
"""

import threading
from collections.abc import Callable
from concurrent.futures import Future
from pathlib import Path

import pytest

from nbkp.config import (
    Config,
    LocalVolume,
    RemoteVolume,
    RsyncOptions,
    RsyncSyncConfig,
    SshEndpoint,
    SyncEndpoint,
    Volume,
)
from nbkp.remote.errors import ssh_connection_errors
from nbkp.remote.pool import connection_scope
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.remote.testkit.constants import REMOTE_BACKUP_PATH
from nbkp.syncengine.rsync.command import ProgressMode, run_rsync
from tests._docker_fixtures import ssh_run
from tests._docker_fixtures.network import breakable_link

_GIVES_UP_WITHIN_SECONDS = 30
"""Far more than the three unanswered keepalives, a second apart, that it takes."""


def _quick_to_give_up(server: SshEndpoint) -> SshEndpoint:
    options = server.connection_options.model_copy(
        update={"server_alive_interval": 1, "banner_timeout": 1},
    )
    return server.model_copy(update={"connection_options": options})


def _outcome[T](action: Callable[[], T]) -> T:
    """Return what *action* does, or fail when it hangs."""
    # A daemon thread, so that one which hangs does not hang the test run too.
    future: Future[T] = Future()

    def run() -> None:
        try:
            future.set_result(action())
        except Exception as error:  # noqa: BLE001 -- raised again below
            future.set_exception(error)

    threading.Thread(target=run, daemon=True).start()
    return future.result(timeout=_GIVES_UP_WITHIN_SECONDS)


@pytest.mark.parametrize("direction", ["push", "pull"])
def test_rsync_fails(
    tmp_path: Path,
    docker_ssh_endpoint: SshEndpoint,
    docker_remote_volume: RemoteVolume,
    direction: str,
) -> None:
    here: Volume = LocalVolume(slug="here", path=str(tmp_path))
    there: Volume = docker_remote_volume.model_copy(update={"slug": "there"})
    if direction == "push":
        source, destination = here, there
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "file").write_bytes(bytes(30_000_000))
        subdirs = ("src", f"{tmp_path.name}-dst")
    else:
        source, destination = there, here
        remote_source = f"{REMOTE_BACKUP_PATH}/{tmp_path.name}-src"
        ssh_run(docker_ssh_endpoint, ["mkdir", remote_source])
        ssh_run(
            docker_ssh_endpoint,
            ["truncate", "-s", "30M", f"{remote_source}/file"],
        )
        subdirs = (f"{tmp_path.name}-src", "dst")
    sync = RsyncSyncConfig(
        slug="slow",
        source="source",
        destination="destination",
        # About a minute, so that the network goes silent in the middle.
        rsync_options=RsyncOptions(extra_options=["--bwlimit=500"]),
    )

    with breakable_link(_quick_to_give_up(docker_ssh_endpoint)) as (server, link):
        config = Config(
            ssh_endpoints={server.slug: server},
            volumes={source.slug: source, destination.slug: destination},
            sync_endpoints={
                "source": SyncEndpoint(
                    slug="source",
                    volume=source.slug,
                    subdir=subdirs[0],
                ),
                "destination": SyncEndpoint(
                    slug="destination",
                    volume=destination.slug,
                    subdir=subdirs[1],
                ),
            },
            syncs={sync.slug: sync},
        )
        result = _outcome(
            lambda: run_rsync(
                sync,
                config,
                progress=ProgressMode.OVERALL,
                on_output=lambda _chunk: link.go_silent(),
                resolved_endpoints=resolve_all_endpoints(config),
            ),
        )

    assert result.returncode != 0


def test_a_command_of_nbkps_own_fails(docker_ssh_endpoint: SshEndpoint) -> None:
    """Regression: Paramiko's keepalives ask for no answer, so it waited forever."""

    def lose_the_network_between_two_commands() -> None:
        with connection_scope():
            ssh_run(server, ["true"])
            link.go_silent()
            ssh_run(server, ["true"])

    with (
        breakable_link(_quick_to_give_up(docker_ssh_endpoint)) as (server, link),
        pytest.raises(ssh_connection_errors()),
    ):
        _outcome(lose_the_network_between_two_commands)
