"""
Tests for `disks status`.

Against a host whose answers a FakeCommandRunner scripts, through an injected runtime.
"""

import json
from pathlib import Path

from nbkp.cli import app
from nbkp.config import (
    Config,
    LocalVolume,
    RemoteVolume,
    SshEndpoint,
    UdisksMountConfig,
    VolumeSlug,
)
from nbkp.config.testkit import write_config
from nbkp.disks.attached import hosts_still_to_read, hosts_to_list
from nbkp.disks.status import VolumeStatus, VolumeStatusKind
from nbkp.remote.resolution import resolve_all_endpoints
from tests.fakes import FakeCommandRunner, completed, fake_runtime
from tests.fixtures.cli import runner
from tests.fixtures.disks import UUID, encrypted_volume

_PLAIN_UUID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


def _mount_config_for_status() -> Config:
    """Config with volumes that have mount config."""
    return Config(
        volumes={
            "encrypted-drive": encrypted_volume("/mnt/encrypted").model_copy(
                update={"slug": "encrypted-drive"},
            ),
            "plain-drive": LocalVolume(
                slug="plain-drive",
                path="/mnt/plain",
                mount=UdisksMountConfig(device_uuid=_PLAIN_UUID),
            ),
            "no-mount": LocalVolume(slug="no-mount", path="/home/user"),
        },
    )


def _host() -> FakeCommandRunner:
    """``encrypted-drive`` unlocked but not mounted; ``plain-drive`` mounted."""
    return (
        FakeCommandRunner()
        .on("lsblk", "--json", returns=completed(stdout='{"blockdevices": []}'))
        .on("lsblk", returns=completed(stdout=f"sdb part\nluks-{UUID} crypt\n"))
        .on("findmnt", "--source", f"/dev/mapper/luks-{UUID}", returns=completed(1))
        .on(
            "findmnt",
            "--source",
            f"/dev/disk/by-uuid/{_PLAIN_UUID}",
            returns=completed(stdout="/dev/sdc1 /mnt/plain\n"),
        )
    )


def _status(
    config_path: Path,
    *args: str,
    run: FakeCommandRunner | None = None,
) -> tuple[int, str]:
    result = runner.invoke(
        app,
        ["disks", "status", "--config", str(config_path), *args],
        obj=fake_runtime(run=run if run is not None else _host()),
    )
    return result.exit_code, result.output


