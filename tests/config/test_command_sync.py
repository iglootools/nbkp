"""Tests for command syncs in the config: which are accepted, and why not."""

from typing import Any

import pydantic
import pytest

from nbkp.config import (
    CommandSyncConfig,
    Config,
    ConfigValidationErrorKind,
    SyncEndpointSlug,
    SyncSlug,
)
from nbkp.config.output import format_validation_problem


def _raw(sync: dict[str, Any], **endpoint: Any) -> dict[str, Any]:  # noqa: ANN401 -- raw YAML values
    """Return a raw config with *sync*, where *endpoint* sets fields of ``out``."""
    return {
        "ssh-endpoints": {"nas": {"host": "nas.local"}, "vps": {"host": "vps.example"}},
        "volumes": {
            "here": {"type": "local", "path": "/here"},
            "there": {"type": "remote", "ssh-endpoint": "nas", "path": "/there"},
            "elsewhere": {"type": "remote", "ssh-endpoint": "vps", "path": "/else"},
        },
        "sync-endpoints": {
            "in": {"volume": "here", "subdir": "in"},
            "out": {"volume": "here", "subdir": "out", **endpoint},
            "nas-in": {"volume": "there", "subdir": "in"},
            "nas-out": {"volume": "there", "subdir": "out"},
            "vps-out": {"volume": "elsewhere"},
        },
        "syncs": {"s": {"type": "command", "command": ["tool"], **sync}},
    }


def _problems(raw: dict[str, Any]) -> list[tuple[str, str]]:
    """Return the kind and the message of each validation error of *raw*."""
    with pytest.raises(pydantic.ValidationError) as caught:
        Config.model_validate(raw)
    return [
        (
            e["type"],
            format_validation_problem(
                ConfigValidationErrorKind(e["type"]),
                e.get("ctx", {}),
            ),
        )
        for e in caught.value.errors()
    ]


@pytest.mark.parametrize(
    "sync",
    [
        {"source": "in"},
        {"destination": "out"},
        {"source": "in", "destination": "out"},
        {"source": "nas-in", "destination": "nas-out"},
    ],
)
def test_one_endpoint_or_two_on_one_host_are_accepted(sync: dict[str, Any]) -> None:
    config = Config.model_validate(_raw(sync))
    assert isinstance(config.syncs[SyncSlug("s")], CommandSyncConfig)
    assert config.syncs[SyncSlug("s")].endpoint_slugs == tuple(sync.values())


def test_a_sync_without_a_type_runs_rsync() -> None:
    raw = _raw({})
    raw["syncs"] = {"s": {"source": "in", "destination": "out"}}
    assert Config.model_validate(raw).syncs[SyncSlug("s")].type == "rsync"


def test_no_endpoint_is_refused() -> None:
    [(kind, message)] = _problems(_raw({}))
    assert kind == ConfigValidationErrorKind.SYNC_WITHOUT_ENDPOINT
    assert message == "Sync 's' needs a source, a destination or both"


@pytest.mark.parametrize("field", ["command", "available-when", "dry-run-args"])
def test_a_placeholder_without_its_endpoint_is_refused(field: str) -> None:
    sync = {"source": "in", "command": ["tool"], field: ["--to={destination}"]}
    [(kind, message)] = _problems(_raw(sync))
    assert kind == ConfigValidationErrorKind.COMMAND_PLACEHOLDER_WITHOUT_ENDPOINT
    assert message == "Sync 's' uses {destination} but has no destination"


@pytest.mark.parametrize(
    ("source", "destination"),
    [("in", "nas-out"), ("nas-in", "out"), ("nas-in", "vps-out")],
)
def test_endpoints_on_two_hosts_are_refused(source: str, destination: str) -> None:
    [(kind, _)] = _problems(_raw({"source": source, "destination": destination}))
    assert kind == ConfigValidationErrorKind.SYNC_ACROSS_HOSTS


