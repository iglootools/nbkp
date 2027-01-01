"""Tests for forge syncs and services in the config."""

from typing import Any

import pydantic
import pytest

from nbkp.config import (
    Config,
    ConfigValidationErrorKind,
    ForgeService,
    ServiceSlug,
    SyncSlug,
)
from nbkp.config.output import format_validation_problem


def _raw(
    sync: dict[str, Any] | None = None,
    service: dict[str, Any] | None = None,
    volume: str = "here",
) -> dict[str, Any]:
    return {
        "ssh-endpoints": {"nas": {"host": "nas.local"}},
        "volumes": {
            "here": {"type": "local", "path": "/here"},
            "there": {"type": "remote", "ssh-endpoint": "nas", "path": "/there"},
        },
        "services": {
            "hub": {"type": "github", "credential-id": "t", **(service or {})},
        },
        "sync-endpoints": {"mirrors": {"volume": volume}},
        "syncs": {
            "s": {
                "type": "forge",
                "service": "hub",
                "destination": "mirrors",
                **(sync or {}),
            },
        },
    }


def _problem(raw: dict[str, Any]) -> tuple[str, str]:
    with pytest.raises(pydantic.ValidationError) as caught:
        Config.model_validate(raw)
    [error] = caught.value.errors()
    if error["type"] not in {kind.value for kind in ConfigValidationErrorKind}:
        return error["type"], error["msg"]
    kind = ConfigValidationErrorKind(error["type"])
    return kind, format_validation_problem(kind, error.get("ctx", {}))


def test_the_credential_is_the_services() -> None:
    config = Config.model_validate(_raw())
    assert config.credential_ids_of(config.syncs[SyncSlug("s")]) == ("t",)


def test_an_unknown_service_is_refused() -> None:
    kind, message = _problem(_raw({"service": "typo"}))
    assert kind == ConfigValidationErrorKind.UNKNOWN_REFERENCE
    assert "unknown service 'typo'" in message


def test_without_a_token_the_owners_must_be_named() -> None:
    kind, _ = _problem(_raw(service={"credential-id": None}))
    assert kind == ConfigValidationErrorKind.FORGE_WHOSE_REPOSITORIES
    Config.model_validate(_raw({"owners": ["a"]}, service={"credential-id": None}))


def test_a_flat_layout_takes_one_owner() -> None:
    """Two owners may have repositories of the same name."""
    kind, _ = _problem(_raw({"layout": "flat", "owners": ["a", "b"]}))
    assert kind == ConfigValidationErrorKind.FORGE_FLAT_OWNERS
    Config.model_validate(_raw({"layout": "flat", "owners": ["a"]}))
    Config.model_validate(_raw({"layout": "flat"}))


def test_the_token_reaches_a_remote_host_only_when_allowed() -> None:
    https = {"protocol": "https"}
    kind, message = _problem(_raw(https, volume="there"))
    assert kind == ConfigValidationErrorKind.CREDENTIALS_ON_REMOTE
    assert "'t'" in message
    Config.model_validate(_raw({**https, "allow-remote": True}, volume="there"))


def test_over_ssh_the_token_stays_here() -> None:
    config = Config.model_validate(_raw(volume="there"))
    assert config.credential_ids_of(config.syncs[SyncSlug("s")]) == ("t",)
    assert config.host_credential_ids_of(config.syncs[SyncSlug("s")]) == ()


@pytest.mark.parametrize(
    ("sync", "service"),
    [
        ({"source": "mirrors"}, {}),
        ({"owners": ["../a"]}, {}),
        ({"owners": ["a/../b"]}, {"type": "gitlab"}),
        ({"protocol": "http"}, {}),
        # The token would travel in clear, or elsewhere than the server.
        ({}, {"url": "http://github.example.com"}),
        ({}, {"url": "http://localhost.example.com"}),
        ({}, {"url": "http://127.0.0.1@example.com"}),
        ({}, {"url": "https://me:secret@github.example.com"}),
        ({}, {"url": "https://github.example.com/path"}),
        # ssh would take these for options.
        ({}, {"ssh-url": "ssh://-oProxyCommand=x@git.example.com"}),
        ({}, {"ssh-url": "ssh://git@-oProxyCommand=x"}),
        ({}, {"ssh-url": "git@git.example.com"}),
    ],
)
def test_a_wrong_field_is_refused(
    sync: dict[str, Any],
    service: dict[str, Any],
) -> None:
    _problem(_raw(sync, service))


def test_a_service_no_sync_uses_is_reported() -> None:
    raw = _raw()
    raw["services"]["spare"] = {"type": "github"}
    assert Config.model_validate(raw).orphan_services() == ["spare"]


@pytest.mark.parametrize(
    ("service", "expected"),
    [
        ({}, "git@github.com:me/mine.git"),
        ({"url": "https://Git.example.com:8443"}, "git@git.example.com:me/mine.git"),
        (
            {"ssh-url": "ssh://forge@ssh.example.com:2222"},
            "ssh://forge@ssh.example.com:2222/me/mine.git",
        ),
    ],
)
def test_git_signs_in_over_ssh_where_the_service_says(
    service: dict[str, Any],
    expected: str,
) -> None:
    hub = Config.model_validate(_raw(service=service)).services[ServiceSlug("hub")]
    assert isinstance(hub, ForgeService)
    assert hub.ssh_repository_url("me/mine") == expected


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1"])
def test_a_server_on_this_computer_needs_no_tls(host: str) -> None:
    Config.model_validate(_raw(service={"url": f"http://{host}:3000"}))


def test_a_forgejo_server_has_no_default_address() -> None:
    kind, _ = _problem(_raw(service={"type": "forgejo"}))
    assert kind == "missing"


def test_only_gitlab_has_groups_inside_groups() -> None:
    nested = {"owners": ["group/subgroup"]}
    kind, message = _problem(_raw(nested))
    assert kind == ConfigValidationErrorKind.FORGE_NESTED_OWNER
    assert "'group/subgroup'" in message
    Config.model_validate(_raw(nested, service={"type": "gitlab"}))
