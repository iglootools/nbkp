"""
Tests for the encrypted folders of `disks create-script`.

The script itself runs in the integration tests.
"""

import json
import re
from pathlib import Path

import pytest
from typer.testing import Result

from nbkp.cli import app
from nbkp.config import (
    Config,
    DriveConfig,
    FscryptMountConfig,
    GocryptfsMountConfig,
    LocalVolume,
    UdisksMountConfig,
)
from nbkp.config.testkit import write_config
from tests.disks.cli.drives import host
from tests.fakes import FakeCommandRunner, completed, fake_runtime
from tests.fixtures.cli import runner

_FOLDER = "/srv/it's mine/docs"
_NEW = f"{_FOLDER}.nbkp-new"
_PATH = "/mnt/docs"
_DOCS = LocalVolume(
    slug="docs",
    path=_PATH,
    mount=GocryptfsMountConfig(encrypted_dir=_FOLDER, passphrase_id="docs"),
)


def _files(*there: str, holding: str | None = None) -> FakeCommandRunner:
    """Return a host that has only the paths *there*, one of them with files in it."""
    run = host()
    for path in there:
        for option in ("-e", "-d"):
            run.on("test", option, path, returns=completed())
        run.on(
            "ls",
            "-A",
            "--",
            path,
            returns=completed(stdout="a" * (path == holding)),
        )
    return run.on("test", returns=completed(1))


def _run(
    tmp_path: Path,
    run: FakeCommandRunner,
    *args: str,
    drive: LocalVolume | None = None,
) -> Result:
    volumes = {v.slug: v for v in (_DOCS, drive) if v is not None}
    write_config(tmp_path, Config(volumes=volumes))
    return runner.invoke(
        app,
        ["disks", "create-script", "-c", str(tmp_path), *args],
        obj=fake_runtime(run=run),
    )


def test_says_what_the_script_does_and_does_nothing(tmp_path: Path) -> None:
    run = _files("/srv/it's mine")

    result = _run(tmp_path, run)

    assert result.exit_code == 0, result.output
    assert result.stderr.splitlines() == [
        "docs",
        f"  ✓ would create the encrypted folder {_FOLDER}:",
        "    have gocryptfs encrypt what is put in it",
        f"    create {_PATH}, where the files show decrypted",
    ]
    assert {command[0] for command in run.commands} <= {"findmnt", "test", "ls"}


def test_the_script_creates_only_the_folder(tmp_path: Path) -> None:
    script = _run(tmp_path, _files("/srv/it's mine")).stdout

    assert "create_folder docs '/srv/it'\"'\"'s mine/docs'" in script
    # It takes none of the programs that a drive does.
    assert "for tool in gocryptfs runuser; do" in script
    assert "--with-drive-tools" not in script


def test_one_script_creates_the_drives_and_the_folders_of_a_host(
    tmp_path: Path,
) -> None:
    drive = LocalVolume(
        slug="drive",
        mount=UdisksMountConfig(
            device_uuid="77777777-7777-4777-8777-777777777777",
            drive=DriveConfig(disk="/dev/disk/by-id/usb-E", filesystem="ext4"),
        ),
    )

    result = _run(tmp_path, _files("/srv/it's mine"), "-o", "json", drive=drive)

    assert result.exit_code == 0, result.output
    done = json.loads(result.stdout)
    assert [(v["volume"], v["status"]) for v in done["volumes"]] == [
        ("drive", "ready"),
        ("docs", "ready"),
    ]
    [script] = done["scripts"]
    assert "confirm drive" in script["script"]
    assert "create_folder docs" in script["script"]


def _run_fscrypt(tmp_path: Path, run: FakeCommandRunner) -> Result:
    volume = LocalVolume(
        slug="docs",
        path=_FOLDER,
        mount=FscryptMountConfig(passphrase_id="docs"),
    )
    write_config(tmp_path, Config(volumes={"docs": volume}))
    args = ["disks", "create-script", "-c", str(tmp_path)]
    return runner.invoke(app, args, obj=fake_runtime(run=run))