def test_a_hard_link_destination_is_refused() -> None:
    raw = _raw({"destination": "out"}, snapshots={"engine": "hard-link"})
    [(kind, message)] = _problems(raw)
    assert kind == ConfigValidationErrorKind.HARD_LINK_DESTINATION
    assert "'out'" in message


@pytest.mark.parametrize("engine", ["btrfs", "reflink", "zfs"])
def test_a_destination_with_a_staging_directory_is_accepted(engine: str) -> None:
    raw = _raw({"destination": "out"}, snapshots={"engine": engine})
    assert (
        Config.model_validate(raw).sync_endpoints[SyncEndpointSlug("out")].has_staging
    )


def test_a_hard_link_source_is_accepted() -> None:
    raw = _raw({"source": "out"}, snapshots={"engine": "hard-link"})
    assert Config.model_validate(raw).syncs[SyncSlug("s")].source == "out"


_CREDENTIALS = {"credentials": {"TOKEN": "a-token"}}


def test_credentials_are_refused_on_a_remote_host() -> None:
    [(kind, message)] = _problems(_raw({"source": "nas-in", **_CREDENTIALS}))
    assert kind == ConfigValidationErrorKind.CREDENTIALS_ON_REMOTE
    assert "'a-token'" in message
    assert "'allow-remote: true'" in message


@pytest.mark.parametrize(
    "sync",
    [{"source": "in"}, {"source": "nas-in", "allow-remote": True}],
)
def test_credentials_are_accepted_here_or_when_allowed(sync: dict[str, Any]) -> None:
    config = Config.model_validate(_raw({**sync, **_CREDENTIALS}))
    sync_config = config.syncs[SyncSlug("s")]
    assert isinstance(sync_config, CommandSyncConfig)
    assert sync_config.credentials == {"TOKEN": "a-token"}


@pytest.mark.parametrize("name", ["", "1ST", "A-B", "A=B", "A\nB"])
def test_a_credential_needs_the_name_of_a_variable(name: str) -> None:
    raw = _raw({"source": "in", "credentials": {name: "a-token"}})
    with pytest.raises(pydantic.ValidationError):
        Config.model_validate(raw)


def test_credentials_that_share_a_variable_of_the_env_provider_are_refused() -> None:
    raw = _raw({"source": "in", "credentials": {"A": "a-token", "B": "a_token"}})
    [(kind, message)] = _problems({"credential-provider": "env", **raw})
    assert kind == ConfigValidationErrorKind.PASSPHRASE_ENV_VAR_COLLISION
    assert "NBKP_PASSPHRASE_A_TOKEN" in message


_FILES = {"config-files": {"CONF": "~/tool.conf"}}


def test_files_are_refused_on_a_remote_host() -> None:
    """Nothing tells whether they hold a secret."""
    [(kind, message)] = _problems(_raw({"source": "nas-in", **_FILES}))
    assert kind == ConfigValidationErrorKind.CONFIG_FILES_ON_REMOTE
    assert "'~/tool.conf'" in message
    assert "'allow-remote: true'" in message


@pytest.mark.parametrize(
    "sync",
    [{"source": "in"}, {"source": "nas-in", "allow-remote": True}],
)
def test_files_are_accepted_here_or_when_allowed(sync: dict[str, Any]) -> None:
    sync_config = Config.model_validate(_raw({**sync, **_FILES})).syncs[SyncSlug("s")]
    assert isinstance(sync_config, CommandSyncConfig)
    assert sync_config.config_files == {"CONF": "~/tool.conf"}


def test_a_variable_has_one_value() -> None:
    sync = {"source": "in", "credentials": {"CONF": "a-token"}, **_FILES}
    [(kind, message)] = _problems(_raw(sync))
    assert kind == ConfigValidationErrorKind.COMMAND_SHARED_VARIABLE
    assert "CONF" in message


@pytest.mark.parametrize("path", ["", "tool.conf", "~me/tool.conf", "/etc/"])
def test_a_file_has_an_absolute_path(path: str) -> None:
    with pytest.raises(pydantic.ValidationError):
        Config.model_validate(_raw({"source": "in", "config-files": {"CONF": path}}))
