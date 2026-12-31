"""Tests for `hosts setup`."""

import json
from pathlib import Path

import pytest

from nbkp.config import (
    CommandSyncConfig,
    Config,
    LocalVolume,
    RemoteVolume,
    SshEndpoint,
    SyncEndpoint,
)
from nbkp.mountengine.udisks.auth import UdisksFeature, generate_polkit_rules
from tests.fixtures.disks import encrypted_volume
from tests.fixtures.hosts_cli import invoke_hosts, two_hosts


def test_every_host_is_shown_with_its_steps(tmp_path: Path) -> None:
    result = invoke_hosts(tmp_path, two_hosts(), "setup")

    assert result.exit_code == 0, result.output
    local, nas = result.stdout.split("nas ─")
    assert local.startswith("localhost ─")
    for shown in (local, nas):
        assert "1. Install what the volumes and the syncs need" in shown
        assert "Write this to /etc/polkit-1/rules.d/50-nbkp.rules:" in shown
    # As it is, so that it can be copied.
    rules = generate_polkit_rules({"alice": [UdisksFeature.DISK_IMAGE]})
    assert rules.strip() in nas


def test_only_the_chosen_host_is_shown(tmp_path: Path) -> None:
    """The user comes from the SSH config, as it does when nbkp connects."""
    (tmp_path / ".ssh").mkdir()
    (tmp_path / ".ssh" / "config").write_text("Host nas\n  User backup\n")

    result = invoke_hosts(tmp_path, two_hosts(), "setup", "--host", "nas")

    assert result.exit_code == 0, result.output
    assert "localhost ─" not in result.stdout
    rules = generate_polkit_rules({"backup": [UdisksFeature.DISK_IMAGE]})
    assert rules.strip() in result.stdout


def test_the_distribution_can_be_chosen(tmp_path: Path) -> None:
    config = Config(volumes={"enc": encrypted_volume()})
    shown = invoke_hosts(tmp_path, config, "setup", "--distro", "fedora").stdout
    assert "dnf install" in shown
    assert "apt" not in shown
    assert invoke_hosts(tmp_path, config, "setup", "--distro", "arch").exit_code == 2


def test_json_has_the_rules_of_every_host(tmp_path: Path) -> None:
    result = invoke_hosts(tmp_path, two_hosts(), "setup", "-o", "json")

    assert result.exit_code == 0, result.output
    [local, nas] = json.loads(result.stdout)["hosts"]
    assert local["host"] == "localhost"
    assert nas["ssh_endpoints"] == ["nas"]
    assert nas["users"] == ["alice"]
    [rule] = nas["rules"]
    assert rule["path"] == "/etc/polkit-1/rules.d/50-nbkp.rules"
    assert "loop-setup" in rule["content"]
    assert "loop-setup" not in local["rules"][0]["content"]
    assert rule["content"].strip() in nas["script"]
    assert nas["command"] is None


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
    result = invoke_hosts(tmp_path, two_hosts(), "setup", "-o", "json", *options)

    assert result.exit_code == 0, result.output
    assert [h["users"] for h in json.loads(result.stdout)["hosts"]] == expected


@pytest.mark.parametrize(
    "args",
    [["bob"], ["=bob"], ["nas="], ["nsa=bob"], ["nas=ann", "nas=bob"]],
)
def test_a_user_that_fits_no_host_is_refused(tmp_path: Path, args: list[str]) -> None:
    options = [option for value in args for option in ("--user", value)]
    assert invoke_hosts(tmp_path, two_hosts(), "setup", *options).exit_code == 2


def test_an_unknown_host_is_refused(tmp_path: Path) -> None:
    result = invoke_hosts(tmp_path, two_hosts(), "setup", "--host", "nsa")

    assert result.exit_code == 2
    assert "nsa" in result.stderr


