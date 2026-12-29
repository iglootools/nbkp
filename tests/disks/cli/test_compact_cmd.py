"""Tests for `disks compact`."""

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from nbkp.cli import app
from nbkp.config import (
    ApfsMountConfig,
    Config,
    CredentialProvider,
    DiskImageMountConfig,
    LocalVolume,
)
from nbkp.config.testkit import write_config
from tests.fakes import completed, fake_runtime
from tests.fixtures.cli import runner
from tests.mountengine._macos import FakeMac, holding, plist

_DOCS, _MUSIC = "/Users/me/docs.sparsebundle", "/Users/me/music.sparsebundle"

_PHRASE = {"passphrase-id": "docs"}
_UUIDS = [f"1653E897-6197-4423-BF49-60F2D8C94A7{n}" for n in range(3)]


def _volume(slug: str, image: str, **keys: object) -> LocalVolume:
    mount = DiskImageMountConfig.model_validate({"image": image, **keys})
    return LocalVolume(slug=slug, path=f"/Volumes/{slug}", mount=mount)


@pytest.fixture(autouse=True)
def config_dir(tmp_path: Path, chdir: Callable[[Path], None]) -> None:
    chdir(tmp_path)
    config = Config(
        credential_provider=CredentialProvider.ENV,
        volumes={
            "docs": _volume("docs", _DOCS, **{**_PHRASE, "volume-uuid": _UUIDS[0]}),
            "docs-too": _volume(
                "docs-too",
                _DOCS,
                **{**_PHRASE, "volume-uuid": _UUIDS[1]},
            ),
            # The setting is about mounting: the command compacts it all the same.
            "music": _volume("music", _MUSIC, compact=False),
            "old": _volume("old", "/Users/me/old.dmg"),
            "usb": LocalVolume(
                slug="usb",
                path="/Volumes/usb",
                mount=ApfsMountConfig(volume_uuid=_UUIDS[2]),
            ),
        },
    )
    write_config(tmp_path, config)


def _mac(*attached: str) -> FakeMac:
    images = [
        {"image-path": image, "system-entities": [{"dev-entry": "/dev/disk4"}]}
        for image in attached
    ]
    freed = "Reclaimed 1.2 GB out of 4.6 GB possible.\n"
    return FakeMac(
        holding({})
        .on("hdiutil", "info", returns=plist({"images": images}))
        .on("hdiutil", "compact", returns=completed(stdout=freed)),
    )


def _invoke(mac: FakeMac, *args: str) -> tuple[int, str]:
    result = runner.invoke(
        app,
        ["disks", "compact", "-c", ".", *args],
        obj=fake_runtime(run=mac, environ={"NBKP_PASSPHRASE_DOCS": "secret"}),
    )
    return result.exit_code, result.output


def _compacted(mac: FakeMac) -> list[str]:
    return [c[-1] for c in mac.commands.commands_starting_with("hdiutil", "compact")]


def test_compacts_each_image_once_and_leaves_those_that_cannot_be() -> None:
    mac = _mac()

    code, output = _invoke(mac)

    assert code == 0, output
    assert _compacted(mac) == [_DOCS, _MUSIC]
    assert "compact docs (1.2 GB freed)" in output


def test_refuses_an_image_in_use_and_compacts_the_others() -> None:
    mac = _mac(_DOCS)

    code, output = _invoke(mac)

    assert code == 1
    assert _compacted(mac) == [_MUSIC]
    assert "compact docs (the disk image is in use" in output


def test_a_dry_run_changes_nothing() -> None:
    mac = _mac(_DOCS)

    code, output = _invoke(mac, "--dry-run")

    assert code == 1
    assert _compacted(mac) == []
    assert "[dry-run] ✗ Cannot compact docs" in output
    assert "[dry-run] ✓ Would compact music" in output


def test_json() -> None:
    code, output = _invoke(_mac(_DOCS), "-o", "json")

    docs, music = json.loads(output)
    assert code == 1
    assert (docs["volume"], docs["success"]) == ("docs", False)
    assert docs["failure_reason"] == "attached"
    assert music == {
        "volume": "music",
        "image": _MUSIC,
        "success": True,
        "reclaimed": "1.2 GB",
    }


def test_a_named_image_that_cannot_shrink_fails() -> None:
    code, output = _invoke(_mac(), "--volume", "old")

    assert code == 1
    assert "only a .sparsebundle or a .sparseimage" in output


def test_a_named_volume_that_is_in_no_disk_image_is_refused() -> None:
    mac = _mac()

    code, _ = _invoke(mac, "--volume", "usb")

    assert code == 2
    assert _compacted(mac) == []


def test_without_disk_images(tmp_path: Path) -> None:
    volume = LocalVolume(slug="home", path="/Users/me")
    write_config(tmp_path, Config(volumes={"home": volume}))

    code, output = _invoke(_mac())

    assert code == 0
    assert "No disk images to compact." in output
