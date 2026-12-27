"""Tests for `disks setup-auth`."""

import json
from pathlib import Path

import pytest
import yaml
from typer.testing import Result

from nbkp.cli import app
from nbkp.config import (
    Config,
    RemoteVolume,
    SshEndpoint,
    UdisksMountConfig,
)
from nbkp.mountengine.udisks.auth import UdisksFeature, generate_polkit_rules
from tests.fakes import fake_runtime
from tests.fixtures.cli import runner
from tests.fixtures.disks import encrypted_volume

_UUID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


def _two_hosts() -> Config:
    return Config(
        ssh_endpoints={"nas": SshEndpoint(slug="nas", host="nas")},
        volumes={
            "enc": encrypted_volume(),
            "image": RemoteVolume(
                slug="image",
                ssh_endpoint="nas",
                mount=UdisksMountConfig(device_uuid=_UUID, image="/srv/docs.img"),
            ),
        },
    )


def _invoke(
    tmp_path: Path,
    config: Config,
    *args: str,
) -> Result:
    # Without the unset keys: `user: null` would win over the SSH config.
    dumped = config.model_dump(mode="json", by_alias=True, exclude_none=True)
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(dumped))
    return runner.invoke(
        app,
        ["disks", "setup-auth", "-c", str(tmp_path / "config.yaml"), *args],
        obj=fake_runtime(
            local_user="alice",
            home=tmp_path,
        ),
    )


def test_every_host_is_shown_with_its_steps(tmp_path: Path) -> None:
    result = _invoke(tmp_path, _two_hosts())

    assert result.exit_code == 0, result.output
    local, nas = result.stdout.split("nas ─")
    assert local.startswith("localhost ─")
    for shown in (local, nas):
        assert "1. Install what mounts the volumes" in shown
        assert "Write this to /etc/polkit-1/rules.d/50-nbkp.rules:" in shown
    # As it is, so that it can be copied.
    rules = generate_polkit_rules({"alice": [UdisksFeature.DISK_IMAGE]})
    assert rules.strip() in nas


def test_only_the_chosen_host_is_shown(tmp_path: Path) -> None:
    """The user comes from the SSH config, as it does when nbkp connects."""
    (tmp_path / ".ssh").mkdir()
    (tmp_path / ".ssh" / "config").write_text("Host nas\n  User backup\n")

    result = _invoke(tmp_path, _two_hosts(), "--host", "nas")

    assert result.exit_code == 0, result.output
    assert "localhost ─" not in result.stdout
    rules = generate_polkit_rules({"backup": [UdisksFeature.DISK_IMAGE]})
    assert rules.strip() in result.stdout


def test_the_distribution_can_be_chosen(tmp_path: Path) -> None:
    config = Config(volumes={"enc": encrypted_volume()})
    shown = _invoke(tmp_path, config, "--distro", "fedora").stdout
    assert "dnf install" in shown
    assert "apt" not in shown
    assert _invoke(tmp_path, config, "--distro", "arch").exit_code == 2


def test_json_has_the_rules_of_every_host(tmp_path: Path) -> None:
    result = _invoke(tmp_path, _two_hosts(), "-o", "json")

    assert result.exit_code == 0, result.output
    [local, nas] = json.loads(result.stdout)["hosts"]
    assert local["host"] == "localhost"
    assert nas["ssh_endpoints"] == ["nas"]
    assert nas["users"] == ["alice"]
    [rule] = nas["rules"]
    assert rule["path"] == "/etc/polkit-1/rules.d/50-nbkp.rules"
    assert "loop-setup" in rule["content"]
    assert "loop-setup" not in local["rules"][0]["content"]


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["nas=bob"], [["alice"], ["bob"]]),
        (["nas=bob", "localhost=ann"], [["ann"], ["bob"]]),
    ],
)
def test_the_user_of_a_host_can_be_given(
    tmp_path: Path,
    args: list[str],
    expected: list[list[str]],
) -> None:
    options = [option for value in args for option in ("--user", value)]
    result = _invoke(tmp_path, _two_hosts(), "-o", "json", *options)

    assert result.exit_code == 0, result.output
    assert [h["users"] for h in json.loads(result.stdout)["hosts"]] == expected


@pytest.mark.parametrize(
    "args",
    [["bob"], ["=bob"], ["nas="], ["nsa=bob"], ["nas=ann", "nas=bob"]],
)
def test_a_user_that_fits_no_host_is_refused(tmp_path: Path, args: list[str]) -> None:
    options = [option for value in args for option in ("--user", value)]
    assert _invoke(tmp_path, _two_hosts(), *options).exit_code == 2


def test_an_unknown_host_is_refused(tmp_path: Path) -> None:
    result = _invoke(tmp_path, _two_hosts(), "--host", "nsa")

    assert result.exit_code == 2
    assert "nsa" in result.stderr


def test_a_config_without_udisks_needs_no_rule(tmp_path: Path) -> None:
    result = _invoke(tmp_path, Config())

    assert result.exit_code == 0
    assert result.stdout == ""
    assert "No volume uses the udisks mount engine." in result.stderr
