"""
Tests for `disks create-script` on a Mac.

The script itself runs in tests/integration_fs/macos.
"""

import json
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import Result

from nbkp.cli import app
from nbkp.config import (
    ApfsMountConfig,
    Config,
    DiskImageMountConfig,
    LocalVolume,
    VeraCryptMountConfig,
)
from nbkp.config.testkit import write_config
from tests.fakes import FakeCommandRunner, completed, fake_runtime
from tests.fixtures.cli import runner

_FOLDER = "/Users/me/it's mine"
_IMAGE = f"{_FOLDER}/docs.sparsebundle"
_NEW_IMAGE = f"{_FOLDER}/docs.nbkp-new.sparsebundle"
_UUID = "11111111-1111-4111-8111-111111111111"

type _Mount = ApfsMountConfig | DiskImageMountConfig | VeraCryptMountConfig


def _image(path: str = _IMAGE, **fields: Any) -> DiskImageMountConfig:  # noqa: ANN401 -- any field
    drive = {"size": "1GiB", **fields.pop("drive", {})}
    return DiskImageMountConfig.model_validate(
        {"image": path, "drive": drive, **fields},
    )


def _veracrypt(**fields: Any) -> VeraCryptMountConfig:  # noqa: ANN401 -- any field
    return VeraCryptMountConfig.model_validate(
        {
            "image": f"{_FOLDER}/docs.hc",
            "passphrase_id": "docs",
            "drive": {"size": "1GiB"},
            **fields,
        },
    )


def _apfs(**fields: Any) -> ApfsMountConfig:  # noqa: ANN401 -- any field
    return ApfsMountConfig.model_validate({"drive": {}, **fields})


def _files(*there: str) -> FakeCommandRunner:
    """Return a Mac that has only these files and folders."""
    run = FakeCommandRunner()
    for path in there:
        for option in ("-e", "-d"):
            run.on("test", option, path, returns=completed())
    return run.on("test", returns=completed(1))


def _run(
    tmp_path: Path,
    mounts: dict[str, _Mount],
    *args: str,
    there: tuple[str, ...] = (_FOLDER,),
) -> Result:
    volumes = {slug: LocalVolume(slug=slug, mount=m) for slug, m in mounts.items()}
    write_config(tmp_path, Config(volumes=volumes))
    return runner.invoke(
        app,
        ["disks", "create-script", "-c", str(tmp_path), *args],
        obj=fake_runtime(run=_files(*there), platform="darwin"),
    )


_ALL: dict[str, _Mount] = {
    "docs": _image(passphrase_id="docs"),
    "old": _image(f"{_FOLDER}/old.sparseimage", drive={"filesystem": "hfs+"}),
    "one": _image(f"{_FOLDER}/both.dmg"),
    "two": _image(f"{_FOLDER}/both.dmg", volume_passphrase_id="two"),
    "mac": _image(f"{_FOLDER}/mixed.dmg", drive={"filesystem": "hfs+"}),
    "stick": _image(f"{_FOLDER}/mixed.dmg", drive={"filesystem": "exfat"}),
    "third": _image(f"{_FOLDER}/mixed.dmg"),
    "photos": _veracrypt(pim=3),
    "ssd": _apfs(passphrase_id="ssd"),
}


def test_the_script_is_valid_shell_that_takes_no_root(tmp_path: Path) -> None:
    result = _run(tmp_path, _ALL)

    assert result.exit_code == 0, result.output
    checked = subprocess.run(["sh", "-n"], input=result.stdout, text=True, check=False)
    assert checked.returncode == 0
    assert "sudo sh" not in result.output
    # Not one is created under its own name, so none that is not whole is ever used.
    assert result.stdout.count("    new_image=") - result.stdout.count(
        "    new_image=\n",
    ) == len({"docs", "old", "both", "mixed", "photos"})


def test_says_what_the_script_does(tmp_path: Path) -> None:
    result = _run(tmp_path, {"docs": _image(passphrase_id="docs")})

    assert result.exit_code == 0, result.output
    assert result.stderr.splitlines()[:4] == [
        "docs",
        f"  ✓ would create the image {_IMAGE}, then:",
        "    encrypt it",
        "    format it as APFS, named docs",
    ]


@pytest.mark.parametrize("args", [(), ("--destroy-data", "ssd")])
def test_warns_before_it_erases_a_drive(tmp_path: Path, args: tuple[str, ...]) -> None:
    result = _run(tmp_path, {"ssd": _apfs()}, *args)

    assert result.exit_code == 0, result.output
    assert "ERASE" in result.stderr
    assert "`volume-uuid`" in result.stderr
    assert ("destroy" in result.stdout.rpartition("main() {")[2]) is bool(args)


