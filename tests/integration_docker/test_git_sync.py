"""Integration tests: a git sync mirrors on the remote host that holds its volumes."""

from pathlib import Path

from nbkp.config import (
    Config,
    GitSyncConfig,
    HardLinkSnapshotConfig,
    RemoteVolume,
    SshEndpoint,
    SyncEndpoint,
)
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.remote.testkit.docker import REMOTE_BACKUP_PATH
from nbkp.syncengine.git.mirror import check_service, mirror
from nbkp.syncengine.service import ServiceState
from tests._docker_fixtures import ssh_run


def _config(
    server: SshEndpoint,
    volume: RemoteVolume,
    name: str,
    sync: GitSyncConfig,
) -> Config:
    return Config(
        ssh_endpoints={server.slug: server},
        volumes={volume.slug: volume},
        sync_endpoints={
            "in": SyncEndpoint(slug="in", volume=volume.slug, subdir=f"{name}/in dir"),
            "out": SyncEndpoint(
                slug="out",
                volume=volume.slug,
                subdir=f"{name}/out",
                hard_link_snapshots=HardLinkSnapshotConfig(enabled=True),
            ),
        },
        syncs={sync.slug: sync},
    )


def test_it_mirrors_into_a_snapshot_then_from_the_previous_one(
    tmp_path: Path,
    docker_ssh_endpoint: SshEndpoint,
    docker_remote_volume: RemoteVolume,
) -> None:
    base = f"{REMOTE_BACKUP_PATH}/{tmp_path.name}"
    repository = f"{base}/in dir/my app"
    commit = [
        *("git", "-C", repository, "-c", "user.name=Me", "-c", "user.email=me@a.b"),
        *("commit", "--quiet", "--allow-empty", "-m"),
    ]
    ssh_run(docker_ssh_endpoint, ["mkdir", "-p", f"{base}/out/snapshots"])
    ssh_run(docker_ssh_endpoint, ["git", "init", "--quiet", repository])
    ssh_run(docker_ssh_endpoint, [*commit, "first"])
    sync = GitSyncConfig(slug="s", source="in", destination="out")
    config = _config(docker_ssh_endpoint, docker_remote_volume, tmp_path.name, sync)
    endpoints = resolve_all_endpoints(config)

    first = mirror(
        sync,
        config,
        dest_suffix="snapshots/1",
        resolved_endpoints=endpoints,
    )
    ssh_run(docker_ssh_endpoint, [*commit, "second"])
    second = mirror(
        sync,
        config,
        dest_suffix="snapshots/2",
        link_dest="../1",
        resolved_endpoints=endpoints,
    )

    assert first.returncode == 0, first.stdout
    assert second.returncode == 0, second.stdout
    messages = [
        ssh_run(
            docker_ssh_endpoint,
            [
                *("git", "-C", f"{base}/out/snapshots/{name}/my app.git"),
                *("log", "-1", "--format=%s"),
            ],
        ).stdout.strip()
        for name in "12"
    ]
    assert messages == ["first", "second"]


def test_whether_a_server_answers_is_asked_from_the_host(
    tmp_path: Path,
    docker_ssh_endpoint: SshEndpoint,
    docker_remote_volume: RemoteVolume,
) -> None:
    """Port 22 is the host's own ssh server: it refuses nbkp's lack of a key."""

    def available(url: str) -> bool:
        sync = GitSyncConfig(slug="s", destination="out", repositories=[url])
        config = _config(docker_ssh_endpoint, docker_remote_volume, tmp_path.name, sync)
        answer = check_service(sync, config, resolve_all_endpoints(config))
        return answer.state is ServiceState.READY

    assert available("ssh://127.0.0.1:22/a")
    assert not available("ssh://127.0.0.1:1/a")
