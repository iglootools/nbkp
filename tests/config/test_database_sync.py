"""Tests for database syncs and services in the config."""

from typing import Any

import pydantic
import pytest

from nbkp.config import Config, ConfigValidationErrorKind, SyncSlug
from nbkp.config.output import format_validation_problem


def _raw(sync: dict[str, Any], volume: str = "here", **out: object) -> dict[str, Any]:
    return {
        "ssh-endpoints": {"nas": {"host": "nas.local"}},
        "volumes": {
            "here": {"type": "local", "path": "/here"},
            "there": {"type": "remote", "ssh-endpoint": "nas", "path": "/there"},
        },
        "services": {
            "db": {"type": "postgresql", "user": "me", "credential-id": "p"},
            "cloud": {"type": "rclone", "remote": "b2"},
        },
        "sync-endpoints": {
            "apps": {"volume": volume, "subdir": "apps"},
            "dumps": {"volume": volume, "subdir": "dumps", **out},
        },
        "syncs": {"s": {"type": "database", "destination": "dumps", **sync}},
    }


def _problem(raw: dict[str, Any]) -> tuple[str, str]:
    with pytest.raises(pydantic.ValidationError) as caught:
        Config.model_validate(raw)
    [error] = caught.value.errors()
    if error["type"] not in {kind.value for kind in ConfigValidationErrorKind}:
        return error["type"], error["msg"]
    kind = ConfigValidationErrorKind(error["type"])
    return kind, format_validation_problem(kind, error.get("ctx", {}))


@pytest.mark.parametrize(
    ("sync", "credential_ids"),
    [
        ({"service": "db"}, ("p",)),
        ({"service": "db", "databases": ["a b"]}, ("p",)),
        ({"source": "apps", "databases": ["x/app.db"]}, ()),
    ],
)
def test_it_dumps_a_server_or_files(
    sync: dict[str, Any],
    credential_ids: tuple[str, ...],
) -> None:
    config = Config.model_validate(_raw(sync))
    assert config.credential_ids_of(config.syncs[SyncSlug("s")]) == credential_ids


@pytest.mark.parametrize(
    "sync",
    [{}, {"service": "db", "source": "apps", "databases": ["a"]}, {"source": "apps"}],
)
def test_what_to_dump_must_be_clear(sync: dict[str, Any]) -> None:
    kind, message = _problem(_raw(sync))
    assert kind == ConfigValidationErrorKind.DATABASE_WHAT_TO_DUMP
    assert "'s'" in message


@pytest.mark.parametrize(
    "sync",
    [
        *({"service": "db", "databases": [name]} for name in ("a/b", ".nbkp-dst")),
        *(
            {"source": "apps", "databases": [name]}
            for name in ("/etc/app.db", "../app.db", "a//b", "a/")
        ),
    ],
)
def test_a_dump_stays_below_the_destination(sync: dict[str, Any]) -> None:
    kind, message = _problem(_raw(sync))
    assert kind == ConfigValidationErrorKind.INVALID_DATABASE_NAME
    assert repr(sync["databases"][0]) in message


def test_the_service_must_be_a_database() -> None:
    kind, _ = _problem(_raw({"service": "cloud"}))
    assert kind == ConfigValidationErrorKind.SERVICE_TYPE


def test_the_password_reaches_a_remote_host_only_when_allowed() -> None:
    kind, _ = _problem(_raw({"service": "db"}, "there"))
    assert kind == ConfigValidationErrorKind.CREDENTIALS_ON_REMOTE
    Config.model_validate(_raw({"service": "db", "allow-remote": True}, "there"))


def test_hard_link_snapshots_are_accepted() -> None:
    """Each dump is a new file, renamed into place: nothing is edited."""
    raw = _raw({"service": "db"}, snapshots={"engine": "hard-link"})
    assert Config.model_validate(raw).syncs[SyncSlug("s")].destination == "dumps"