class TestParts:
    def _config(self) -> Config:
        """Return the two hosts, where the NAS also has a volume of its own."""
        hosts = two_hosts()
        return hosts.model_copy(
            update={
                "volumes": {
                    **hosts.volumes,
                    "data": RemoteVolume(slug="data", ssh_endpoint="nas", path="/data"),
                },
                "sync_endpoints": {"db": SyncEndpoint(slug="db", volume="data")},
                "syncs": {
                    "c": CommandSyncConfig(
                        slug="c",
                        source="db",
                        command=["sqlite3"],
                        requires=["restic"],
                    ),
                },
            },
        )

    def test_the_packages_can_be_installed_alone(self, tmp_path: Path) -> None:
        """With what the syncs of a volume that udisks does not mount need."""
        args = ("--host", "nas", "--no-write-conf")
        result = invoke_hosts(tmp_path, self._config(), "setup", *args)

        assert result.exit_code == 0, result.output
        assert "sudo apt install udisks2 polkitd sqlite3\n" in result.stdout
        assert "50-nbkp.rules" not in result.stdout
        assert "nas has these, which nbkp knows no package for: restic" in result.stderr

    def test_the_configuration_can_be_written_alone(self, tmp_path: Path) -> None:
        args = ("--host", "nas", "--no-install-apps")
        result = invoke_hosts(tmp_path, self._config(), "setup-script", *args)

        assert result.exit_code == 0, result.output
        assert "50-nbkp.rules" in result.stdout
        assert "apt-get" not in result.stdout
        assert result.stderr == ""

    def test_leaving_both_out_is_refused(self, tmp_path: Path) -> None:
        neither = ("--no-install-apps", "--no-write-conf")
        result = invoke_hosts(tmp_path, self._config(), "setup", *neither)
        assert result.exit_code == 2
        assert "nothing to set up" in result.stderr

    def test_optional_tools_are_added(self, tmp_path: Path) -> None:
        args = ("--host", "nas", "--with-drive-tools", "--with-console-helpers")
        result = invoke_hosts(tmp_path, self._config(), "setup", *args)

        assert result.exit_code == 0, result.output
        drive_tools = "cryptsetup gdisk btrfs-progs xfsprogs exfatprogs"
        assert f"sqlite3 {drive_tools} tmux htop ncdu\n" in result.stdout
        assert "50-nbkp.rules" in result.stdout

    def test_optional_tools_are_packages(self, tmp_path: Path) -> None:
        args = ("--no-install-apps", "--with-console-helpers")
        result = invoke_hosts(tmp_path, self._config(), "setup", *args)
        assert result.exit_code == 2
        assert "leaves out the packages" in result.stderr

    def test_json_names_the_programs_without_a_package(self, tmp_path: Path) -> None:
        result = invoke_hosts(tmp_path, self._config(), "setup", "-o", "json")

        assert result.exit_code == 0, result.output
        hosts = json.loads(result.stdout)["hosts"]
        assert [h["unpackaged_programs"] for h in hosts] == [[], ["restic"]]


def test_a_config_without_volumes_has_no_host(tmp_path: Path) -> None:
    result = invoke_hosts(tmp_path, Config(), "setup")

    assert result.exit_code == 0
    assert result.stdout == ""
    assert "The config has no volume on a Linux host." in result.stderr


class TestWithoutUdisks:
    """A host whose volumes are folders, which only needs the tools of its syncs."""

    def _config(self, *, syncs: bool = True) -> Config:
        volumes = {
            "docs": LocalVolume(slug="docs", path="/home/alice/docs"),
            "data": RemoteVolume(slug="data", ssh_endpoint="nas", path="/data"),
        }
        sync = CommandSyncConfig(slug="c", source="db", command=["sqlite3"])
        return Config(
            ssh_endpoints={"nas": SshEndpoint(slug="nas", host="nas")},
            volumes=volumes,
            sync_endpoints={"db": SyncEndpoint(slug="db", volume="data")},
            syncs={"c": sync} if syncs else {},
        )

    def test_only_the_tools_are_installed(self, tmp_path: Path) -> None:
        args = ("--host", "nas", "--distro", "debian")
        result = invoke_hosts(tmp_path, self._config(), "setup", *args)

        assert result.exit_code == 0, result.output
        assert "sudo apt install sqlite3\n" in result.stdout
        assert "udisks2" not in result.stdout
        assert "polkit" not in result.stdout
        assert result.stderr == ""

    def test_there_is_nothing_to_configure(self, tmp_path: Path) -> None:
        args = ("--host", "nas", "--no-install-apps")
        result = invoke_hosts(tmp_path, self._config(), "setup-script", *args)

        assert result.exit_code == 0, result.output
        assert result.stdout == ""
        assert result.stderr == "nas has nothing to set up.\n"

    def test_json_has_no_rule(self, tmp_path: Path) -> None:
        args = ("--host", "nas", "--no-install-apps", "-o", "json")
        result = invoke_hosts(tmp_path, self._config(), "setup", *args)

        [nas] = json.loads(result.stdout)["hosts"]
        assert (nas["rules"], nas["users"], nas["script"]) == ([], [], None)

    def test_a_user_is_refused(self, tmp_path: Path) -> None:
        args = ("--user", "nas=bob")
        result = invoke_hosts(tmp_path, self._config(), "setup", *args)
        assert result.exit_code == 2

    @pytest.mark.parametrize(
        ("platform", "expected"),
        [("linux", ["localhost", "nas"]), ("darwin", ["nas"])],
    )
    def test_a_mac_that_runs_nbkp_is_left_out(
        self,
        tmp_path: Path,
        platform: str,
        expected: list[str],
    ) -> None:
        result = invoke_hosts(
            tmp_path,
            self._config(),
            "setup",
            "-o",
            "json",
            platform=platform,
        )
        hosts = json.loads(result.stdout)["hosts"]
        assert [host["host"] for host in hosts] == expected

    def test_says_that_there_are_no_syncs_yet(self, tmp_path: Path) -> None:
        config = self._config(syncs=False)
        result = invoke_hosts(tmp_path, config, "setup")

        assert result.exit_code == 0, result.output
        assert "sudo apt install rsync\n" in result.stdout
        assert "The config has no syncs yet" in result.stderr
        only_conf = invoke_hosts(tmp_path, config, "setup", "--no-install-apps")
        assert "no syncs yet" not in only_conf.stderr
