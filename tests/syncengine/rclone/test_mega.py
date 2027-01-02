"""Tests for asking whether MEGA can be reached."""

import subprocess
from functools import partial

import pytest

from nbkp.config import (
    Config,
    LocalVolume,
    RcloneService,
    RcloneSyncConfig,
    RemoteVolume,
    SshEndpoint,
    SyncEndpoint,
    Volume,
)
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.syncengine.rclone.check import check_service
from nbkp.syncengine.rclone.mega import MegaReachability
from nbkp.syncengine.service import ServiceState
from tests.fakes import FakeCommandRunner, completed
from tests.rclone_config import sentinel_of

_FROM_MEGACMD = "Host: 127.0.0.1:4443\nServer: MEGAsdk"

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
        ("net/http: timeout awaiting response headers", False),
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


def test_each_gateway_is_asked_once() -> None:
    writes: list[str] = []
    mega = MegaReachability()

    def write(gateway: str) -> subprocess.CompletedProcess[str]:
        writes.append(gateway)
        return completed(1, stderr="no such host" if gateway == "away" else "")

    answers = [
        mega.answers_through(gateway, _HERE, {}, partial(write, gateway))
        for gateway in ("nas:4443", "away", "nas:4443", "away")
    ]

    assert answers == [True, False, True, False]
    assert writes == ["nas:4443", "away"]


def test_every_question_is_asked_where_the_sync_runs() -> None:
    """That host may reach what this one does not, and the other way around."""
    sync = RcloneSyncConfig(slug="s", destination="cloud", source="data", path="")
    config = Config(
        ssh_endpoints={"nas": SshEndpoint(slug="nas", host="nas.local")},
        volumes=_VOLUMES,
        services={
            "cloud": RcloneService(slug="cloud", type="rclone", remote="photos"),
        },
        sync_endpoints={"data": SyncEndpoint(slug="data", volume="a")},
        syncs={"s": sync},
    )
    run = (
        FakeCommandRunner()
        .on("rclone", returns=completed(1, stderr="no such host"))
        .on("sh", returns=completed(0, sentinel_of("s"), _FROM_MEGACMD))
    )

    answer = check_service(sync, config, _ENDPOINTS, credential_fn=None, run=run)

    assert answer.state is ServiceState.NO_ANSWER
    assert [call.volume.slug for call in run.calls] == ["a", "a"]
