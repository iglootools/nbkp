"""Tests for what `nbkp init` does about the folders on cloud services."""

import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from typer.testing import Result

from nbkp.cli import app
from nbkp.config import (
    Config,
    CredentialProvider,
    LocalVolume,
    RcloneService,
    RcloneSyncConfig,
    SyncEndpoint,
    Volume,
)
from nbkp.config.testkit import write_config
from nbkp.identity.folders import FolderInitKind, folder_init_kind
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.syncengine.rclone.check import FolderCheck
from nbkp.syncengine.service import RefusalKind, ServiceAnswer, ServiceState
from tests.fakes import completed, fake_runtime
from tests.fixtures.cli import runner
from tests.rclone_config import sentinel_of

_NOT_FOUND = completed(3, stderr="directory not found")


@dataclass(frozen=True)
class _Cloud:
    """
    Stands for rclone, with the files of each folder of the remote ``cloud``.

    The remote itself is always there. Every other command succeeds, as the drives are
    not what these tests are about.
    """

    folders: dict[str, dict[str, str]] = field(default_factory=dict)
    offline: bool = False

    def __call__(
        self,
        cmd: list[str],
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        stdin: str | None = None,
        idempotent: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        del volume, resolved_endpoints, stdin, idempotent
        place = next((i for i, a in enumerate(cmd) if a.startswith("cloud:")), None)
        if place is None:
            return completed(1)
        if self.offline:
            return completed(1, stderr="dial tcp: no such host")
        path = cmd[place].removeprefix("cloud:")
        folder, _, name = path.rpartition("/")
        match cmd[place - 1]:
            case "list" if path == "":
                return completed()
            case "list" if path in self.folders:
                names = self.folders[path]
                return completed(stdout="".join(f"{name}\n" for name in names))
            case "read" if name in self.folders.get(folder, {}):
                return completed(stdout=self.folders[folder][name])
            case "create":
                lines = "".join(f"{line}\n" for line in cmd[place + 1 :])
                self.folders.setdefault(folder, {})[name] = lines
                return completed()
            case _:
                return _NOT_FOUND

    def owner(self, folder: str) -> str | None:
        return self.folders.get(folder, {}).get(".nbkp-dst")


def _config(
    *slugs: str,
    credential_id: str | None = None,
    filters: dict[str, list[str]] | None = None,
) -> Config:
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
            **{
                slug: RcloneSyncConfig(
                    slug=slug,
                    destination="cloud",
                    source="photos",
                    path=slug if filters is None else "shared",
                    filters=(filters or {}).get(slug, []),
                    enabled=slug not in {"disabled", "rest"},
                )
                for slug in slugs
            },
            "import": RcloneSyncConfig(
                slug="import",
                source="cloud",
                destination="restored",
                path="elsewhere",
            ),
        },
    )


def _invoke(tmp_path: Path, config: Config, cloud: _Cloud, *args: str) -> Result:
    write_config(tmp_path, config)
    return runner.invoke(
        app,
        ["init", "-c", str(tmp_path), *args],
        obj=fake_runtime(run=cloud),
    )


def _folders(result: Result) -> dict[str, str]:
    return {f["sync"]: f["status"] for f in json.loads(result.stdout)["folders"]}


def _cloud() -> _Cloud:
    return _Cloud(
        {
            "empty": {},
            "full": {f"{n}.jpg": "" for n in range(7)},
            "mine": {".nbkp-dst": sentinel_of("mine"), "a.jpg": ""},
            "other": {".nbkp-dst": sentinel_of("gone"), "a.jpg": ""},
            "odd": {".nbkp-dst": "?"},
        },
    )


_SLUGS = ("new", "empty", "full", "mine", "other", "odd", "disabled")
_LEFT = {
    "new": "marked",
    "empty": "marked",
    "full": "has-files",
    "mine": "there",
    "other": "of-another-sync",
    "odd": "unreadable",
}


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ((), {**_LEFT, "new": "not-marked", "empty": "not-marked"}),
        (("--all",), _LEFT),
        (("--all", "--allow-existing-files"), {**_LEFT, "full": "marked"}),
        (("--all", "-n"), {**_LEFT, "new": "not-marked", "empty": "not-marked"}),
        (
            ("-s", "other", "-s", "odd", "-s", "full"),
            {"full": "marked", "other": "marked", "odd": "marked"},
        ),
        (("-s", "disabled"), {"disabled": "marked"}),
        (("-v", "laptop"), {}),
        (("-s", "import"), {}),
    ],
)
def test_a_folder_is_only_marked_when_it_is_asked_for(
    tmp_path: Path,
    args: tuple[str, ...],
    expected: dict[str, str],
) -> None:
    cloud = _cloud()

    result = _invoke(tmp_path, _config(*_SLUGS), cloud, "-o", "json", *args)

    assert _folders(result) == expected
    before = _cloud()
    for slug in _SLUGS:
        is_marked = expected.get(slug) == "marked"
        owner = sentinel_of(slug) if is_marked else before.owner(slug)
        assert cloud.owner(slug) == owner