@pytest.mark.parametrize(
    ("mounts", "there", "status", "said"),
    [
        ({"docs": _image()}, (_FOLDER, _IMAGE), "exists", "already there"),
        ({"ssd": _apfs(volume_uuid=_UUID)}, (), "exists", "already there"),
        ({"docs": _image()}, (), "not-attached", f"there is no folder {_FOLDER}"),
        (
            {"docs": _image(drive={"size": None})},
            (_FOLDER,),
            "incomplete",
            "`size: ",
        ),
        (
            {"docs": _image(f"{_FOLDER}/docs.iso")},
            (_FOLDER,),
            "incomplete",
            ".sparsebundle",
        ),
        (
            {"docs": _image(volume_passphrase_id="x", drive={"filesystem": "exfat"})},
            (_FOLDER,),
            "incomplete",
            "only an APFS volume",
        ),
        (
            # The size of the APFS volume says nothing of that of the partition.
            {
                "docs": _image(),
                "photos": _image(drive={"size": None, "filesystem": "exfat"}),
            },
            (_FOLDER,),
            "incomplete",
            "`size: ",
        ),
    ],
)
def test_says_why_a_volume_is_not_created(
    tmp_path: Path,
    mounts: dict[str, _Mount],
    there: tuple[str, ...],
    status: str,
    said: str,
) -> None:
    human = _run(tmp_path, mounts, there=there)
    as_json = _run(tmp_path, mounts, "-o", "json", there=there)

    assert said in human.stderr
    assert human.exit_code == as_json.exit_code == int(status != "exists")
    answer = json.loads(as_json.stdout)
    assert {v["status"] for v in answer["volumes"]} == {status}
    assert answer["scripts"] == []


def test_an_image_that_is_not_finished_is_started_over(tmp_path: Path) -> None:
    result = _run(tmp_path, {"docs": _image()}, there=(_FOLDER, _NEW_IMAGE))

    assert result.exit_code == 0, result.output
    assert f"It would start {_IMAGE} over:" in result.stderr


def test_an_image_is_created_as_a_whole(tmp_path: Path) -> None:
    result = _run(tmp_path, {"docs": _image(), "photos": _image()}, "--volume", "docs")

    assert result.exit_code == 1
    assert "also holds photos" in result.stderr


@pytest.mark.parametrize("mount", [_image, _veracrypt])
def test_volumes_that_are_not_apfs_get_a_partition(
    tmp_path: Path,
    mount: Callable[..., _Mount],
) -> None:
    result = _run(
        tmp_path,
        {
            "first": mount(),
            "stick": mount(drive={"size": "1000MiB", "filesystem": "exfat"}),
            "second": mount(),
            "mac": mount(drive={"size": "2GiB", "filesystem": "hfs+"}),
        },
    )

    assert result.exit_code == 0, result.output
    assert "add the exFAT partition stick" in result.stderr
    assert "add the APFS volume first" in result.stderr
    # The APFS volumes share the last one. macOS keeps 128 MiB of a large HFS+ one.
    assert (
        "'%Microsoft Basic Data%' %noformat% 1000MiB"
        " %Apple_HFS% %noformat% 2176MiB %Apple_HFS% %noformat% R"
    ) in result.stdout
    size = 1000 + 2176 + 2176 + 4 + 200
    assert f"={size}M" in result.stdout or f" {size * 1024 * 1024} " in result.stdout


@pytest.mark.parametrize(
    ("count", "size", "expected"),
    [
        (1, "20MiB", 20),
        # macOS puts a second one only in a container of more than 512 MiB.
        (2, "20MiB", 513 + 4),
        # It takes 128 MiB of a large partition, and 200 for EFI on a large disk.
        (3, "20MiB", 1025 + 128 + 4),
        (5, "20MiB", 2049 + 128 + 4 + 200),
        (2, "1GiB", 2048),
    ],
)
def test_an_image_has_room_for_all_of_its_apfs_volumes(
    tmp_path: Path,
    count: int,
    size: str,
    expected: int,
) -> None:
    mounts = {f"v{i}": _image(drive={"size": size}) for i in range(count)}

    result = _run(tmp_path, dict(mounts))

    assert f" --size {expected * 1024 * 1024} " in result.stdout


def test_the_documents_name_every_program_of_the_script(tmp_path: Path) -> None:
    result = _run(
        tmp_path,
        {
            **_ALL,
            **{
                filesystem.strip("+"): VeraCryptMountConfig.model_validate(
                    {
                        "image": f"{_FOLDER}/{filesystem}.hc",
                        "passphrase_id": "x",
                        "drive": {"size": "1GiB", "filesystem": filesystem},
                    },
                )
                for filesystem in ("apfs", "hfs+", "exfat")
            },
        },
    )
    programs = r"\b(diskutil (?:image |apfs )?[a-zA-Z]+|hdiutil \w+|newfs_\w+|plutil)\b"
    code = re.sub(r"^ *#.*$", "", result.stdout, flags=re.MULTILINE)
    used = set(re.findall(programs, code))
    document = (Path(__file__).parents[3] / "docs/internals.md").read_text()
    section = document.partition("\n### Scripts for drives\n")[2].partition("\n### ")[0]

    assert {"newfs_apfs", "diskutil apfs addVolume", "hdiutil create"} <= used
    assert used - set(re.findall(programs, section)) == set()
