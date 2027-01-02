"""Tests for what `nbkp init` does about the folders on cloud services."""

import json
from pathlib import Path
from uuid import UUID

import pytest
from typer.testing import Result

from nbkp.cli import app
from nbkp.config import (
    CloudFolder,
    Config,
    CredentialProvider,
    LocalVolume,
    RcloneService,
    RcloneSyncConfig,
    ServiceSlug,
    SyncEndpoint,
    SyncSlug,
)
from nbkp.config.testkit import write_config
from nbkp.identity.cloud import FolderLook
from nbkp.identity.folders import FolderInitKind, folder_init_kind
from nbkp.identity.places import FoundPlace, PlaceStatus
from nbkp.lockfile import Lock, write_lock_file
from tests.fakes import fake_runtime
from tests.fixtures.cli import runner
from tests.identity.fake_cloud import FakeCloud
from tests.rclone_config import FOLDER_ID, sentinel_of

_OTHER_ID = UUID(int=7, version=4)


def _config(
    *slugs: str,
    credential_id: str | None = None,
    filters: dict[str, list[str]] | None = None,
) -> Config:
    """Return one where each of *slugs* has its folder, or all one with *filters*."""
    return Config(
        volumes={
            slug: LocalVolume(slug=slug, path="/nowhere") for slug in ("laptop", "usb")
        },
        services={
            "cloud": RcloneService(
                slug="cloud",
                type="rclone",
                remote="cloud",
                credential_id=credential_id,
            ),
        },
        sync_endpoints={
            "photos": SyncEndpoint(slug="photos", volume="laptop"),
            "restored": SyncEndpoint(slug="restored", volume="usb"),
        },
        syncs={
            slug: RcloneSyncConfig(
                slug=slug,
                destination="cloud",
                source="photos",
                path=slug if filters is None else "shared",
                filters=(filters or {}).get(slug, []),
                enabled=slug != "disabled",
            )
            for slug in slugs
        },
    )


def _with_import(config: Config, path: str) -> Config:
    sync = RcloneSyncConfig(
        slug="import",
        source="cloud",
        destination="restored",
        path=path,
    )
    return config.model_copy(update={"syncs": {"import": sync, **config.syncs}})


def _invoke(tmp_path: Path, config: Config, cloud: FakeCloud, *args: str) -> Result:
    write_config(tmp_path, config)
    return runner.invoke(
        app,
        ["init", "-c", str(tmp_path), *args],
        obj=fake_runtime(run=cloud),
    )


def _folders(result: Result) -> dict[str, str]:
    return {f["sync"]: f["status"] for f in json.loads(result.stdout)["folders"]}


def _cloud() -> FakeCloud:
    return FakeCloud(
        {
            "empty": {},
            "full": {f"{n}.jpg": "" for n in range(7)},
            "mine": {".nbkp-dst": sentinel_of(), "a.jpg": ""},
            "older": {".nbkp-dst": "version: 2\nsyncs: [older]\n", "a.jpg": ""},
            "odd": {".nbkp-dst": "?"},
        },
    )


_SLUGS = ("new", "empty", "full", "mine", "older", "odd", "lost", "disabled")
_LEFT = {
    "new": "marked",
    "empty": "marked",
    "full": "has-files",
    "mine": "there",
    "older": "has-files",
    "odd": "not-understood",
    "lost": "lost-id",
}
_SHOWN = {**_LEFT, "new": "not-marked", "empty": "not-marked"}


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ((), _SHOWN),
        (("--all",), _LEFT),
        (
            ("--all", "--allow-existing-files"),
            {**_LEFT, "full": "marked", "older": "marked"},
        ),
        (("--all", "-n"), _SHOWN),
        (
            ("-s", "lost", "-s", "odd", "-s", "full"),
            {"full": "marked", "lost": "marked", "odd": "marked"},
        ),
        (("-s", "disabled"), {"disabled": "marked"}),
        (("-v", "laptop"), {}),
    ],
)
def test_a_folder_gets_an_id_only_when_it_is_asked_for(
    tmp_path: Path,
    args: tuple[str, ...],
    expected: dict[str, str],
) -> None:
    cloud = _cloud()
    lost = CloudFolder(ServiceSlug("cloud"), "lost")
    write_lock_file(tmp_path / "nbkp.lock", Lock().with_end(lost, _OTHER_ID))

    result = _invoke(tmp_path, _config(*_SLUGS), cloud, "-o", "json", *args)

    assert _folders(result) == expected
    before = _cloud()
    given = [cloud.id_of(s) for s, status in expected.items() if status == "marked"]
    assert None not in given
    assert len({*given}) == len(given)
    for slug in _SLUGS:
        if expected.get(slug) != "marked":
            assert cloud.folders.get(slug) == before.folders.get(slug)


