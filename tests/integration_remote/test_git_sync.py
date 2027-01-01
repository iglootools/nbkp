"""Integration tests: a git sync mirrors on the remote host that holds its volumes."""

from pathlib import Path

from nbkp.config import (
    Config,
    GitSyncConfig,
    RemoteVolume,
    SnapshotsConfig,
    SshEndpoint,
    SyncEndpoint,
)
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.remote.testkit.constants import REMOTE_BACKUP_PATH
from nbkp.syncengine.git.mirror import check_service, mirror
from nbkp.syncengine.service import ServiceState
from tests._storage_fixtures import ssh_run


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
                snapshots=SnapshotsConfig(engine="hard-link"),
            ),
        },
        syncs={sync.slug: sync},
    )


def test_it_mirrors_into_a_snapshot_then_from_the_previous_one(
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
    remote_backup_volume: RemoteVolume,
) -> None:
    base = f"{REMOTE_BACKUP_PATH}/{tmp_path.name}"
    repository = f"{base}/in dir/my app"
    commit = [
        *("git", "-C", repository, "-c", "user.name=Me", "-c", "user.email=me@a.b"),
        *("commit", "--quiet", "--allow-empty", "-m"),
    ]
    ssh_run(storage_endpoint, ["mkdir", "-p", f"{base}/out/snapshots"])
    ssh_run(storage_endpoint, ["git", "init", "--quiet", repository])
    ssh_run(storage_endpoint, [*commit, "first"])
    sync = GitSyncConfig(slug="s", source="in", destination="out")
    config = _config(storage_endpoint, remote_backup_volume, tmp_path.name, sync)
    endpoints = resolve_all_endpoints(config)

    first = mirror(
        sync,
        config,
        dest_suffix="snapshots/1",
        resolved_endpoints=endpoints,
    )
    ssh_run(storage_endpoint, [*commit, "second"])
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
            storage_endpoint,
            [
                *("git", "-C", f"{base}/out/snapshots/{name}/my app.git"),
                *("log", "-1", "--format=%s"),
            ],
        ).stdout.strip()
        for name in "12"
    ]
    assert messages == ["first", "second"]


def test_it_fetches_the_lfs_files_with_the_git_lfs_of_the_host(
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
    remote_backup_volume: RemoteVolume,
) -> None:
    base = f"{REMOTE_BACKUP_PATH}/{tmp_path.name}"
    repository = f"{base}/in dir/app"
    commit = """
    set -e
    git init --quiet "$1"; cd "$1"
    git lfs install --local >/dev/null; git lfs track "*.bin" >/dev/null
    echo large >a.bin; git add --all
    git -c user.name=Me -c user.email=me@a.b commit --quiet -m first
    """
    ssh_run(storage_endpoint, ["mkdir", "-p", f"{base}/out/snapshots"])
    ssh_run(storage_endpoint, ["sh", "-c", commit, "sh", repository])
    sync = GitSyncConfig(slug="s", source="in", destination="out")
    config = _config(storage_endpoint, remote_backup_volume, tmp_path.name, sync)

    results = [
        mirror(
            sync,
            config,
            dest_suffix=f"snapshots/{name}",
            link_dest=link_dest,
            resolved_endpoints=resolve_all_endpoints(config),
        )
        for name, link_dest in (("1", None), ("2", "../1"))
    ]

    assert [r.returncode for r in results] == [0, 0], results[-1].stdout
    # Shared by the two snapshots, and not with the original.
    found = ssh_run(
        storage_endpoint,
        [
            *("find", f"{base}/out/snapshots", "-path", "*/lfs/objects/*"),
            *("-type", "f", "-links", "2"),
        ],
    ).stdout.splitlines()
    assert len(found) == len(results)
    assert ssh_run(storage_endpoint, ["cat", found[0]]).stdout == "large\n"


def test_whether_a_server_answers_is_asked_from_the_host(
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
    remote_backup_volume: RemoteVolume,
) -> None:
    """Port 22 is the host's own ssh server: it refuses nbkp's lack of a key."""

    def available(url: str) -> bool:
        sync = GitSyncConfig(slug="s", destination="out", repositories=[url])
        config = _config(storage_endpoint, remote_backup_volume, tmp_path.name, sync)
        answer = check_service(sync, config, resolve_all_endpoints(config))
        return answer.state is ServiceState.READY

    assert available("ssh://127.0.0.1:22/a")
    assert not available("ssh://127.0.0.1:1/a")
