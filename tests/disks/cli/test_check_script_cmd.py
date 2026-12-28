"""Tests for `disks check-script`."""

import json
import subprocess
from pathlib import Path

from nbkp.cli import app
from nbkp.config import (
    Config,
    DriveConfig,
    LocalVolume,
    RemoteVolume,
    SshEndpoint,
    UdisksMountConfig,
)
from nbkp.config.testkit import write_config
from tests.disks.cli.drives import LOCKED, LUKS
from tests.fakes import FakeCommandRunner, fake_runtime
from tests.fixtures.cli import runner


def test_makes_the_same_checks(tmp_path: Path) -> None:
    drive = DriveConfig(disk="/dev/disk/by-id/usb-A", partition_label="it's mine")
    mount = UdisksMountConfig(device_uuid=LOCKED, encryption=LUKS, drive=drive)
    run = FakeCommandRunner()

    write_config(
        tmp_path,
        Config(volumes={"drive": LocalVolume(slug="drive", mount=mount)}),
    )

    result = runner.invoke(
        app,
        ["disks", "check-script", "-c", str(tmp_path)],
        obj=fake_runtime(run=run),
    )

    assert result.exit_code == 0
    assert not run.calls
    assert f"device=/dev/disk/by-uuid/{LOCKED}" in result.stdout
    assert """same partition-label 'it'"'"'s mine'""" in result.stdout
    subprocess.run(["sh", "-n"], input=result.stdout, text=True, check=True)


def test_is_for_one_host(tmp_path: Path) -> None:
    mount = UdisksMountConfig(device_uuid=LOCKED, encryption=LUKS)
    nas = SshEndpoint(slug="nas", host="nas")
    write_config(
        tmp_path,
        Config(
            ssh_endpoints={"nas": nas},
            volumes={
                "here": LocalVolume(slug="here", mount=mount),
                "there": RemoteVolume(
                    slug="there",
                    ssh_endpoint="nas",
                    mount=mount,
                ),
            },
        ),
    )
    args = ["disks", "check-script", "-c", str(tmp_path)]

    both = runner.invoke(app, args, obj=fake_runtime())
    one = runner.invoke(app, [*args, "-v", "there"], obj=fake_runtime())
    as_json = runner.invoke(app, [*args, "-o", "json"], obj=fake_runtime())

    assert both.exit_code == 2
    assert "localhost, nas" in both.stderr
    assert "echo there\n" in one.stdout
    assert [h["host"] for h in json.loads(as_json.stdout)] == ["localhost", "nas"]
