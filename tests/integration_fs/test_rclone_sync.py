"""Integration tests: rclone syncs with the real rclone, on local directories."""

import os
import re
import shlex
import shutil
import socket
import subprocess
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from functools import partial
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from typing import override
from urllib.parse import urlsplit

import pytest
from pydantic import SecretStr

from nbkp.config import (
    Config,
    LocalVolume,
    RcloneService,
    RcloneSyncConfig,
    RemoteVolume,
    SnapshotsConfig,
    SshEndpoint,
    SyncEndpoint,
    SyncSlug,
    Volume,
)
from nbkp.credentials import no_credential_fn
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.syncengine.process import (
    NO_FILES,
    NO_SECRETS,
    Secrets,
    SentFiles,
    StopMethod,
    run_local_process,
)
from nbkp.syncengine.rclone.check import check_folder, check_service, mark_folder
from nbkp.syncengine.rclone.engine import describe_transfer, transfer
from nbkp.syncengine.rclone.filters import FilterRules, find_common_file
from nbkp.syncengine.rclone.mega import HEALTH_CHECK_FOLDER, MegaReachability
from nbkp.syncengine.service import RefusalKind, ServiceAnswer, ServiceState
from tests.rclone_config import (
    FOLDER_ID,
    PASSWORD,
    Storage,
    encrypt,
    mark,
    obscure,
    sentinel_of,
    serving_folder,
    write_config,
)

_EXPORT = RcloneSyncConfig(
    slug="s",
    destination="cloud",
    source="data",
    path="bucket/a b",
)
_IMPORT = RcloneSyncConfig(
    slug="s",
    source="cloud",
    destination="data",
    path="bucket/a b",
)


@pytest.fixture
def cloud(tmp_path: Path, storage: Storage) -> Path:
    """Return the folder on the service that the syncs use, not made yet."""
    write_config(tmp_path / "rclone.conf", str(tmp_path / "cloud"), storage)
    return tmp_path / "cloud" / "bucket" / "a b"


@pytest.fixture
def data(tmp_path: Path) -> Path:
    """Return the directory of the sync endpoint."""
    path = tmp_path / "v" / "data dir"
    path.mkdir(parents=True)
    return path


def _config(
    tmp_path: Path,
    sync: RcloneSyncConfig,
    *,
    password: bool = True,
    snapshots: bool = False,
    subdir: str | None = "data dir",
    config_file: str | None = None,
) -> Config:
    return Config(
        volumes={"v": LocalVolume(slug="v", path=str(tmp_path / "v"))},
        services={
            "cloud": RcloneService(
                slug="cloud",
                type="rclone",
                remote="cloud",
                credential_id="p" if password else None,
                config_file=config_file,
            ),
        },
        sync_endpoints={
            "data": SyncEndpoint(
                slug="data",
                volume="v",
                subdir=subdir,
                snapshots=SnapshotsConfig(engine="hard-link") if snapshots else None,
            ),
        },
        syncs={sync.slug: sync},
    )


def _with_config(tmp_path: Path, cmd: list[str], **variables: str) -> list[str]:
    environment = {"RCLONE_CONFIG": str(tmp_path / "rclone.conf"), **variables}
    return ["env", *(f"{name}={value}" for name, value in environment.items()), *cmd]


def _run(
    tmp_path: Path,
    sync: RcloneSyncConfig,
    *,
    dry_run: bool = False,
    snapshots: bool = False,
    subdir: str | None = "data dir",
) -> subprocess.CompletedProcess[str]:
    def run_process(
        cmd: list[str],
        on_output: Callable[[str], None] | None,
        *,
        stop: StopMethod,
        secrets: Secrets = NO_SECRETS,
        files: SentFiles = NO_FILES,
    ) -> subprocess.CompletedProcess[str]:
        assert PASSWORD not in " ".join(cmd)
        return run_local_process(
            _with_config(tmp_path, cmd),
            on_output,
            stop=stop,
            secrets=secrets,
            files=files,
        )

    return transfer(
        sync,
        _config(tmp_path, sync, snapshots=snapshots, subdir=subdir),
        dry_run=dry_run,
        resolved_endpoints={},
        credential_fn=lambda _: SecretStr(PASSWORD),
        run_process=run_process,
    )


def _tree(directory: Path) -> list[str]:
    return sorted(str(p.relative_to(directory)) for p in directory.rglob("*"))


def test_an_export_makes_the_service_match(
    tmp_path: Path,
    cloud: Path,
    data: Path,
) -> None:
    (data / ".nbkp-src").touch()
    (data / "kept").write_text("1")
    (data / "gone").write_text("2")
    first = _run(tmp_path, _EXPORT)
    assert first.returncode == 0, first.stdout
    assert _tree(cloud) == ["gone", "kept"]

    (data / "gone").unlink()
    second = _run(tmp_path, _EXPORT)

    assert second.returncode == 0, second.stdout
    assert _tree(cloud) == ["kept"]


def test_an_export_reads_the_latest_snapshot(
    tmp_path: Path,
    cloud: Path,
    data: Path,
) -> None:
    """``latest`` is a symlink, which rclone does not take for a directory."""
    snapshot = data / "snapshots" / "1"
    snapshot.mkdir(parents=True)
    (snapshot / "a").touch()
    (data / "latest").symlink_to("snapshots/1")

    result = _run(tmp_path, _EXPORT, snapshots=True)

    assert result.returncode == 0, result.stdout
    assert _tree(cloud) == ["a"]


