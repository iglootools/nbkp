"""Integration tests: restic syncs with the real restic, and repositories on disk."""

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
    Config,
    LocalVolume,
    ResticRetentionConfig,
    ResticService,
    ResticSyncConfig,
    SnapshotsConfig,
    SyncEndpoint,
    Volume,
)
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.syncengine import engines
from nbkp.syncengine.process import (
    NO_FILES,
    NO_SECRETS,
    Secrets,
    SentFiles,
    StopMethod,
    run_local_process,
)
from nbkp.syncengine.restic.engine import check_service, transfer
from nbkp.syncengine.service import RefusalKind, ServiceAnswer, ServiceState
from tests.integration_fs.cheap_repository import make_cheap
from tests.rclone_config import Storage

_MISE_CONFIG = Path(__file__).parents[2] / "mise.toml"
_PASSWORD = "correct horse"
_SUBDIR = "da[t]a \\ dir"
"""A name that is hard to quote."""
_SYNC = ResticSyncConfig(slug="s", destination="r", source="data")
_RESTORE = ResticSyncConfig(
    slug="back",
    source="r",
    destination="restored",
    snapshots_of="s",
)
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
    """
    Return a repository to copy: restic takes seconds to create one.

    It measures how long the computer takes to derive a key from the password.
    """
    path = tmp_path_factory.mktemp("restic") / "repository"
    _restic(str(path), "init")
    make_cheap(path, _PASSWORD)
    return path


@pytest.fixture
def repository(tmp_path: Path, empty_repository: Path) -> str:
    drive = tmp_path / "drive"
    drive.mkdir()
    return str(shutil.copytree(empty_repository, drive / "repository"))