def test_says_what_is_there_and_what_to_do(tmp_path: Path) -> None:
    shown = _invoke(tmp_path, _config(*_SLUGS), _cloud())
    text = " ".join(shown.output.split())

    assert "new: would mark cloud:new" in text
    assert "belong to this sync: 0.jpg, 1.jpg, 2.jpg, 3.jpg, 4.jpg and 2 more" in text
    assert "other: cloud:other belongs to gone, and gone is no sync of this" in text
    assert "remove gone from the config, then add --sync other" in text
    assert "give them their ids with nbkp init --all" in text


def test_a_folder_that_is_named_says_what_it_has(tmp_path: Path) -> None:
    shown = _invoke(tmp_path, _config("full"), _cloud(), "-s", "full", "--dry-run")
    text = " ".join(shown.output.split())

    assert "[dry-run] What would be created:" in text
    assert "would mark cloud:full, which has files: 0.jpg, 1.jpg" in text


_RAW = ["+ *.raw", "- *"]
_REST = ["- *.[rR][aA][wW]"]


@pytest.mark.parametrize(
    ("owners", "filters", "args", "expected"),
    [
        (["rest"], _REST, (), ("can-be-shared", ["rest"])),
        (["rest"], _REST, ("--all",), ("marked", ["raw", "rest"])),
        (["rest"], _REST, ("-s", "raw"), ("marked", ["raw", "rest"])),
        (["gone", "rest"], _REST, ("-s", "raw"), ("marked", ["raw", "rest"])),
        (["rest"], [], ("--all",), ("of-another-sync", ["rest"])),
        # Not even by name: both would delete the files of the other.
        (["rest"], [], ("-s", "raw"), ("of-another-sync", ["rest"])),
        (["gone"], [], ("-s", "raw"), ("marked", ["raw"])),
        (["raw", "rest"], _REST, (), ("there", ["raw", "rest"])),
        (["raw", "rest"], [], ("--all",), ("shared-unsafely", ["raw", "rest"])),
        (["raw", "rest"], [], ("-s", "raw"), ("shared-unsafely", ["raw", "rest"])),
    ],
)
def test_a_folder_is_shared_only_by_syncs_whose_files_differ(
    tmp_path: Path,
    owners: list[str],
    filters: list[str],
    args: tuple[str, ...],
    expected: tuple[str, list[str]],
) -> None:
    status, after = expected
    config = _config("raw", "rest", filters={"raw": _RAW, "rest": filters})
    cloud = _Cloud({"shared": {".nbkp-dst": sentinel_of(*owners), "a.raw": ""}})

    result = _invoke(tmp_path, config, cloud, "-o", "json", *args)

    assert _folders(result) == {"raw": status}
    assert cloud.owner("shared") == sentinel_of(*after)


def test_says_who_shares_a_folder_and_who_loses_it(tmp_path: Path) -> None:
    config = _config("raw", "rest", filters={"raw": _RAW, "rest": _REST})
    cloud = _Cloud({"shared": {".nbkp-dst": sentinel_of("gone", "rest")}})

    shown = _invoke(tmp_path, config, cloud, "-s", "raw", "-n")
    text = " ".join(shown.output.split())

    assert "would mark cloud:shared, shared with rest, taken from gone, which" in text


def test_a_service_that_does_not_answer_is_skipped(tmp_path: Path) -> None:
    result = _invoke(
        tmp_path,
        _config("new"),
        _Cloud(offline=True),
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


def _unmarked(*names: str, hides_names: bool = False) -> FolderCheck:
    return FolderCheck(
        ServiceAnswer(
            ServiceState.FOLDER_NOT_MARKED,
            refusal=RefusalKind.SENTINEL_MISSING,
        ),
        names=names,
        hides_names=hides_names,
    )


@pytest.mark.parametrize(
    ("is_named", "expected"),
    [(False, FolderInitKind.HIDES_NAMES), (True, FolderInitKind.NOT_MARKED)],
)
def test_names_that_do_not_decrypt_need_the_sync_to_be_named(
    *,
    is_named: bool,
    expected: FolderInitKind,
) -> None:
    """Else `--all` would have a wrong password fill a folder a second time."""
    kind = folder_init_kind(
        _unmarked(hides_names=True),
        has_files=False,
        shares=True,
        is_named=is_named,
        is_free=True,
        shares_all=True,
        existing_files=True,
    )
    assert kind is expected


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        (ServiceState.REFUSED, FolderInitKind.REFUSED),
        (ServiceState.FILE_REFUSED, FolderInitKind.REFUSED),
        (ServiceState.LOCAL_FOLDER, FolderInitKind.REFUSED),
        (ServiceState.NO_ANSWER, FolderInitKind.NO_ANSWER),
    ],
)
def test_what_could_not_be_looked_at_is_never_marked(
    state: ServiceState,
    expected: FolderInitKind,
) -> None:
    kind = folder_init_kind(
        FolderCheck(ServiceAnswer(state)),
        has_files=False,
        shares=True,
        is_named=True,
        is_free=True,
        shares_all=True,
        existing_files=True,
    )
    assert kind is expected