_EXPORT_SUBDIR = _EXPORT.model_copy(update={"source_subdir": "albums/20 24"})


@pytest.mark.parametrize("snapshots", [False, True])
def test_an_export_of_a_subdir_leaves_its_path_out(
    tmp_path: Path,
    cloud: Path,
    data: Path,
    *,
    snapshots: bool,
) -> None:
    root = data / "snapshots" / "1" if snapshots else data
    (root / "albums" / "20 24" / "a").mkdir(parents=True)
    (root / "albums" / "20 24" / "a" / "photo").touch()
    (root / "albums" / "beside").touch()
    if snapshots:
        (data / "latest").symlink_to("snapshots/1")

    # The filters start from the subdir too.
    sync = _EXPORT_SUBDIR.model_copy(update={"filters": ["+ /a/**", "- **"]})
    result = _run(tmp_path, sync, snapshots=snapshots)

    assert result.returncode == 0, result.stdout
    assert _tree(cloud) == ["a", "a/photo"]


def test_an_export_of_a_missing_subdir_deletes_nothing(
    tmp_path: Path,
    cloud: Path,
    data: Path,
) -> None:
    cloud.mkdir(parents=True)
    (cloud / "precious").touch()
    (data / "beside").touch()

    result = _run(tmp_path, _EXPORT_SUBDIR)

    assert result.returncode != 0
    assert "albums/20 24" in result.stdout
    assert _tree(cloud) == ["precious"]


def test_the_description_names_the_subdir(tmp_path: Path) -> None:
    config = _config(tmp_path, _EXPORT_SUBDIR)
    lines = describe_transfer(_EXPORT_SUBDIR, config, resolved_endpoints={})
    assert lines[0].endswith(f"match {tmp_path}/v/data dir/albums/20 24 with rclone")


def test_an_import_makes_the_destination_match(
    tmp_path: Path,
    cloud: Path,
    data: Path,
) -> None:
    cloud.mkdir(parents=True)
    (cloud / "a").touch()
    (data / ".nbkp-dst").touch()
    (data / "old").touch()

    result = _run(tmp_path, _IMPORT)

    assert result.returncode == 0, result.stdout
    assert _tree(data) == [".nbkp-dst", "a"]


@pytest.fixture
def web_cloud(tmp_path: Path) -> Iterator[Path]:
    """Serve a folder over WebDAV, as storage that knows no symlink does."""
    folder = tmp_path / "web"
    folder.mkdir()
    with serving_folder("webdav", folder) as url:
        (tmp_path / "rclone.conf").write_text(
            f"[cloud]\ntype = webdav\nurl = {url}\n",
        )
        yield folder


def test_a_symlink_comes_back_from_storage_that_has_none(
    tmp_path: Path,
    web_cloud: Path,
    data: Path,
) -> None:
    """By default rclone would leave it out, and succeed."""
    (data / "a").write_text("1")
    (data / "link").symlink_to("a")

    exported = _run(tmp_path, _EXPORT)
    assert exported.returncode == 0, exported.stdout
    assert _tree(web_cloud / "bucket" / "a b") == ["a", "link.rclonelink"]

    (data / "link").unlink()
    imported = _run(tmp_path, _IMPORT)

    assert imported.returncode == 0, imported.stdout
    assert (data / "link").readlink() == Path("a")


@pytest.mark.parametrize("sync", [_EXPORT_SUBDIR, _IMPORT])
def test_an_empty_source_is_matched_like_any_other(
    tmp_path: Path,
    cloud: Path,
    data: Path,
    sync: RcloneSyncConfig,
) -> None:
    """A sentinel tells that a source is the right one, and not what is in it."""
    exported = data / "albums" / "20 24"
    source, destination = (cloud, data) if sync is _IMPORT else (exported, cloud)
    for folder in (source, destination):
        folder.mkdir(parents=True, exist_ok=True)
    for name in (".nbkp-dst", "old"):
        (destination / name).touch()

    result = _run(tmp_path, sync)

    assert result.returncode == 0, result.stdout
    assert _tree(destination) == [".nbkp-dst"]


def test_a_dry_run_changes_nothing(tmp_path: Path, cloud: Path, data: Path) -> None:
    (data / "a").touch()
    result = _run(tmp_path, _EXPORT, dry_run=True)
    assert result.returncode == 0, result.stdout
    assert "a: Skipped" in result.stdout
    assert not cloud.exists()


def test_filters_and_options_reach_rclone(
    tmp_path: Path,
    cloud: Path,
    data: Path,
) -> None:
    for name in ("a.tmp", "keep.tmp", "b"):
        (data / name).write_text("text")
    (data / "link").symlink_to("b")
    sync = _EXPORT.model_copy(
        update={
            "filters": ["+ keep.*", "- *.tmp", "+ .nbkp-*"],
            "options": ["--copy-links"],
        },
    )
    (data / ".nbkp-src").touch()

    result = _run(tmp_path, sync)

    assert result.returncode == 0, result.stdout
    assert _tree(cloud) == ["b", "keep.tmp", "link"]