def _on(filesystem: str, *there: str, encrypted: bool = False) -> FakeCommandRunner:
    """Return a host with the paths *there*, on *filesystem*."""
    target = ("--output", "FSTYPE", "--target", "/srv/it's mine")
    return (
        _files("/srv/it's mine", *there)
        .on("findmnt", "--noheadings", *target, returns=completed(stdout=filesystem))
        .on("sh", returns=completed(0 if encrypted else 1))
    )


def test_a_folder_for_fscrypt(tmp_path: Path) -> None:
    result = _run_fscrypt(tmp_path, _on("ext4\n"))

    assert result.exit_code == 0, result.output
    assert result.stderr.splitlines() == [
        "docs",
        f"  ✓ would create the encrypted folder {_FOLDER}:",
        "    turn on encryption in the filesystem around it, if it is not",
        "    have the filesystem encrypt what is put in it, with fscrypt",
    ]
    assert "create_fscrypt_folder docs '/srv/it'\"'\"'s mine/docs'" in result.stdout
    assert "for tool in findmnt fscrypt runuser tune2fs; do" in result.stdout


@pytest.mark.parametrize(
    ("run", "exit_code", "says"),
    [
        (_on("ext4\n", _FOLDER, encrypted=True), 0, "already there"),
        (_on("btrfs\n"), 1, "on ext4, and this one is to be on btrfs"),
    ],
    ids=["there already", "another filesystem"],
)
def test_no_folder_for_fscrypt(
    tmp_path: Path,
    run: FakeCommandRunner,
    exit_code: int,
    says: str,
) -> None:
    result = _run_fscrypt(tmp_path, run)

    assert result.exit_code == exit_code
    # The terminal wraps it.
    assert says in " ".join(result.stderr.split())
    assert "create_fscrypt_folder docs" not in result.stdout


def test_the_documents_name_every_program_of_the_script(tmp_path: Path) -> None:
    document = (Path(__file__).parents[3] / "docs/internals.md").read_text()
    section = document.partition("\n### Scripts for drives\n")[2].partition("\n### ")[0]
    for result in (
        _run(tmp_path, _files("/srv/it's mine")),
        _run_fscrypt(tmp_path, _on("ext4\n")),
    ):
        [tools] = re.findall(r"for tool in (.*); do", result.stdout)
        assert [
            tool
            for tool in tools.split()
            if not re.search(rf"\b{tool} (-|setup|/)", section)
        ] == []


@pytest.mark.parametrize(
    ("run", "says"),
    [
        (_files(), "there is no folder /srv/it's mine to put the encrypted one in"),
        (_files("/srv/it's mine", _FOLDER, holding=_FOLDER), "have to be empty"),
        (_files("/srv/it's mine", _PATH, holding=_PATH), "have to be empty"),
        (host().on("test", returns=completed(255, stderr="gone")), "gone"),
        (
            host().on("findmnt", returns=FileNotFoundError(2, "none", "findmnt")),
            "findmnt not installed",
        ),
    ],
    ids=["no parent", "folder in use", "path in use", "unreadable", "a Mac"],
)
def test_says_why_a_folder_is_not_created(
    tmp_path: Path,
    run: FakeCommandRunner,
    says: str,
) -> None:
    result = _run(tmp_path, run)

    assert result.exit_code == 1
    assert says in result.stderr
    assert "create_folder" not in result.stdout


def test_a_folder_that_is_there_stays_out_of_the_script(tmp_path: Path) -> None:
    result = _run(tmp_path, _files(f"{_FOLDER}/gocryptfs.conf"))

    assert result.exit_code == 0
    assert "already there" in result.stderr
    assert "create_folder" not in result.stdout


def test_a_folder_that_is_not_finished_is_started_over(tmp_path: Path) -> None:
    result = _run(tmp_path, _files("/srv/it's mine", _FOLDER, _NEW))

    assert result.exit_code == 0
    assert "stopped before the folder was done" in result.stderr
    assert "create_folder docs" in result.stdout
