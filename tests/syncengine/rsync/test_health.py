"""Tests for nbkp.syncengine.rsync.health: the check of a host's rsync version."""

from nbkp.config import Config, LocalVolume, RemoteVolume, SshEndpoint, VolumeSlug
from nbkp.remote.endpoints import ResolvedEndpoint, ResolvedEndpoints
from nbkp.syncengine.rsync.health import check_rsync_version, parse_rsync_version
from tests.fakes import FakeCommandRunner, completed


def _remote_config() -> tuple[RemoteVolume, Config]:
    server = SshEndpoint(slug="nas-server", host="nas.local")
    vol = RemoteVolume(slug="nas", ssh_endpoint="nas-server", path="/backup")
    return vol, Config(ssh_endpoints={"nas-server": server}, volumes={"nas": vol})


def _make_resolved(config: Config) -> ResolvedEndpoints:
    return {
        slug: ResolvedEndpoint(server=config.ssh_endpoints[vol.ssh_endpoint])
        for slug, vol in config.volumes.items()
        if isinstance(vol, RemoteVolume)
    }


class TestParseRsyncVersion:
    def test_gnu_rsync_3(self) -> None:
        output = (
            "rsync  version 3.2.7  protocol version 31\n"
            "Copyright (C) 1996-2022 by Andrew Tridgell\n"
        )
        assert parse_rsync_version(output) == (3, 2, 7)

    def test_gnu_rsync_3_0_0(self) -> None:
        output = "rsync  version 3.0.0  protocol version 30\n"
        assert parse_rsync_version(output) == (3, 0, 0)

    def test_gnu_rsync_2(self) -> None:
        output = "rsync  version 2.6.9  protocol version 29\n"
        assert parse_rsync_version(output) == (2, 6, 9)

    def test_version_zero_when_openrsync(self) -> None:
        output = "openrsync: protocol version 29\nrsync version 2.6.9 compatible\n"
        assert parse_rsync_version(output) == (0, 0, 0)

    def test_version_zero_when_output_empty(self) -> None:
        assert parse_rsync_version("") == (0, 0, 0)

    def test_version_zero_when_output_unrecognised(self) -> None:
        assert parse_rsync_version("not rsync\n") == (0, 0, 0)


def _rsync_answers(stdout: str, returncode: int = 0) -> FakeCommandRunner:
    return FakeCommandRunner().on(
        "rsync",
        "--version",
        returns=completed(returncode, stdout),
    )


class TestCheckRsyncVersionLocal:
    def test_new_enough(self) -> None:
        run = _rsync_answers("rsync  version 3.2.7  protocol version 31\n")
        vol = LocalVolume(slug="data", path="/mnt/data")
        assert check_rsync_version(vol, {}, run=run) is True
        assert run.commands == [["rsync", "--version"]]

    def test_too_old(self) -> None:
        run = _rsync_answers("rsync  version 2.6.9  protocol version 29\n")
        vol = LocalVolume(slug="data", path="/mnt/data")
        assert check_rsync_version(vol, {}, run=run) is False

    def test_version_rejected_when_openrsync(self) -> None:
        run = _rsync_answers(
            "openrsync: protocol version 29\nrsync version 2.6.9 compatible\n",
        )
        vol = LocalVolume(slug="data", path="/mnt/data")
        assert check_rsync_version(vol, {}, run=run) is False

    def test_command_failure(self) -> None:
        run = _rsync_answers("", returncode=1)
        vol = LocalVolume(slug="data", path="/mnt/data")
        assert check_rsync_version(vol, {}, run=run) is False

    def test_without_info_option(self) -> None:
        run = _rsync_answers("rsync  version 3.0.9  protocol version 30\n")
        vol = LocalVolume(slug="data", path="/mnt/data")
        assert check_rsync_version(vol, {}, run=run) is False

    def test_exactly_3_1_0(self) -> None:
        run = _rsync_answers("rsync  version 3.1.0  protocol version 31\n")
        vol = LocalVolume(slug="data", path="/mnt/data")
        assert check_rsync_version(vol, {}, run=run) is True


class TestCheckRsyncVersionRemote:
    def test_new_enough(self) -> None:
        run = _rsync_answers("rsync  version 3.2.7  protocol version 31\n")
        vol, config = _remote_config()
        resolved = _make_resolved(config)
        assert check_rsync_version(vol, resolved, run=run) is True
        assert run.calls[0].endpoint == resolved[VolumeSlug("nas")]

    def test_too_old(self) -> None:
        run = _rsync_answers("rsync  version 2.6.9  protocol version 29\n")
        vol, config = _remote_config()
        resolved = _make_resolved(config)
        assert check_rsync_version(vol, resolved, run=run) is False
