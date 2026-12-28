"""Tests for asking whether MEGA can be reached."""

import pytest

from nbkp.config import Config, LocalVolume, RemoteVolume, SshEndpoint, Volume
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.syncengine.rclone.mega import MegaReachability
from tests.fakes import FakeCommandRunner, completed

_HERE = LocalVolume(slug="here", path="/here")
_VOLUMES: dict[str, Volume] = {
    "here": _HERE,
    "a": RemoteVolume(slug="a", ssh_endpoint="nas", path="/a"),
    "b": RemoteVolume(slug="b", ssh_endpoint="nas", path="/b"),
}
_ENDPOINTS = resolve_all_endpoints(
    Config(
        ssh_endpoints={"nas": SshEndpoint(slug="nas", host="nas.local")},
        volumes=_VOLUMES,
    ),
)


@pytest.mark.parametrize(
    ("message", "answers"),
    [
        ("dial tcp: lookup g.api.mega.co.nz: no such host", False),
        ("HTTP Error: 503 Service Unavailable", False),
        ("can't parse content type", True),
        ("", True),
    ],
)
def test_only_the_message_tells(message: str, *, answers: bool) -> None:
    run = FakeCommandRunner().on("rclone", returns=completed(1, stderr=message))
    assert MegaReachability().answers(_HERE, {}, run) is answers


def test_each_host_is_asked_once() -> None:
    run = FakeCommandRunner()
    mega = MegaReachability()

    for volume in (*_VOLUMES.values(), *_VOLUMES.values()):
        mega.answers(volume, _ENDPOINTS, run)

    assert [call.volume.slug for call in run.calls] == ["here", "a"]
