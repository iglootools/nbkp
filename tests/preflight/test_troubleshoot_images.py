"""Tests for how to fix a disk image that was not found, or is not the right one."""

from io import StringIO

import paramiko
import pytest
from rich.console import Console

from nbkp.cliwiring.invocation import Invocation
from nbkp.config import Config, LocalVolume, UdisksMountConfig, VolumeSlug
from nbkp.preflight import (
    TroubleshootIssue,
    collect_issues,
    gather_remediation_facts,
)
from nbkp.preflight.issues import RemediationFacts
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
    nearest: str | None = None,
    error: VolumeErrorKind = VolumeErrorKind.IMAGE_NOT_FOUND,
) -> str:
    facts = RemediationFacts(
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
    assert "only /mnt" in _fix(_config(_DOCS), "/mnt")
    assert "Its folder exists" in _fix(_config(_DOCS), "/mnt/usb/images")


def test_what_a_pulled_out_drive_left_is_closed_first() -> None:
    fix = _fix(_config(_DOCS), error=VolumeErrorKind.IMAGE_MISMATCH)
    assert "nbkp disks umount -v docs" in fix


@pytest.mark.parametrize(
    ("answer", "nearest"),
    [
        (completed(stdout="/mnt\n"), {VolumeSlug("docs"): "/mnt"}),
        (completed(1), {}),
        (paramiko.SSHException("channel closed"), {}),
    ],
)
def test_looks_for_the_nearest_folder(
    answer: Response,
    nearest: dict[VolumeSlug, str],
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
