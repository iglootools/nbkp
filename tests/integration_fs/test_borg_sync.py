"""Integration tests: Borg syncs with the real Borg 2, and repositories on disk."""

import json
import os
import shutil
import socket
import subprocess
import time
from collections.abc import Callable, Iterator
from contextlib import suppress
from pathlib import Path

import pytest
from pydantic import SecretStr

from nbkp.config import (
    BorgRetentionConfig,
    BorgService,
    BorgSyncConfig,
    Config,
    LocalVolume,
    SnapshotsConfig,
    SyncEndpoint,
    Volume,
)
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.syncengine import engines
from nbkp.syncengine.borg.engine import (
    back_up,
    check_service,
    is_incomplete,
)
from nbkp.syncengine.process import (
    NO_FILES,
    NO_SECRETS,
    Secrets,
    SentFiles,
    StopMethod,
    run_local_process,
)
from nbkp.syncengine.service import RefusalKind, ServiceAnswer, ServiceState
from tests.rclone_config import Storage

_MISE_CONFIG = Path(__file__).parents[2] / "mise.toml"
_PASSWORD = "correct horse"
_SUBDIR = "da[t]a \\ dir"
"""A name that is hard to quote."""
_SYNC = BorgSyncConfig(slug="docs-to-borg", destination="r", source="data")
_KEYS = {"AWS_ACCESS_KEY_ID": "key-id", "AWS_SECRET_ACCESS_KEY": "key"}
_SECRETS = {"p": _PASSWORD, "key-id": "kid", "key": "ksecret"}


@pytest.fixture
def data(tmp_path: Path) -> Path:
    """Return the directory of the sync endpoint."""
    path = tmp_path / "v" / _SUBDIR
    path.mkdir(parents=True)
    return path


