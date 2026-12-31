"""Tests for how to fix a disk image that was not found, or is not the right one."""

import subprocess
from io import StringIO
from pathlib import Path

import paramiko
import pytest
from rich.console import Console

from nbkp.cliwiring.invocation import Invocation
from nbkp.config import Config, LocalVolume, UdisksMountConfig, VolumeSlug
from nbkp.disks import LeftOver
from nbkp.fsprotocol import NEAREST_DIR_SCRIPT
from nbkp.preflight import (
    TroubleshootIssue,
    collect_issues,
    gather_remediation_facts,
)
from nbkp.preflight.issues import NearestDirectory, RemediationFacts
from nbkp.preflight.output.remediation.common import TroubleshootContext
from nbkp.preflight.output.troubleshoot import format_human_troubleshoot
from nbkp.preflight.status.ssh import SshEndpointDiagnostics, SshEndpointStatus
from nbkp.preflight.status.volume import (
    VolumeDiagnostics,
    VolumeErrorKind,
    VolumeStatus,
)
from tests.fakes import FakeCommandRunner, Response, completed

_DOCS = LocalVolume(
    slug="docs",
    mount=UdisksMountConfig(
        image="/mnt/usb/images/docs.img",
        device_uuid="5941f273-f73c-44c5-a3ef-fae7248db1b6",
    ),
)


def _config(*volumes: LocalVolume) -> Config:
    return Config(volumes={volume.slug: volume for volume in volumes})


def _issues(error: VolumeErrorKind) -> list[TroubleshootIssue]:
    status = VolumeStatus(
        slug=_DOCS.slug,
        config=_DOCS,
        ssh_endpoint_status=SshEndpointStatus(
            slug="localhost",
            diagnostics=SshEndpointDiagnostics(),
            errors=[],
        ),
        diagnostics=VolumeDiagnostics(),
        errors=[error],
    )
    return collect_issues({}, {_DOCS.slug: status}, {})


def _fix(
    config: Config,
    nearest: NearestDirectory | None = None,
    error: VolumeErrorKind = VolumeErrorKind.IMAGE_NOT_FOUND,
    left_over: LeftOver | None = None,
) -> str:
    facts = RemediationFacts(
        left_over_images={_DOCS.slug: left_over} if left_over is not None else {},
        nearest_directories={_DOCS.slug: nearest} if nearest is not None else {},
    )
    ctx = TroubleshootContext(config=config, invocation=Invocation(), facts=facts)
    buf = StringIO()
    Console(file=buf, width=200, color_system=None).print(
        format_human_troubleshoot(_issues(error), ctx),
    )
    return buf.getvalue()


def test_a_missing_image_can_be_on_a_drive_that_is_not_there() -> None:
    assert "plug in" in _fix(_config(_DOCS))


def test_says_which_part_of_the_path_is_missing() -> None:
    assert "only /mnt" in _fix(_config(_DOCS), NearestDirectory("/mnt"))
    folder = NearestDirectory("/mnt/usb/images")
    assert "The folder around it exists" in _fix(_config(_DOCS), folder)


@pytest.mark.parametrize("mountpoint", ["/", "/System/Volumes/Data"])
def test_says_that_no_drive_is_mounted_there(mountpoint: str) -> None:
    fix = _fix(_config(_DOCS), NearestDirectory("/mnt", mountpoint))
    assert "No drive is mounted there: /mnt" in fix


def test_says_which_filesystem_is_mounted_there() -> None:
    fix = _fix(_config(_DOCS), NearestDirectory("/mnt/usb", "/mnt/usb"))
    assert "mounted at /mnt/usb, but the disk image is not on it" in fix


def test_an_image_gone_from_a_mounted_volume_is_looked_for_there() -> None:
    usb = LocalVolume(
        slug="usb",
        path="/mnt/usb",
        mount=UdisksMountConfig(device_uuid="aaaaaaaa-1111-2222-3333-444455556666"),
    )
    fix = _fix(
        _config(_DOCS, usb),
        NearestDirectory("/mnt/usb", "/mnt/usb"),
        VolumeErrorKind.IMAGE_NOT_ON_VOLUME,
    )
    assert "Volume 'usb' is mounted" in fix
    assert "ls -la /mnt/usb" in [line.strip() for line in fix.splitlines()]
    assert "Plug in" not in fix