def _restic(repository: str, *args: str) -> str:
    return subprocess.run(
        ["restic", "--no-cache", "--repo", repository, *args],
        env={**os.environ, "RESTIC_PASSWORD": _PASSWORD},
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def _id_of(repository: str) -> str:
    return str(json.loads(_restic(repository, "cat", "config"))["id"])


def _tags(repository: str) -> list[list[str]]:
    """Return the tags of each snapshot, oldest first."""
    snapshots = json.loads(_restic(repository, "snapshots", "--json"))
    return [[str(tag) for tag in snapshot["tags"]] for snapshot in snapshots]


def _files(repository: str, snapshot: str = "latest") -> list[str]:
    """Return the paths of the files of *snapshot*, from what was backed up."""
    lines = _restic(repository, "ls", snapshot, "--json").splitlines()
    nodes = [json.loads(line) for line in lines]
    return sorted(n["path"] for n in nodes if n.get("type") == "file")


def _config(
    tmp_path: Path,
    repository: str,
    sync: ResticSyncConfig = _SYNC,
    *,
    snapshots: bool = False,
    subdir: str = _SUBDIR,
    credentials: dict[str, str] | None = None,
) -> Config:
    return Config.model_validate(
        {
            "volumes": {
                "v": LocalVolume(slug="v", path=str(tmp_path / "v")),
                "drive": LocalVolume(slug="drive", path=str(tmp_path / "drive")),
            },
            "services": {
                "r": ResticService.model_validate(
                    {
                        "slug": "r",
                        "type": "restic",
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
                    subdir=subdir,
                    snapshots=SnapshotsConfig(engine="hard-link")
                    if snapshots
                    else None,
                ),
                "drive": SyncEndpoint(slug="drive", volume="drive"),
                "restored": SyncEndpoint(
                    slug="restored",
                    volume="v",
                    subdir="restored here",
                ),
            },
            "syncs": {sync.slug: sync},
        },
    )


def _with_cache(tmp_path: Path, cmd: list[str]) -> list[str]:
    """
    Return *cmd* with a cache and remotes of its own, rather than those of the user.

    Backups run in their source, where a shim of mise finds no version of restic
    without the project's configuration.
    """
    return [
        "env",
        f"RESTIC_CACHE_DIR={tmp_path}/cache",
        f"RCLONE_CONFIG={tmp_path}/rclone.conf",
        f"MISE_GLOBAL_CONFIG_FILE={_MISE_CONFIG}",
        *cmd,
    ]


def _run(
    tmp_path: Path,
    repository: str,
    sync: ResticSyncConfig = _SYNC,
    *,
    dry_run: bool = False,
    snapshots: bool = False,
    subdir: str = _SUBDIR,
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
            _with_cache(tmp_path, cmd),
            on_output,
            stop=stop,
            secrets=secrets,
            files=files,
        )

    return transfer(
        sync,
        _config(tmp_path, repository, sync, snapshots=snapshots, subdir=subdir),
        dry_run=dry_run,
        resolved_endpoints={},
        credential_fn=lambda i: SecretStr(_SECRETS[i]),
        run_process=run_process,
    )


def _tree(directory: Path) -> dict[str, str]:
    """Return the content of each file, by its path."""
    return {
        str(path.relative_to(directory)): path.read_text()
        for path in directory.rglob("*")
        if path.is_file()
    }


@pytest.fixture
def restored(tmp_path: Path) -> Path:
    """Return the directory of the sync endpoint to restore to, which has old files."""
    directory = tmp_path / "v" / "restored here"
    (directory / "old").mkdir(parents=True)
    (directory / "old" / "gone").write_text("gone")
    (directory / ".nbkp-dst").write_text("id")
    return directory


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
            _with_cache(tmp_path, cmd),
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
    key: str | None = None,
    seconds: int = 15,
) -> ServiceAnswer:
    secrets = {**_SECRETS, "p": password, "key": key or ""}
    config = _config(
        tmp_path,
        repository,
        credentials=_KEYS if key is not None else None,
    )
    return check_service(
        _SYNC,
        config,
        {},
        credential_fn=lambda i: SecretStr(secrets[i]),
        run=_runner(tmp_path, password),
        timeout_seconds=seconds,
    )


def test_a_backup_can_be_restored(tmp_path: Path, data: Path, repository: str) -> None:
    (data / ".nbkp-src").touch()
    (data / "a b").mkdir()
    (data / "a b" / "letter").write_text("dear")

    result = _run(tmp_path, repository)

    assert result.returncode == 0, result.stdout
    _restic(repository, "restore", "latest", "--target", str(tmp_path / "back"))
    # What is restored starts at the source, and leaves the sentinels out.
    [letter] = [p for p in (tmp_path / "back").rglob("*") if p.is_file()]
    assert letter.read_text() == "dear"
    assert letter.parent.name == "a b"


@pytest.fixture
def twice_backed_up(tmp_path: Path, data: Path, repository: str) -> Path:
    """Return the base of a repository with two snapshots, then newer ones of others."""
    (data / "deep").mkdir()
    for content in ("1", "2"):
        for name in ("top", "x.tmp", "deep/top", "deep/kept"):
            (data / name).write_text(content)
        assert _run(tmp_path, repository).returncode == 0
    (data / "top").write_text("other")
    other = _SYNC.model_copy(update={"slug": "other"})
    assert _run(tmp_path, repository, other).returncode == 0
    _restic(repository, "backup", str(data))
    return tmp_path


def test_a_restore_makes_the_destination_match_the_last_snapshot_of_the_sync(
    twice_backed_up: Path,
    repository: str,
    restored: Path,
) -> None:
    result = _run(twice_backed_up, repository, _RESTORE)

    assert result.returncode == 0, result.stdout
    assert _tree(restored) == {
        ".nbkp-dst": "id",
        "top": "2",
        "x.tmp": "2",
        "deep/top": "2",
        "deep/kept": "2",
    }
    assert not (restored / "old").exists()


@pytest.mark.parametrize(
    ("fields", "names"),
    [
        ({"source_subdir": "deep"}, {"top", "kept"}),
        ({"exclude": ["/top", "*.tmp"]}, {"deep/top", "deep/kept"}),
        ({"exclude": ["top", "!/deep/top"]}, {"x.tmp", "deep/top", "deep/kept"}),
        ({"source_subdir": "deep", "exclude": ["/top"]}, {"kept"}),
    ],
)
def test_a_part_of_a_snapshot_is_restored(
    twice_backed_up: Path,
    repository: str,
    restored: Path,
    fields: dict[str, object],
    names: set[str],
) -> None:
    sync = _RESTORE.model_copy(update=fields)
    result = _run(twice_backed_up, repository, sync)

    assert result.returncode == 0, result.stdout
    assert {*_tree(restored)} == {".nbkp-dst", *names}


@pytest.mark.parametrize("fields", [{"snapshots_of": "typo"}, {"source_subdir": "no"}])
def test_a_restore_of_what_is_not_there_deletes_nothing(
    twice_backed_up: Path,
    repository: str,
    restored: Path,
    fields: dict[str, object],
) -> None:
    before = _tree(restored)

    result = _run(twice_backed_up, repository, _RESTORE.model_copy(update=fields))

    assert result.returncode != 0
    assert _tree(restored) == before


def test_a_dry_run_of_a_restore_changes_nothing(
    twice_backed_up: Path,
    repository: str,
    restored: Path,
) -> None:
    before = _tree(restored), sorted(Path(repository).rglob("*"))

    result = _run(twice_backed_up, repository, _RESTORE, dry_run=True)

    assert result.returncode == 0, result.stdout
    assert (_tree(restored), sorted(Path(repository).rglob("*"))) == before
    assert "deleted 2 files/dirs" in result.stdout


def test_a_restore_does_not_create_its_destination(
    twice_backed_up: Path,
    repository: str,
) -> None:
    """It is missing when its drive is."""
    assert _run(twice_backed_up, repository, _RESTORE).returncode != 0
    assert not (twice_backed_up / "v" / "restored here").exists()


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
    """Of a symlink, restic would back up nothing, and succeed."""
    for number in ("1", "2"):
        snapshot = data / "snapshots" / number
        snapshot.mkdir(parents=True)
        # As a file of a hard-link snapshot, or of a clone: same size and time.
        (snapshot / "a").write_text("same")
        os.utime(snapshot / "a", (1_700_000_000, 1_700_000_000))
        (data / "latest").unlink(missing_ok=True)
        (data / "latest").symlink_to(f"snapshots/{number}")
        result = _run(tmp_path, repository, snapshots=True)
        assert result.returncode == 0, result.stdout

    assert [Path(p).name for p in _files(repository)] == ["a"]
    # The second run does not take it for a changed file, and read it again.
    assert "1 unmodified" in result.stdout


def test_excludes_start_from_the_source(
    tmp_path: Path,
    data: Path,
    repository: str,
) -> None:
    for name in ("top", "deep/top", "x.tmp", "deep/kept.tmp", "deep/.DS_Store"):
        (data / name).parent.mkdir(exist_ok=True)
        (data / name).touch()

    sync = _SYNC.model_copy(
        update={"exclude": ["/top", "*.tmp", "!/deep/kept.tmp"]},
    )
    result = _run(tmp_path, repository, sync)

    assert result.returncode == 0, result.stdout
    assert [Path(p).name for p in _files(repository)] == ["kept.tmp", "top"]


def test_excludes_ignore_the_parents_of_the_source(
    tmp_path: Path,
    data: Path,
    repository: str,
) -> None:
    """In-place snapshots are in .nbkp-snapshots, and every sync leaves .nbkp-* out."""
    snapshot = data / ".nbkp-snapshots" / "snapshots" / "1"
    for name in ("a", "deep/b", ".nbkp-src", "deep/.nbkp-dst", "deep/v/c"):
        (snapshot / name).parent.mkdir(parents=True, exist_ok=True)
        (snapshot / name).touch()
    (data / ".nbkp-snapshots" / "latest").symlink_to("snapshots/1")

    # The volume is called v too.
    sync = _SYNC.model_copy(update={"exclude": ["v"]})
    result = _run(
        tmp_path,
        repository,
        sync,
        snapshots=True,
        subdir=f"{_SUBDIR}/.nbkp-snapshots",
    )

    assert result.returncode == 0, result.stdout
    assert [Path(p).name for p in _files(repository)] == ["a", "b"]


def test_several_syncs_share_a_repository(
    tmp_path: Path,
    data: Path,
    repository: str,
) -> None:
    """Each deletes its own older snapshots, and no other."""
    rules = {"retention_rules": ResticRetentionConfig(last=1)}
    for name in ("a", "b"):
        (data / name).touch()
        for slug in ("s", "t"):
            sync = _SYNC.model_copy(update={"slug": slug, **rules})
            assert _run(tmp_path, repository, sync).returncode == 0

    assert sorted(_tags(repository)) == [["nbkp:s"], ["nbkp:t"]]


def test_old_snapshots_are_forgotten(
    tmp_path: Path,
    data: Path,
    repository: str,
) -> None:
    """Those of this sync only: the repository may have others."""
    (data / "a").touch()
    _restic(repository, "backup", str(data), "--tag", "by-hand")
    sync = _SYNC.model_copy(
        update={"retention_rules": ResticRetentionConfig(last=1)},
    )
    for content in "12":
        (data / "a").write_text(content)
        result = _run(tmp_path, repository, sync)
        assert result.returncode == 0, result.stdout

    assert _tags(repository) == [["by-hand"], ["nbkp:s"]]


def test_a_dry_run_changes_nothing(
    tmp_path: Path,
    data: Path,
    repository: str,
) -> None:
    (data / "a").write_text("1")
    sync = _SYNC.model_copy(
        update={"retention_rules": ResticRetentionConfig(last=1)},
    )
    assert _run(tmp_path, repository, sync).returncode == 0
    before = sorted(Path(repository).rglob("*"))

    (data / "a").write_text("2")
    result = _run(tmp_path, repository, sync, dry_run=True)

    assert result.returncode == 0, result.stdout
    assert sorted(Path(repository).rglob("*")) == before


@pytest.mark.parametrize("exists", [True, False])
def test_an_empty_or_missing_source_replaces_nothing(
    tmp_path: Path,
    data: Path,
    repository: str,
    *,
    exists: bool,
) -> None:
    """It is rather a drive that failed than a wish to keep nothing."""
    (data / "a").touch()
    sync = _SYNC.model_copy(update={"retention_rules": ResticRetentionConfig(last=1)})
    assert _run(tmp_path, repository, sync).returncode == 0

    (data / "a").unlink()
    if not exists:
        data.rmdir()
    result = _run(tmp_path, repository, sync)

    assert result.returncode != 0
    assert [Path(p).name for p in _files(repository)] == ["a"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read every file")
def test_a_file_that_cannot_be_read_keeps_the_older_snapshots(
    tmp_path: Path,
    data: Path,
    repository: str,
) -> None:
    for name in ("a", "b"):
        (data / name).write_text(name)
    sync = _SYNC.model_copy(update={"retention_rules": ResticRetentionConfig(last=1)})
    assert _run(tmp_path, repository, sync).returncode == 0

    (data / "b").write_text("changed")
    (data / "b").chmod(0)
    result = _run(tmp_path, repository, sync)

    assert result.returncode == 3
    assert len(_tags(repository)) == 2


def test_the_lock_of_a_killed_run_is_removed(
    tmp_path: Path,
    data: Path,
    repository: str,
) -> None:
    (data / "a").touch()
    killed = subprocess.Popen(
        ["restic", "--no-cache", "--repo", repository, "backup", "--stdin"],
        env={**os.environ, "RESTIC_PASSWORD": _PASSWORD},
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
    )
    locks = Path(repository) / "locks"
    deadline = time.monotonic() + 20
    # Its name has -tmp- until it is complete: killed then, restic leaves no lock.
    while not [lock for lock in locks.iterdir() if "-tmp-" not in lock.name]:
        assert time.monotonic() < deadline
        time.sleep(0.05)
    killed.kill()
    killed.communicate()
    assert list(locks.iterdir())

    sync = _SYNC.model_copy(update={"retention_rules": ResticRetentionConfig(last=1)})
    # Pruning needs the repository for itself.
    result = _run(tmp_path, repository, sync)

    assert result.returncode == 0, result.stdout
    assert not list(locks.iterdir())


def test_a_repository_that_opens_has_its_id(tmp_path: Path, repository: str) -> None:
    answer = _check(tmp_path, repository)
    assert answer.state is ServiceState.READY
    assert answer.repository_id == _id_of(repository)


def test_a_wrong_password_is_refused(tmp_path: Path, repository: str) -> None:
    answer = _check(tmp_path, repository, "hunter2")
    assert answer.refusal is RefusalKind.WRONG_PASSWORD
    assert "hunter2" not in (answer.detail or "")


def test_a_missing_repository_is_not_created(tmp_path: Path) -> None:
    """Its address may be wrong, and its older snapshots somewhere else."""
    missing = tmp_path / "drive" / "repository"
    answer = _check(tmp_path, str(missing))
    assert answer.refusal is RefusalKind.REPOSITORY_MISSING
    assert not missing.exists()


def test_a_repository_on_a_remote_of_rclone(
    tmp_path: Path,
    data: Path,
    storage: Storage,
) -> None:
    """How restic reaches a storage it does not know, such as kDrive."""
    (data / "a").touch()
    repository = (
        f"rclone:{storage.address(str(tmp_path / 'through-rclone'), inline=True)}"
    )
    assert _check(tmp_path, repository).refusal is RefusalKind.REPOSITORY_MISSING
    _restic(repository, "init")

    result = _run(tmp_path, repository)

    assert result.returncode == 0, result.stdout
    assert _check(tmp_path, repository).repository_id == _id_of(repository)
    assert len(_files(repository)) == 1


@pytest.mark.parametrize(
    ("folder", "state"),
    [
        ("/mnt/usb", ServiceState.LOCAL_FOLDER),
        # restic is then asked, and finds nothing there.
        (":memory:", ServiceState.REFUSED),
    ],
)
def test_a_remote_of_rclone_that_is_a_local_folder_is_found(
    tmp_path: Path,
    folder: str,
    state: ServiceState,
) -> None:
    (tmp_path / "rclone.conf").write_text(f"[drive]\ntype = alias\nremote = {folder}\n")
    answer = engines.check_service(
        _SYNC,
        _config(tmp_path, "rclone:drive:docs"),
        {},
        credential_fn=lambda i: SecretStr(_SECRETS[i]),
        run=_runner(tmp_path),
    )
    assert answer.state is state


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


def test_a_bucket_answers(tmp_path: Path, s3: str) -> None:
    answer = _check(tmp_path, s3, key="ksecret")
    assert answer.refusal is RefusalKind.REPOSITORY_MISSING


def test_wrong_keys_of_a_bucket_are_refused(tmp_path: Path, s3: str) -> None:
    answer = _check(tmp_path, s3, key="wrong", seconds=3)
    assert answer.state is ServiceState.REFUSED
    assert "signature" in (answer.detail or "")


def test_a_server_that_does_not_answer_is_absent(tmp_path: Path) -> None:
    repository = f"s3:http://127.0.0.1:{_free_port()}/bucket/docs"
    answer = _check(tmp_path, repository, key="k", seconds=3)
    assert answer.state is ServiceState.NO_ANSWER