@pytest.fixture(scope="module")
def empty_repository(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("borg") / "repository"
    _borg(str(path), "repo-create", "--encryption", "aes256-ocb")
    return path


@pytest.fixture
def repository(tmp_path: Path, empty_repository: Path) -> str:
    """Return a copy of a repository, which Borg sees as one that was moved."""
    drive = tmp_path / "drive"
    drive.mkdir()
    return str(shutil.copytree(empty_repository, drive / "repository"))


def _borg(repository: str, *args: str, cwd: Path | None = None) -> str:
    return subprocess.run(
        ["borg", "--repo", repository, *args],
        env=_by_hand(repository),
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def _by_hand(repository: str) -> dict[str, str]:
    """Return the environment of a Borg with a state of its own, for *repository*."""
    return {
        **os.environ,
        "BORG_PASSPHRASE": _PASSWORD,
        "BORG_HOSTNAME": "v",
        "BORG_BASE_DIR": f"{repository}-state",
        "BORG_RELOCATED_REPO_ACCESS_IS_OK": "yes",
        "MISE_GLOBAL_CONFIG_FILE": str(_MISE_CONFIG),
    }


def _id_of(repository: str) -> str:
    info = json.loads(_borg(repository, "repo-info", "--json"))
    return str(info["repository"]["id"])


def _archives(repository: str) -> list[dict[str, str]]:
    """Return the archives, oldest first."""
    listed = json.loads(_borg(repository, "repo-list", "--json"))
    return [dict(archive) for archive in listed["archives"]]


def _back_up_by_hand(
    repository: str,
    data: Path,
    *,
    name: str = _SYNC.slug,
    tag: str = "nbkp",
) -> None:
    """Make an archive as a run does, in fewer starts of Borg, each half a second."""
    _borg(repository, "create", "--tag", tag, name, ".", cwd=data)


def _files(repository: str) -> list[str]:
    """Return the paths of the files of the archive: Borg fails if there are others."""
    lines = _borg(repository, "list", _SYNC.slug, "--json-lines").splitlines()
    items = [json.loads(line) for line in lines]
    return sorted(i["path"] for i in items if not i["mode"].startswith("d"))


def _config(
    tmp_path: Path,
    repository: str,
    sync: BorgSyncConfig = _SYNC,
    *,
    snapshots: bool = False,
    credentials: dict[str, str] | None = None,
) -> Config:
    return Config.model_validate(
        {
            "volumes": {
                "v": LocalVolume(slug="v", path=str(tmp_path / "v")),
                "drive": LocalVolume(slug="drive", path=str(tmp_path / "drive")),
            },
            "services": {
                "r": BorgService.model_validate(
                    {
                        "slug": "r",
                        "type": "borg",
                        # A path is where the sync endpoint has the repository.
                        **(
                            {"sync-endpoint": "drive"}
                            if repository.startswith("/")
                            else {"repository": repository}
                        ),
                        "credential-id": "p",
                        "credentials": credentials or {},
                    },
                ),
            },
            "sync-endpoints": {
                "data": SyncEndpoint(
                    slug="data",
                    volume="v",
                    subdir=_SUBDIR,
                    snapshots=SnapshotsConfig(engine="hard-link")
                    if snapshots
                    else None,
                ),
                "drive": SyncEndpoint(slug="drive", volume="drive"),
            },
            "syncs": {sync.slug: sync},
        },
    )


def _with_state(tmp_path: Path, cmd: list[str]) -> list[str]:
    """
    Return *cmd* with a state and remotes of its own, rather than those of the user.

    Backups run in their source, where a shim of mise finds no version of Borg without
    the project's configuration.
    """
    return [
        "env",
        f"BORG_BASE_DIR={tmp_path}/state",
        f"RCLONE_CONFIG={tmp_path}/rclone.conf",
        # Else an S3 server that does not answer is tried for several seconds.
        "AWS_MAX_ATTEMPTS=1",
        f"MISE_GLOBAL_CONFIG_FILE={_MISE_CONFIG}",
        *cmd,
    ]


def _run(
    tmp_path: Path,
    repository: str,
    sync: BorgSyncConfig = _SYNC,
    *,
    dry_run: bool = False,
    snapshots: bool = False,
) -> subprocess.CompletedProcess[str]:
    def run_process(
        cmd: list[str],
        on_output: Callable[[str], None] | None,
        *,
        stop: StopMethod,
        secrets: Secrets = NO_SECRETS,
        files: SentFiles = NO_FILES,
    ) -> subprocess.CompletedProcess[str]:
        assert _PASSWORD not in " ".join(cmd)
        return run_local_process(
            _with_state(tmp_path, cmd),
            on_output,
            stop=stop,
            secrets=secrets,
            files=files,
        )

    return back_up(
        sync,
        _config(tmp_path, repository, sync, snapshots=snapshots),
        dry_run=dry_run,
        resolved_endpoints={},
        credential_fn=lambda i: SecretStr(_SECRETS[i]),
        run_process=run_process,
    )


def _runner(tmp_path: Path, password: str = _PASSWORD) -> VolumeCommandRunner:
    """Return what runs a check, which must not show *password*."""

    def run(
        cmd: list[str],
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        stdin: str | None = None,
        idempotent: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        assert password not in " ".join(cmd)
        return run_on_volume(
            _with_state(tmp_path, cmd),
            volume,
            resolved_endpoints,
            stdin=stdin,
            idempotent=idempotent,
        )

    return run


def _check(
    tmp_path: Path,
    repository: str,
    password: str = _PASSWORD,
    *,
    sync: BorgSyncConfig = _SYNC,
    key: str | None = None,
) -> ServiceAnswer:
    secrets = {**_SECRETS, "p": password, "key": key or ""}
    return check_service(
        sync,
        _config(
            tmp_path,
            repository,
            sync,
            credentials=_KEYS if key is not None else None,
        ),
        {},
        credential_fn=lambda i: SecretStr(secrets[i]),
        run=_runner(tmp_path, password),
    )


def _keeping(last: int) -> BorgSyncConfig:
    return _SYNC.model_copy(update={"retention_rules": BorgRetentionConfig(last=last)})


def test_a_backup_can_be_restored(tmp_path: Path, data: Path, repository: str) -> None:
    (data / ".nbkp-src").touch()
    (data / "a b").mkdir()
    (data / "a b" / "letter").write_text("dear")
    (data / "a b" / ".nbkp-x").touch()

    result = _run(tmp_path, repository)

    assert result.returncode == 0, result.stdout
    assert _PASSWORD not in result.stdout
    (back := tmp_path / "back").mkdir()
    _borg(repository, "extract", _SYNC.slug, cwd=back)
    # What is restored starts at the source, and leaves the sentinels out.
    assert [p for p in back.rglob("*") if p.is_file()] == [back / "a b" / "letter"]
    assert (back / "a b" / "letter").read_text() == "dear"


def test_nothing_in_the_repository_can_be_read(
    tmp_path: Path,
    data: Path,
    repository: str,
) -> None:
    """Neither what the files hold, nor what they and their folders are called."""
    (data / "secret-folder").mkdir()
    (data / "secret-folder" / "secret-file").write_text("secret-content" * 1000)
    assert _run(tmp_path, repository).returncode == 0
    assert len(_files(repository)) == 1

    stored = [p for p in Path(repository).rglob("*") if p.is_file()]
    assert stored
    for path in stored:
        assert b"secret-" not in path.read_bytes(), path
        assert "secret-" not in str(path.relative_to(repository))


def test_the_latest_snapshot_is_read_and_not_its_symlink(
    tmp_path: Path,
    data: Path,
    repository: str,
) -> None:
    sync = _SYNC.model_copy(update={"options": ["--list"]})
    for number in ("1", "2"):
        snapshot = data / "snapshots" / number
        snapshot.mkdir(parents=True)
        # As a file of a hard-link snapshot, or of a clone: same size and time.
        (snapshot / "a").write_text("same")
        os.utime(snapshot / "a", (1_700_000_000, 1_700_000_000))
        # Borg reads again the newest files of a backup, as they may still change.
        # Both could be made in the same tick of the clock, so this one is set ahead.
        (snapshot / "newest").touch()
        soon = time.time() + 60
        os.utime(snapshot / "newest", (soon, soon))
        (data / "latest").unlink(missing_ok=True)
        (data / "latest").symlink_to(f"snapshots/{number}")
        result = _run(tmp_path, repository, sync, snapshots=True)
        assert result.returncode == 0, result.stdout

    # The second run does not take it for a changed file, and read it again.
    assert {"U a", "A newest"} < set(result.stdout.splitlines())


def test_excludes_start_from_the_source(
    tmp_path: Path,
    data: Path,
    repository: str,
) -> None:
    for name in ("top", "deep/top", "x.tmp", "deep/y.tmp", "deep/.DS_Store"):
        (data / name).parent.mkdir(exist_ok=True)
        (data / name).touch()

    sync = _SYNC.model_copy(update={"exclude": ["pp:top", "*.tmp"]})
    result = _run(tmp_path, repository, sync)

    assert result.returncode == 0, result.stdout
    assert _files(repository) == ["deep/top"]


def test_old_archives_are_pruned(tmp_path: Path, data: Path, repository: str) -> None:
    """Those of this sync only: the repository may have others."""
    (data / "a").touch()
    _back_up_by_hand(repository, data, tag="by-hand")
    _back_up_by_hand(repository, data, name="other-sync")
    _back_up_by_hand(repository, data)
    result = _run(tmp_path, repository, _keeping(1))
    assert result.returncode == 0, result.stdout

    assert [archive["name"] for archive in _archives(repository)] == [
        _SYNC.slug,
        "other-sync",
        _SYNC.slug,
    ]


def test_a_dry_run_changes_nothing(
    tmp_path: Path,
    data: Path,
    repository: str,
) -> None:
    (data / "a").write_text("1")
    for _ in range(2):
        _back_up_by_hand(repository, data)
    before = sorted(Path(repository).rglob("*"))

    (data / "a").write_text("2")
    result = _run(tmp_path, repository, _keeping(1), dry_run=True)

    assert result.returncode == 0, result.stdout
    assert "Would prune" in result.stdout
    assert sorted(Path(repository).rglob("*")) == before


def test_an_empty_source_is_backed_up_like_any_other(
    tmp_path: Path,
    data: Path,
    repository: str,
) -> None:
    """Its sentinel tells that it is the right source, and not what is in it."""
    (data / "a").touch()
    _back_up_by_hand(repository, data)
    (data / "a").unlink()

    result = _run(tmp_path, repository, _keeping(1))

    assert result.returncode == 0, result.stdout
    assert _files(repository) == []


def test_a_missing_source_replaces_nothing(
    tmp_path: Path,
    data: Path,
    repository: str,
) -> None:
    data.rmdir()
    assert _run(tmp_path, repository, _keeping(1)).returncode != 0
    assert not _archives(repository)


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read every file")
def test_a_file_that_cannot_be_read_keeps_the_older_archives(
    tmp_path: Path,
    data: Path,
    repository: str,
) -> None:
    for name in ("a", "b"):
        (data / name).write_text(name)
    _back_up_by_hand(repository, data)

    (data / "b").write_text("changed")
    (data / "b").chmod(0)
    result = _run(tmp_path, repository, _keeping(1))

    assert is_incomplete(result.returncode), result.stdout
    assert len(_archives(repository)) == 2


def test_the_lock_of_a_killed_run_is_removed(
    tmp_path: Path,
    data: Path,
    repository: str,
) -> None:
    (data / "a").touch()
    killed = subprocess.Popen(
        ["borg", "--repo", repository, "create", "by-hand", "-"],
        env=_by_hand(repository),
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
    )
    locks = Path(repository) / "locks"
    deadline = time.monotonic() + 20
    # Borg writes a lock as a .tmp file, then renames it.
    while not [lock for lock in locks.glob("*") if lock.suffix != ".tmp"]:
        assert time.monotonic() < deadline
        time.sleep(0.05)
    killed.kill()
    killed.communicate()
    assert list(locks.iterdir())

    result = _run(tmp_path, repository, _keeping(1))

    assert result.returncode == 0, result.stdout
    assert not list(locks.iterdir())


def test_a_repository_that_opens_has_its_id(tmp_path: Path, repository: str) -> None:
    answer = _check(tmp_path, repository)
    assert answer.state is ServiceState.READY
    assert answer.repository_id == _id_of(repository)


def test_a_wrong_password_is_refused(tmp_path: Path, repository: str) -> None:
    answer = _check(tmp_path, repository, "hunter2")
    assert answer.refusal is RefusalKind.WRONG_PASSWORD
    assert "hunter2" not in answer.detail


@pytest.mark.parametrize("exists", [True, False])
def test_a_missing_repository_is_not_created(tmp_path: Path, *, exists: bool) -> None:
    """Its address may be wrong, and its older archives somewhere else."""
    place = tmp_path / "drive" / "repository"
    if exists:
        place.mkdir(parents=True)
        (place / "file").touch()
    answer = _check(tmp_path, str(place))
    assert answer.refusal is RefusalKind.REPOSITORY_MISSING
    assert place.exists() == exists


def test_a_repository_on_a_remote_of_rclone(
    tmp_path: Path,
    data: Path,
    storage: Storage,
) -> None:
    """How Borg reaches a storage it does not know, such as kDrive."""
    (data / "a").touch()
    (tmp_path / "rclone.conf").write_text(storage.section)
    repository = f"rclone:{storage.address(str(tmp_path / 'through-rclone'))}"
    assert _check(tmp_path, repository).refusal is RefusalKind.REPOSITORY_MISSING
    on_disk = str(tmp_path / "through-rclone")
    _borg(on_disk, "repo-create", "--encryption", "aes256-ocb")

    result = _run(tmp_path, repository)

    assert result.returncode == 0, result.stdout
    assert _check(tmp_path, repository).repository_id == _id_of(on_disk)
    assert len(_files(on_disk)) == 1


def test_a_remote_of_rclone_that_is_a_local_folder_is_found(tmp_path: Path) -> None:
    (tmp_path / "rclone.conf").write_text("[drive]\ntype = alias\nremote = /mnt/usb\n")
    answer = engines.check_service(
        _SYNC,
        _config(tmp_path, "rclone:drive:docs"),
        {},
        credential_fn=lambda i: SecretStr(_SECRETS[i]),
        run=_runner(tmp_path),
    )
    assert answer == ServiceAnswer(ServiceState.LOCAL_FOLDER, "/mnt/usb")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def s3(tmp_path: Path) -> Iterator[str]:
    """Return the address for a repository on an S3 server of this machine."""
    port = _free_port()
    (tmp_path / "s3" / "bucket").mkdir(parents=True)
    rclone = shutil.which("rclone")
    assert rclone is not None
    server = subprocess.Popen(
        [
            *(rclone, "serve", "s3", "--config", os.devnull),
            *("--addr", f"127.0.0.1:{port}", "--auth-key", "kid,ksecret"),
            str(tmp_path / "s3"),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 20
    while True:
        with suppress(OSError), socket.create_connection(("127.0.0.1", port), 1):
            break
        assert time.monotonic() < deadline
        time.sleep(0.05)
    yield f"s3:http://127.0.0.1:{port}/bucket/docs"
    server.terminate()
    server.wait()


def test_wrong_keys_of_a_bucket_are_refused(tmp_path: Path, s3: str) -> None:
    answer = _check(tmp_path, s3, key="wrong")
    assert answer.state is ServiceState.REFUSED
    assert answer.refusal is RefusalKind.OTHER
    assert "SignatureDoesNotMatch" in answer.detail


@pytest.mark.parametrize("address", ["sftp://127.0.0.1:{port}/r", "s3:{url}/bucket/r"])
def test_a_server_that_does_not_answer_is_absent(tmp_path: Path, address: str) -> None:
    port = _free_port()
    repository = address.format(port=port, url=f"http://127.0.0.1:{port}")
    answer = _check(tmp_path, repository, key="k")
    assert answer.state is ServiceState.NO_ANSWER