@pytest.mark.parametrize("sync", [_EXPORT, _IMPORT])
def test_system_files_of_a_whole_volume_stay_where_they_are(
    tmp_path: Path,
    cloud: Path,
    data: Path,
    sync: RcloneSyncConfig,
) -> None:
    volume = data.parent
    for side in (volume, cloud):
        (side / "photos").mkdir(parents=True, exist_ok=True)
        (side / "photos" / "a").touch()
        (side / ".Trashes").mkdir()
        (side / ".Trashes" / side.name).touch()
        (side / "photos" / ".DS_Store").write_text(side.name)

    result = _run(tmp_path, sync, subdir=None)

    assert result.returncode == 0, result.stdout
    assert _tree(volume / ".Trashes") == [volume.name]
    assert _tree(cloud / ".Trashes") == [cloud.name]
    for side in (volume, cloud):
        assert (side / "photos" / ".DS_Store").read_text() == side.name


def _run_with_config(tmp_path: Path, **variables: str) -> VolumeCommandRunner:
    def run(
        cmd: list[str],
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        stdin: str | None = None,
        idempotent: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        assert PASSWORD not in " ".join(cmd)
        return run_on_volume(
            _with_config(tmp_path, cmd, **variables),
            volume,
            resolved_endpoints,
            stdin=stdin,
            idempotent=idempotent,
        )

    return run


def _check(
    tmp_path: Path,
    sync: RcloneSyncConfig,
    password: str | None = PASSWORD,
    mega: MegaReachability | None = None,
    **variables: str,
) -> ServiceAnswer:
    return check_service(
        sync,
        _config(tmp_path, sync, password=password is not None),
        {},
        credential_fn=lambda _: SecretStr(password or ""),
        run=_run_with_config(tmp_path, **variables),
        mega=mega,
    )


@pytest.mark.parametrize("config_file", ["~/nbkp's.conf", "{home}/nbkp's.conf"])
def test_a_configuration_of_its_own_is_used(
    tmp_path: Path,
    data: Path,
    config_file: str,
    storage: Storage,
) -> None:
    """Even when the environment names another one."""
    home = tmp_path / "home"
    home.mkdir()
    write_config(home / "nbkp's.conf", str(tmp_path / "own"), storage)
    write_config(tmp_path / "rclone.conf", str(tmp_path / "other"), storage)
    used = tmp_path / "own"
    mark(used / "bucket" / "a b")
    (data / "a").touch()
    config = _config(tmp_path, _EXPORT, config_file=config_file.format(home=home))
    # A version manager's rclone needs the real home directory to find itself.
    program = tmp_path / "bin" / "rclone"
    program.parent.mkdir()
    program.write_text(
        f"#!/bin/sh\nHOME={shlex.quote(str(Path.home()))}"
        f' exec {shutil.which("rclone")} "$@"\n',
    )
    program.chmod(0o755)
    variables = [
        f"HOME={home}",
        f"RCLONE_CONFIG={tmp_path / 'rclone.conf'}",
        f"PATH={program.parent}:{os.environ['PATH']}",
    ]

    def on_volume(
        cmd: list[str],
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        stdin: str | None = None,
        idempotent: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        return run_on_volume(
            ["env", *variables, *cmd],
            volume,
            resolved_endpoints,
            stdin=stdin,
            idempotent=idempotent,
        )

    def run_process(
        cmd: list[str],
        on_output: Callable[[str], None] | None,
        *,
        stop: StopMethod,
        secrets: Secrets = NO_SECRETS,
        files: SentFiles = NO_FILES,
    ) -> subprocess.CompletedProcess[str]:
        return run_local_process(
            ["env", *variables, *cmd],
            on_output,
            stop=stop,
            secrets=secrets,
            files=files,
        )

    def credential_fn(_: str) -> SecretStr:
        return SecretStr(PASSWORD)

    assert check_service(
        _EXPORT,
        config,
        {},
        credential_fn=credential_fn,
        run=on_volume,
    ) == ServiceAnswer(sentinel=sentinel_of())
    result = transfer(
        _EXPORT,
        config,
        resolved_endpoints={},
        credential_fn=credential_fn,
        run_process=run_process,
    )
    assert result.returncode == 0, result.stdout
    assert (used / "bucket" / "a b" / "a").exists()


_READY = ServiceAnswer(sentinel=sentinel_of())


@pytest.mark.parametrize("exists", [True, False])
def test_a_folder_without_a_sentinel_has_no_id(
    tmp_path: Path,
    cloud: Path,
    *,
    exists: bool,
) -> None:
    (cloud if exists else tmp_path / "cloud").mkdir(parents=True)
    assert _check(tmp_path, _EXPORT) == ServiceAnswer(sentinel="")


@pytest.mark.parametrize("content", ["", "photos", "version: 1\nsync: s\n"])
def test_what_a_sentinel_says_is_left_to_the_caller(
    tmp_path: Path,
    cloud: Path,
    content: str,
) -> None:
    cloud.mkdir(parents=True)
    (cloud / ".nbkp-dst").write_text(content)
    assert _check(tmp_path, _EXPORT) == ServiceAnswer(sentinel=content)


@pytest.mark.parametrize(
    ("sync", "other"),
    [(_EXPORT, ".nbkp-src"), (_IMPORT, ".nbkp-dst")],
)
def test_the_sentinel_of_the_other_direction_is_told_apart(
    tmp_path: Path,
    cloud: Path,
    sync: RcloneSyncConfig,
    other: str,
) -> None:
    mark(cloud, other)
    check = check_folder(
        sync,
        _config(tmp_path, sync),
        {},
        credential_fn=lambda _: SecretStr(PASSWORD),
        run=_run_with_config(tmp_path),
    )
    assert check.answer == ServiceAnswer(sentinel="")
    assert check.other_sentinel == sentinel_of()


def _mark(tmp_path: Path, sync: RcloneSyncConfig = _EXPORT) -> ServiceAnswer:
    return mark_folder(
        sync,
        _config(tmp_path, sync, password=False),
        {},
        folder_id=FOLDER_ID,
        credential_fn=no_credential_fn,
        run=_run_with_config(tmp_path),
    )


@pytest.mark.parametrize(
    ("sync", "name"),
    [(_EXPORT, ".nbkp-dst"), (_IMPORT, ".nbkp-src")],
)
@pytest.mark.parametrize("before", [None, "version: 2\nsyncs: [s]\n"])
def test_a_folder_gets_its_id(
    tmp_path: Path,
    storage: Storage,
    sync: RcloneSyncConfig,
    name: str,
    before: str | None,
) -> None:
    write_config(
        tmp_path / "rclone.conf",
        str(tmp_path / "cloud"),
        storage,
        encrypted=False,
    )
    folder = tmp_path / "cloud" / "bucket" / "a b"
    folder.mkdir(parents=True)
    if before is not None:
        (folder / name).write_text(before)

    assert _mark(tmp_path, sync) == _READY
    assert _check(tmp_path, sync, None) == _READY
    assert _tree(tmp_path / "cloud") == ["bucket", "bucket/a b", f"bucket/a b/{name}"]


@pytest.fixture
def s3_cloud(tmp_path: Path) -> Iterator[Path]:
    """Serve a folder over S3, which gives nothing for a missing file, and no error."""
    folder = tmp_path / "s3"
    (folder / "photos").mkdir(parents=True)
    with serving_folder("s3", folder, "--auth-key", "demokey1,demosecret1") as url:
        (tmp_path / "rclone.conf").write_text(
            "[cloud]\ntype = alias\nremote = s3:photos\n"
            f"[s3]\ntype = s3\nprovider = Rclone\nendpoint = {url}\n"
            "access_key_id = demokey1\nsecret_access_key = demosecret1\n",
        )
        yield folder / "photos"


@pytest.mark.parametrize(
    ("sync", "name"),
    [(_EXPORT, ".nbkp-dst"), (_IMPORT, ".nbkp-src")],
)
def test_a_bucket_gets_its_id(
    tmp_path: Path,
    s3_cloud: Path,
    sync: RcloneSyncConfig,
    name: str,
) -> None:
    """A wrong path is an empty folder there, and no error: only the id tells."""
    assert _check(tmp_path, sync, None) == ServiceAnswer(sentinel="")

    assert _mark(tmp_path, sync) == _READY
    assert _tree(s3_cloud)[-1] == f"bucket/a b/{name}"

    (s3_cloud / "bucket" / "a b" / name).write_text("")
    assert _check(tmp_path, sync, None) == ServiceAnswer(sentinel="")


def _crypt_config(tmp_path: Path, password: str, storage: Storage) -> None:
    folder = storage.address(str(tmp_path / "encrypted"))
    (tmp_path / "rclone.conf").write_text(
        f"[cloud]\ntype = crypt\nremote = {folder}\n"
        f"password = {obscure(password)}\n{storage.section}",
    )


def test_names_encrypted_with_another_password_are_told(
    tmp_path: Path,
    storage: Storage,
) -> None:
    """Rclone lists the folder as empty, and a sync would fill it a second time."""
    (tmp_path / "encrypted").mkdir()
    sync = _EXPORT.model_copy(update={"path": ""})
    _crypt_config(tmp_path, "first", storage)
    assert _mark(tmp_path, sync) == _READY

    _crypt_config(tmp_path, "second", storage)
    check = check_folder(
        sync,
        _config(tmp_path, sync, password=False),
        {},
        credential_fn=None,
        run=_run_with_config(tmp_path),
    )

    assert check.answer == ServiceAnswer(sentinel="")
    assert check.names == ()
    assert check.hides_names


def test_the_sentinel_survives_its_sync(
    tmp_path: Path,
    cloud: Path,
    data: Path,
) -> None:
    mark(cloud)
    (data / "a").touch()

    result = _run(tmp_path, _EXPORT)

    assert result.returncode == 0, result.stdout
    assert _tree(cloud) == [".nbkp-dst", "a"]


def test_two_syncs_share_a_folder_and_leave_the_files_of_the_other(
    tmp_path: Path,
    cloud: Path,
    data: Path,
) -> None:
    photos = _EXPORT.model_copy(update={"filters": ["- /albums/**"]})
    albums = _EXPORT.model_copy(
        update={"slug": SyncSlug("albums"), "filters": ["+ /albums/**", "- **"]},
    )
    (data / "albums").mkdir()
    for name in ("a.jpg", "albums/b.json"):
        (data / name).touch()
    for name in ("old.jpg", "albums/old.json"):
        (cloud / name).parent.mkdir(parents=True, exist_ok=True)
        (cloud / name).touch()
    mark(cloud)

    assert _run(tmp_path, photos).returncode == 0
    assert _tree(cloud) == [".nbkp-dst", "a.jpg", "albums", "albums/old.json"]

    assert _run(tmp_path, albums).returncode == 0
    assert _tree(cloud) == [".nbkp-dst", "a.jpg", "albums", "albums/b.json"]


_NAMES = (
    *("a", "B.jpg", "c.JPG", ".c", "é", "d/a", "d/B.jpg", "d/.e/f", "d/e/a"),
    *("x y", "[z]", "d.e/a"),
)


@pytest.mark.parametrize("ignores_case", [False, True])
@pytest.mark.parametrize(
    "rules",
    [
        ("- *.jpg",),
        ("+ *.{jpg,c}", "- *"),
        ("- /d/",),
        ("- d/", "+ a", "- *"),
        ("+ /d/**/a", "- **"),
        ("+ /d/*", "- *"),
        ("- .*", "- .*/**"),
        ("+ [a-c]*", "+ ?", "- **"),
        ("- {d,x*}{/**,}", "+ **"),
        ("+ \\[z\\]", "+ d.e/**", "- *"),
        ("- é", "- d?e/**"),
    ],
)
def test_filters_are_read_as_rclone_does(
    tmp_path: Path,
    rules: tuple[str, ...],
    *,
    ignores_case: bool,
) -> None:
    """Else two syncs in one folder could be called separate when they are not."""
    for name in _NAMES:
        (path := tmp_path / "files" / name).parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    listed = subprocess.run(
        [
            *("rclone", "lsf", "-R", "--files-only", "--config", "/dev/null"),
            *(f"--filter={rule}" for rule in rules),
            *(["--ignore-case"] if ignores_case else []),
            str(tmp_path / "files"),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    filters = FilterRules(rules, ignores_case)
    assert sorted(name for name in _NAMES if _lets_through(filters, name)) == sorted(
        listed.stdout.splitlines(),
    )


def _lets_through(filters: FilterRules, name: str) -> bool:
    pattern = re.sub(r"([][{}*?])", r"\\\1", name)
    only = FilterRules((f"+ /{pattern}", "- **"))
    return find_common_file(filters, only) == (name, name)


def test_an_import_needs_its_folder(
    tmp_path: Path,
    cloud: Path,
) -> None:
    (tmp_path / "cloud").mkdir()
    assert _check(tmp_path, _IMPORT) == ServiceAnswer(
        ServiceState.REFUSED,
        "Failed to lsf with 2 errors: last error was: error in ListJSON:"
        " directory not found",
    )
    cloud.mkdir(parents=True)
    assert _check(tmp_path, _IMPORT) == ServiceAnswer(sentinel="")


@pytest.mark.usefixtures("cloud")
@pytest.mark.parametrize("path", ["", "bucket/a b"])
@pytest.mark.parametrize("sync", [_EXPORT, _IMPORT])
def test_a_remote_whose_own_folder_is_missing_is_a_refusal(
    tmp_path: Path,
    sync: RcloneSyncConfig,
    path: str,
) -> None:
    """It more likely moved: an export would start over in a new one."""
    name = ".nbkp-dst" if sync is _EXPORT else ".nbkp-src"
    sync = sync.model_copy(update={"path": path})
    answer = _check(tmp_path, sync)
    assert answer.state is ServiceState.REFUSED
    assert answer.refusal is RefusalKind.REMOTE_FOLDER_MISSING

    mark(tmp_path / "cloud" / path, name)
    assert _check(tmp_path, sync) == _READY


@pytest.mark.usefixtures("cloud")
@pytest.mark.parametrize(
    ("sync", "password", "detail"),
    [
        (_EXPORT, "wrong", "unable to decrypt configuration"),
        (_EXPORT, None, "not allowed to ask for password"),
    ],
)
def test_a_configuration_that_does_not_open_is_a_refusal(
    tmp_path: Path,
    sync: RcloneSyncConfig,
    password: str | None,
    detail: str,
) -> None:
    answer = _check(tmp_path, sync, password)
    assert answer.state is ServiceState.REFUSED
    assert detail in answer.detail


def test_a_password_for_a_configuration_in_clear_is_a_refusal(
    tmp_path: Path,
    storage: Storage,
) -> None:
    """By itself rclone ignores the password, and the user would never know."""
    write_config(tmp_path / "rclone.conf", str(tmp_path), storage, encrypted=False)
    mark(tmp_path / "bucket" / "a b")
    answer = _check(tmp_path, _EXPORT)
    assert answer.state is ServiceState.REFUSED
    assert "is not encrypted" in answer.detail
    assert _check(tmp_path, _EXPORT, None) == _READY


@pytest.mark.parametrize(
    ("settings", "folder"),
    [
        ("type = local", "cloud:bucket/a b"),
        ("type = alias\nremote = /mnt/usb/my docs", "/mnt/usb/my docs"),
        ("type = alias\nremote = docs", "docs"),
        ("type = alias\nremote = :local:/mnt/usb", ":local:/mnt/usb"),
        ("type = alias\nremote = my disk:/mnt/usb", "my disk:/mnt/usb"),
        ("type = crypt\nremote = between:secret", "/mnt/usb"),
        ("type = union\nupstreams = bucket:a /mnt/usb:ro", "/mnt/usb:ro"),
        (
            'type = combine\nupstreams = "a b=bucket:c d" "e=/mnt/usb/my docs"',
            "/mnt/usb/my docs",
        ),
        ("type = alias\nremote = bucket:/mnt/usb", None),
        ("type = alias\nremote = bucket,no_check_bucket=true:b", None),
        ("type = alias\nremote = :memory:b", None),
        ("type = combine\nupstreams = a=bucket:b c=bucket:d", None),
        ("type = alias\nremote = cloud:", None),
    ],
)
def test_a_remote_that_is_a_local_folder_is_found(
    tmp_path: Path,
    settings: str,
    folder: str | None,
) -> None:
    """Whatever stands between, as it hides which volume the sync depends on."""
    (tmp_path / "rclone.conf").write_text(
        f"[cloud]\n{settings}\n"
        "[between]\ntype = alias\nremote = /mnt/usb\n"
        "[my disk]\ntype = local\n"
        "[bucket]\ntype = memory\n",
    )
    answer = _check(tmp_path, _EXPORT, None)
    assert (answer.state is ServiceState.LOCAL_FOLDER) is (folder is not None)
    if folder is not None:
        assert answer.detail == folder


def test_a_local_folder_is_not_marked(tmp_path: Path) -> None:
    (tmp_path / "rclone.conf").write_text(
        f"[cloud]\ntype = alias\nremote = {tmp_path / 'cloud'}\n",
    )
    assert _mark(tmp_path).state is ServiceState.LOCAL_FOLDER
    assert not (tmp_path / "cloud").exists()


def test_a_local_folder_in_a_configuration_that_is_sent_is_found(
    tmp_path: Path,
) -> None:
    content = _remote("cloud", type="alias", remote="/mnt/usb")
    answer = _check_sent(tmp_path, content)
    assert answer == ServiceAnswer(ServiceState.LOCAL_FOLDER, "/mnt/usb")


def test_a_remote_that_is_not_set_up_is_a_refusal(tmp_path: Path) -> None:
    (tmp_path / "rclone.conf").touch()
    answer = _check(tmp_path, _EXPORT, None)
    assert answer.state is ServiceState.REFUSED
    assert answer.refusal is RefusalKind.REMOTE_MISSING


@pytest.mark.parametrize("url", ["http://127.0.0.1:1", "http://nowhere.invalid"])
def test_being_offline_is_no_answer(tmp_path: Path, url: str) -> None:
    (tmp_path / "rclone.conf").write_text(f"[cloud]\ntype = webdav\nurl = {url}\n")
    assert _check(tmp_path, _EXPORT, None).state is ServiceState.NO_ANSWER


@pytest.fixture
def mega_remote(tmp_path: Path) -> None:
    """Set up a remote of rclone's own MEGA backend."""
    obscured = obscure("wrong")
    (tmp_path / "rclone.conf").write_text(
        f"[cloud]\ntype = mega\nuser = nobody@example.com\npass = {obscured}\n",
    )


# Keeps every request to MEGA on this computer, where nothing takes it.
_NO_WAY_OUT = "http://127.0.0.1:1"


@pytest.mark.usefixtures("mega_remote")
def test_a_failed_mega_sign_in_is_no_answer_when_offline(tmp_path: Path) -> None:
    """Rclone only says that the JSON ends too soon."""
    answer = _check(tmp_path, _EXPORT, None, HTTPS_PROXY=_NO_WAY_OUT)
    assert answer.state is ServiceState.NO_ANSWER


@contextmanager
def _serving(handler: Callable[..., BaseHTTPRequestHandler]) -> Generator[str]:
    with HTTPServer(("127.0.0.1", 0), handler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        yield f"http://127.0.0.1:{server.server_port}"
        server.shutdown()
        thread.join()


@pytest.fixture
def mega_online() -> Iterator[MegaReachability]:
    """Return a stand-in for MEGA, which answers."""
    with _serving(BaseHTTPRequestHandler) as address:
        yield MegaReachability(f"{address}/cs")


@pytest.mark.usefixtures("mega_remote")
def test_a_failed_mega_sign_in_is_a_refusal_when_online(
    tmp_path: Path,
    mega_online: MegaReachability,
) -> None:
    answer = _check(tmp_path, _EXPORT, None, mega_online, HTTPS_PROXY=_NO_WAY_OUT)
    assert answer.state is ServiceState.REFUSED
    assert "couldn't login" in answer.detail


class _FakeMegacmd(BaseHTTPRequestHandler):
    """
    Answers as MEGAcmd's WebDAV server, which serves ``/handle/photos`` only.

    Each folder below has a sentinel for an export.

    It lists from memory, and hands only what changes a folder over to MEGA. Like the
    real one, it signs its listings alone.
    """

    def __init__(
        self,
        request: socket.socket,
        client_address: tuple[str, int],
        server: HTTPServer,
        *,
        created: set[str] | None = None,
        mega_is_there: bool = True,
        signature: str | None = "MEGAsdk",
    ) -> None:
        self.signature = signature
        self.created = created if created is not None else set[str]()
        self.mega_is_there = mega_is_there
        super().__init__(request, client_address, server)

    @override
    def log_message(self, format: str, *args: object) -> None:
        """Say nothing."""

    def do_PROPFIND(self) -> None:  # noqa: DC04 -- called by its name
        # Asked as a proxy, it gets the whole address.
        path = urlsplit(self.path).path.strip("/")
        match path.split("/"):
            case ["handle", "photos", *folder, ".nbkp-dst"] if folder != ["missing"]:
                self._answer(207, _listing(_file(path)))
            case ["handle", "photos", name] if name in self.created:
                self._answer(207, _listing(_folder(path)))
            case ["handle", "photos"] | ["handle", "photos", "bucket", "a%20b"]:
                file = _file(f"{path}/.nbkp-dst")
                self._answer(207, _listing(_folder(path), file))
            case ["handle", *_]:
                self._answer(404)
            case _:
                self._answer(403)

    def do_GET(self) -> None:  # noqa: DC04 -- called by its name
        self._answer(200, sentinel_of())

    def do_MKCOL(self) -> None:  # noqa: DC04 -- called by its name
        if self.mega_is_there:
            self.created.add(self._name)
        self._answer(201 if self.mega_is_there else 503)

    def do_DELETE(self) -> None:  # noqa: DC04 -- called by its name
        if self.mega_is_there:
            self.created.remove(self._name)
        self._answer(204 if self.mega_is_there else 503)

    @property
    def _name(self) -> str:
        return urlsplit(self.path).path.strip("/").rpartition("/")[2]

    def _answer(self, status: int, body: str = "") -> None:
        self.send_response_only(status)
        if body and self.signature is not None:
            self.send_header("Server", self.signature)
        self.send_header("Content-Type", "application/xml")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body.encode())


def _listing(*entries: str) -> str:
    return (
        f'<?xml version="1.0"?><d:multistatus xmlns:d="DAV:">{"".join(entries)}'
        "</d:multistatus>"
    )


def _folder(path: str) -> str:
    return _entry(f"{path}/", "<d:resourcetype><d:collection/></d:resourcetype>")


def _file(path: str) -> str:
    size = len(sentinel_of())
    return _entry(path, f"<d:getcontentlength>{size}</d:getcontentlength>")


def _entry(path: str, properties: str) -> str:
    return (
        f"<d:response><d:href>/{path}</d:href><d:propstat>"
        "<d:status>HTTP/1.1 200 OK</d:status>"
        f"<d:prop>{properties}</d:prop></d:propstat></d:response>"
    )


@pytest.fixture
def megacmd() -> Iterator[str]:
    """Return the address of a stand-in for MEGAcmd's WebDAV server."""
    with _serving(_FakeMegacmd) as address:
        yield address


_WHOLE_REMOTE = _EXPORT.model_copy(update={"path": ""})


@pytest.mark.parametrize(
    ("folder", "sync", "expected"),
    [
        ("handle/photos", _WHOLE_REMOTE, ServiceState.READY),
        ("handle/photos", _EXPORT, ServiceState.READY),
        ("handle/photos", _IMPORT, ServiceState.READY),
        (
            "handle/photos",
            _IMPORT.model_copy(update={"path": "missing"}),
            RefusalKind.OTHER,
        ),
        (
            "handle/photos",
            _EXPORT.model_copy(update={"path": "missing"}),
            ServiceState.READY,
        ),
        ("handle/renamed", _WHOLE_REMOTE, RefusalKind.REMOTE_FOLDER_MISSING),
        ("handle/renamed", _EXPORT, RefusalKind.REMOTE_FOLDER_MISSING),
        ("handle/renamed", _IMPORT, RefusalKind.REMOTE_FOLDER_MISSING),
        ("unserved/photos", _WHOLE_REMOTE, RefusalKind.OTHER),
    ],
)
def test_megacmd_tells_what_it_serves(
    tmp_path: Path,
    megacmd: str,
    mega_online: MegaReachability,
    *,
    folder: str,
    sync: RcloneSyncConfig,
    expected: ServiceState | RefusalKind,
) -> None:
    (tmp_path / "rclone.conf").write_text(
        f"[cloud]\ntype = webdav\nurl = {megacmd}/{folder}\nvendor = other\n",
    )
    answer = _check(tmp_path, sync, None, mega_online)
    assert (
        answer.refusal if answer.state is ServiceState.REFUSED else answer.state
    ) is expected


@pytest.mark.parametrize(
    ("signature", "state"),
    [
        ("MEGAsdk", ServiceState.NO_ANSWER),
        # Any other server that holds what it lists.
        (None, ServiceState.READY),
        ("nginx", ServiceState.READY),
    ],
)
@pytest.mark.parametrize("sync", [_WHOLE_REMOTE, _EXPORT])
def test_a_gateway_that_answers_without_mega_is_no_answer(
    tmp_path: Path,
    *,
    sync: RcloneSyncConfig,
    signature: str | None,
    state: ServiceState,
) -> None:
    """Offline, MEGAcmd still lists the folders, and only fails to read files."""
    with _serving(partial(_FakeMegacmd, signature=signature)) as address:
        (tmp_path / "rclone.conf").write_text(
            "[cloud]\ntype = alias\nremote = webdav:\n"
            f"[webdav]\ntype = webdav\nurl = {address}/handle/photos\nvendor = other\n",
        )
        answer = _check(
            tmp_path,
            sync,
            None,
            MegaReachability("http://127.0.0.1:1"),
        )
    assert answer.state is state
    assert (answer.refusal is RefusalKind.GATEWAY_CUT_OFF) is (
        state is ServiceState.NO_ANSWER
    )


@pytest.mark.parametrize("mega_is_there", [True, False])
@pytest.mark.parametrize("left_behind", [set[str](), {HEALTH_CHECK_FOLDER}])
def test_a_gateway_on_another_host_is_asked_to_create_a_folder(
    tmp_path: Path,
    *,
    mega_is_there: bool,
    left_behind: set[str],
) -> None:
    """Whether this host reaches MEGA tells nothing: here it does not."""
    created = {*left_behind}
    (tmp_path / "rclone.conf").write_text(
        "[cloud]\ntype = webdav\nvendor = other\n"
        "url = http://nas.invalid/handle/photos\n",
    )

    megacmd = partial(_FakeMegacmd, created=created, mega_is_there=mega_is_there)
    with _serving(megacmd) as address:
        answer = _check(
            tmp_path,
            _WHOLE_REMOTE,
            None,
            MegaReachability("http://127.0.0.1:1"),
            HTTP_PROXY=address,
        )

    assert answer.state is (
        ServiceState.READY if mega_is_there else ServiceState.NO_ANSWER
    )
    assert created == (set() if mega_is_there else left_behind)


def _check_sent(
    tmp_path: Path,
    content: str | None,
    password: str = PASSWORD,
) -> ServiceAnswer:
    """Check a service whose configuration is sent, with this machine as the host."""
    here, host = tmp_path / "here", tmp_path / "host"
    here.mkdir()
    host.mkdir()
    if content is not None:
        path = here / "rclone.conf"
        path.write_text(content)
        encrypt(path)
    sync = _EXPORT.model_copy(update={"allow_remote": True})
    config = Config(
        ssh_endpoints={"nas": SshEndpoint(slug="nas", host="nas.invalid")},
        volumes={"v": RemoteVolume(slug="v", ssh_endpoint="nas", path="/v")},
        services={
            "cloud": RcloneService(
                slug="cloud",
                type="rclone",
                remote="cloud",
                credential_id="p",
                config_file=str(here / "rclone.conf"),
                send_config_file=True,
            ),
        },
        sync_endpoints={"data": SyncEndpoint(slug="data", volume="v")},
        syncs={"s": sync},
    )

    def run(
        cmd: list[str],
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        stdin: str | None = None,
        idempotent: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        assert str(here) not in " ".join(cmd)
        return run_on_volume(
            ["env", f"TMPDIR={host}", *cmd],
            LocalVolume(slug=volume.slug, path="/v"),
            resolved_endpoints,
            stdin=stdin,
            idempotent=idempotent,
        )

    answer = check_service(
        sync,
        config,
        {},
        credential_fn=lambda _: SecretStr(password),
        run=run,
    )
    assert list(host.iterdir()) == []
    return answer


def _remote(name: str, **settings: str) -> str:
    return f"[{name}]\n" + "".join(f"{k} = {v}\n" for k, v in settings.items())


def test_a_configuration_that_is_sent_is_used(tmp_path: Path, storage: Storage) -> None:
    mark(tmp_path / "cloud" / "bucket" / "a b")
    content = _remote(
        "cloud",
        type="alias",
        remote=storage.address(str(tmp_path / "cloud")),
    )
    content += storage.section
    # A sign-in that is not there yet cannot be renewed.
    content += _remote("other", type="drive", token="")
    assert _check_sent(tmp_path, content) == _READY


@pytest.mark.parametrize(
    "settings",
    [
        {"type": "drive", "token": '{"access_token":"a","refresh_token":"b"}'},
        {"type": "protondrive", "username": "me"},
        {"type": "iclouddrive", "apple_id": "me"},
        {"type": "internxt", "email": "me"},
        {"type": "pikpak", "user": "me"},
    ],
)
def test_a_configuration_that_renews_a_sign_in_is_not_sent(
    tmp_path: Path,
    settings: dict[str, str],
) -> None:
    """Even for another remote than the one the sync uses, which may lead to it."""
    content = _remote("cloud", type="memory")
    answer = _check_sent(tmp_path, content + _remote("my drive", **settings))
    assert answer == ServiceAnswer(
        ServiceState.FILE_REFUSED,
        "my drive",
        RefusalKind.FILE_RENEWS_SIGN_IN,
    )


def test_a_wrong_password_for_a_sent_configuration_is_refused(tmp_path: Path) -> None:
    answer = _check_sent(tmp_path, _remote("cloud", type="memory"), password="wrong")
    assert answer.state is ServiceState.REFUSED
    assert "password" in answer.detail


def test_a_configuration_to_send_that_is_missing_is_refused(tmp_path: Path) -> None:
    answer = _check_sent(tmp_path, None)
    assert answer.state is ServiceState.FILE_REFUSED
    assert answer.refusal is RefusalKind.FILE_MISSING