def test_says_what_is_there_and_what_to_do(tmp_path: Path) -> None:
    shown = _invoke(tmp_path, _config(*_SLUGS), _cloud())
    text = " ".join(shown.output.split())

    assert "new: would give cloud:new an id" in text
    assert "does not have: 0.jpg, 1.jpg, 2.jpg, 3.jpg, 4.jpg and 2 more" in text
    assert "give them their ids with nbkp init --all" in text


def test_a_folder_that_is_named_says_what_it_has(tmp_path: Path) -> None:
    shown = _invoke(tmp_path, _config("full"), _cloud(), "-s", "full", "--dry-run")
    text = " ".join(shown.output.split())

    assert "[dry-run] What would be created:" in text
    assert "would give cloud:full an id, which has 0.jpg, 1.jpg" in text


_RAW = ["+ *.raw", "- *"]
_REST = ["- *.[rR][aA][wW]"]


def test_syncs_that_share_a_folder_have_one_id(tmp_path: Path) -> None:
    config = _config("raw", "rest", filters={"raw": _RAW, "rest": _REST})
    cloud = FakeCloud()

    result = _invoke(tmp_path, config, cloud, "-o", "json", "--all")

    assert _folders(result) == {"raw": "marked", "rest": "there"}
    assert cloud.id_of("shared") is not None


@pytest.mark.parametrize("args", [("--all",), ("-s", "raw", "-s", "rest")])
def test_syncs_that_cannot_share_a_folder_get_none(
    tmp_path: Path,
    args: tuple[str, ...],
) -> None:
    """Not even by name: both would delete the files of the other."""
    config = _config("raw", "rest", filters={"raw": _RAW, "rest": []})
    cloud = FakeCloud()

    result = _invoke(tmp_path, config, cloud, "-o", "json", *args)

    assert result.exit_code == 1
    assert _folders(result) == {"raw": "conflict", "rest": "conflict"}
    assert not cloud.folders


@pytest.mark.parametrize(
    ("folders", "expected"),
    [
        ({"backup": {"a.jpg": ""}}, "marked"),
        # A wrong path, on a service where no folder is missing.
        ({"backup": {}}, "empty"),
        ({"backup": {".nbkp-src": sentinel_of()}}, "there"),
    ],
)
def test_a_folder_to_copy_from_has_to_have_something(
    tmp_path: Path,
    folders: dict[str, dict[str, str]],
    expected: str,
) -> None:
    cloud = FakeCloud(folders)

    result = _invoke(
        tmp_path,
        _with_import(_config(), "backup"),
        cloud,
        *("-o", "json", "--all"),
    )

    assert _folders(result) == {"import": expected}
    assert (cloud.id_of("backup", ".nbkp-src") is None) is (expected == "empty")


@pytest.mark.parametrize("args", [("--all",), ("-s", "import")])
def test_a_folder_that_is_filled_then_copied_has_one_id(
    tmp_path: Path,
    args: tuple[str, ...],
) -> None:
    folders = {"mine": {".nbkp-dst": sentinel_of()}} if "import" in args else {}
    cloud = FakeCloud(folders)

    _invoke(tmp_path, _with_import(_config("mine"), "mine"), cloud, *args)

    folder_id = cloud.id_of("mine")
    assert folder_id is not None
    assert cloud.id_of("mine", ".nbkp-src") == folder_id


def test_a_service_that_does_not_answer_is_skipped(tmp_path: Path) -> None:
    result = _invoke(
        tmp_path,
        _config("new"),
        FakeCloud(offline=True),
        *("-o", "json", "--all"),
    )
    assert _folders(result) == {"new": "no-answer"}


def test_a_credential_that_is_missing_is_said_of_its_sync(tmp_path: Path) -> None:
    config = _config("new", credential_id="rclone").model_copy(
        update={"credential_provider": CredentialProvider.ENV},
    )
    result = _invoke(tmp_path, config, _cloud(), "-o", "json", "--all")

    assert result.exit_code == 1
    assert _folders(result) == {"new": "no-credential"}


@pytest.mark.parametrize(
    ("status", "is_named", "expected"),
    [
        (PlaceStatus.WITHOUT_ID, False, FolderInitKind.HIDES_NAMES),
        (PlaceStatus.WITHOUT_ID, True, FolderInitKind.NOT_MARKED),
        (PlaceStatus.ANOTHER, True, FolderInitKind.CONFLICT),
    ],
)
def test_names_that_do_not_decrypt_need_the_sync_to_be_named(
    status: PlaceStatus,
    *,
    is_named: bool,
    expected: FolderInitKind,
) -> None:
    """Else `--all` would have a wrong password fill a folder a second time."""
    look = FolderLook(
        SyncSlug("new"),
        CloudFolder(ServiceSlug("cloud"), "new"),
        "cloud:new",
        ".nbkp-dst",
        FoundPlace(status, FOLDER_ID),
    )
    kind = folder_init_kind(
        look,
        has_files=False,
        hides_names=True,
        fills=True,
        is_filled=True,
        is_named=is_named,
        existing_files=True,
    )
    assert kind is expected