def test_what_a_pulled_out_drive_left_is_closed_first() -> None:
    fix = _fix(_config(_DOCS), error=VolumeErrorKind.IMAGE_LEFT_OPEN)
    assert "nbkp disks umount -v docs" in fix


@pytest.mark.parametrize(
    "error",
    [VolumeErrorKind.IMAGE_NOT_FOUND, VolumeErrorKind.IMAGE_NOT_ON_VOLUME],
)
def test_what_is_left_of_a_missing_image_is_closed(error: VolumeErrorKind) -> None:
    certain = LeftOver("/dev/loop3", is_certain=True)
    fix = _fix(_config(_DOCS), error=error, left_over=certain)
    assert "still open on /dev/loop3" in fix
    assert "nbkp disks umount -v docs" in fix


def test_what_may_be_left_of_a_missing_image_is_closed_by_hand() -> None:
    detach = ("udisksctl", "loop-delete", "-b", "/dev/loop3")
    likely = LeftOver("/dev/loop3", is_certain=False, closing_commands=(detach,))
    fix = _fix(_config(_DOCS), left_over=likely)
    assert "/dev/loop3 looks like" in fix
    assert "udisksctl loop-delete -b /dev/loop3" in fix
    assert "nbkp disks umount" not in fix


@pytest.mark.parametrize(
    ("answer", "left"),
    [
        (
            completed(stdout="uuid /dev/loop3\nleft-over /dev/loop3\n"),
            {VolumeSlug("docs"): LeftOver("/dev/loop3", is_certain=True)},
        ),
        (completed(1), {}),
        (paramiko.SSHException("channel closed"), {}),
    ],
)
def test_looks_for_what_is_left(
    answer: Response,
    left: dict[VolumeSlug, LeftOver],
) -> None:
    facts = gather_remediation_facts(
        _issues(VolumeErrorKind.IMAGE_NOT_FOUND),
        _config(_DOCS),
        {},
        run=FakeCommandRunner().on("sh", returns=answer),
    )
    assert facts.left_over_images == left


@pytest.mark.parametrize(
    ("answer", "nearest"),
    [
        (
            completed(stdout="/mnt\n/mnt/my usb\n"),
            {VolumeSlug("docs"): NearestDirectory("/mnt", "/mnt/my usb")},
        ),
        (
            completed(stdout="/mnt\n"),
            {VolumeSlug("docs"): NearestDirectory("/mnt")},
        ),
        (completed(1), {}),
        (paramiko.SSHException("channel closed"), {}),
    ],
)
def test_looks_for_the_nearest_folder(
    answer: Response,
    nearest: dict[VolumeSlug, NearestDirectory],
) -> None:
    facts = gather_remediation_facts(
        _issues(VolumeErrorKind.IMAGE_NOT_FOUND),
        _config(_DOCS),
        {},
        run=FakeCommandRunner().on("sh", returns=answer),
    )
    assert facts.nearest_directories == nearest


def test_names_what_the_image_is_on() -> None:
    mount = UdisksMountConfig(device_uuid="aaaaaaaa-1111-2222-3333-444455556666")
    with_path = LocalVolume(slug="usb", path="/mnt/usb", mount=mount)
    assert "nbkp disks mount -v docs --mount-deps" in _fix(_config(_DOCS, with_path))

    without = LocalVolume(slug="usb", mount=mount)
    assert "on volume 'usb', say so" in _fix(_config(_DOCS, without))


def test_the_script_names_the_nearest_folder_and_its_filesystem(tmp_path: Path) -> None:
    missing = tmp_path / "usb" / "docs.img"
    result = subprocess.run(
        ["sh", "-c", NEAREST_DIR_SCRIPT, "sh", str(missing)],
        capture_output=True,
        text=True,
        check=True,
    )
    folder, mountpoint = result.stdout.splitlines()
    assert folder == str(tmp_path)
    assert Path(mountpoint).stat().st_dev == tmp_path.stat().st_dev