class TestVolumesStatusCommand:
    def test_json_output(self, tmp_path: Path) -> None:
        exit_code, output = _status(
            write_config(tmp_path, _mount_config_for_status()),
            "-o",
            "json",
        )

        assert exit_code == 0
        data = json.loads(output)["volumes"]
        assert len(data) == 3
        assert data[0]["volume"] == "encrypted-drive"
        assert data[0]["device_present"] is True
        assert data[0]["unlocked"] is True
        assert data[0]["mounted"] is False
        assert data[1]["volume"] == "plain-drive"
        assert data[1]["mounted"] is True
        assert data[2]["volume"] == "no-mount"
        assert data[2]["status"] == "not-managed"
        assert data[2]["device_present"] is None
        assert data[2]["mounted"] is None

    def test_human_output(self, tmp_path: Path) -> None:
        exit_code, output = _status(write_config(tmp_path, _mount_config_for_status()))

        assert exit_code == 0
        assert "Volume Mount Status" in output

    def test_unreachable_volume(self, tmp_path: Path) -> None:
        unreachable = FakeCommandRunner().on("test", returns=OSError("timed out"))

        exit_code, output = _status(
            write_config(tmp_path, _mount_config_for_status()),
            "-o",
            "json",
            "--volume",
            "plain-drive",
            run=unreachable,
        )

        assert exit_code == 0
        [entry] = json.loads(output)["volumes"]
        assert entry == {
            "volume": "plain-drive",
            "status": "unreachable",
            "error": "timed out",
            "device_present": None,
            "attached": None,
            "unlocked": None,
            "mounted": None,
        }

    def test_missing_local_tool_is_not_unreachable(self, tmp_path: Path) -> None:
        no_test = FakeCommandRunner().on(
            "test",
            returns=FileNotFoundError(2, "No such file or directory", "test"),
        )

        exit_code, output = _status(
            write_config(tmp_path, _mount_config_for_status()),
            "-o",
            "json",
            "--volume",
            "plain-drive",
            run=no_test,
        )

        assert exit_code == 0
        [entry] = json.loads(output)["volumes"]
        assert (entry["status"], entry["missing_tool"]) == (
            "tool-not-installed",
            "test",
        )

    def test_name_filter(self, tmp_path: Path) -> None:
        run = _host()

        exit_code, output = _status(
            write_config(tmp_path, _mount_config_for_status()),
            "-o",
            "json",
            "--volume",
            "encrypted-drive",
            run=run,
        )

        assert exit_code == 0
        data = json.loads(output)["volumes"]
        assert [entry["volume"] for entry in data] == ["encrypted-drive"]
        assert not any(_PLAIN_UUID in " ".join(cmd) for cmd in run.commands)

    def test_no_mount_config(self, tmp_path: Path) -> None:
        config = Config(volumes={"plain": LocalVolume(slug="plain", path="/home/user")})

        exit_code, output = _status(write_config(tmp_path, config), "-o", "json")

        assert exit_code == 0
        data = json.loads(output)["volumes"]
        assert [(e["volume"], e["status"]) for e in data] == [("plain", "not-managed")]

    def test_location_excluded_volume_not_probed(self, tmp_path: Path) -> None:
        config_path = write_config(
            tmp_path,
            Config(
                ssh_endpoints={
                    "nas": SshEndpoint(slug="nas", host="nas.lan", location="home"),
                },
                volumes={
                    "nas-drive": RemoteVolume(
                        slug="nas-drive",
                        ssh_endpoint="nas",
                        path="/mnt/nas-drive",
                        mount=UdisksMountConfig(device_uuid=_PLAIN_UUID),
                    ),
                },
            ),
        )
        run = _host()

        exit_code, output = _status(config_path, "-o", "json", "-L", "home", run=run)

        assert exit_code == 0
        # The disks of this machine are read, and nothing on the host.
        assert all(call.endpoint is None for call in run.calls)
        data = json.loads(output)["volumes"]
        assert len(data) == 1
        assert (data[0]["volume"], data[0]["status"]) == (
            "nas-drive",
            "location-excluded",
        )
        assert data[0]["mounted"] is None

    def test_named_volumes_are_shown_alone(self, tmp_path: Path) -> None:
        run = _host()

        _, output = _status(
            write_config(tmp_path, _mount_config_for_status()),
            *("-o", "json", "--volume", "plain-drive"),
            run=run,
        )

        assert json.loads(output)["hosts"] == []
        assert not any(cmd[:2] == ["lsblk", "--json"] for cmd in run.commands)

    def test_a_host_leaves_out_the_volumes_of_the_others(self, tmp_path: Path) -> None:
        config_path = write_config(tmp_path, _config_with_a_nas("nas-lan"))

        _, output = _status(config_path, "-o", "json", "--host", "nas-lan")

        answer = json.loads(output)
        assert [entry["volume"] for entry in answer["volumes"]] == ["nas-drive"]
        assert [host["hosts"] for host in answer["hosts"]] == [["nas-lan"]]


def _config_with_a_nas(*endpoints: str) -> Config:
    """Return a config whose drive is on a host that *endpoints* lead to."""
    return Config(
        ssh_endpoints={
            name: SshEndpoint(slug=name, host=f"{name}.example.com")
            for name in endpoints
        },
        volumes={
            "home": LocalVolume(slug="home", path="/home/user"),
            "nas-drive": RemoteVolume(
                slug="nas-drive",
                ssh_endpoint=endpoints[0],
                ssh_endpoints=list(endpoints),
                mount=UdisksMountConfig(device_uuid=_PLAIN_UUID),
            ),
        },
    )


class TestHostsStillToRead:
    @staticmethod
    def _left(kind: VolumeStatusKind, *asked: str) -> list[str]:
        config = _config_with_a_nas("nas-lan", "nas-wan")
        engines = hosts_to_list(config, platform="linux")
        return [
            *hosts_still_to_read(
                {h: e for h, e in engines.items() if not asked or h in asked},
                config,
                resolve_all_endpoints(config),
                [VolumeStatus(VolumeSlug("nas-drive"), kind)],
            ),
        ]

    def test_another_endpoint_of_the_same_host_is_left_out(self) -> None:
        assert self._left(VolumeStatusKind.PROBED) == ["localhost", "nas-lan"]

    def test_a_host_that_was_away_is_not_tried_again(self) -> None:
        assert self._left(VolumeStatusKind.UNREACHABLE) == ["localhost"]

    def test_an_endpoint_that_was_asked_for_is_read(self) -> None:
        assert self._left(VolumeStatusKind.PROBED, "nas-wan") == ["nas-wan"]
