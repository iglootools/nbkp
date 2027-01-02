"""Tests for Borg syncs and repositories in the config."""

from typing import Any

import pydantic
import pytest

from nbkp.config import (
    BorgService,
    BorgSyncConfig,
    Config,
    ConfigValidationErrorKind,
    ServiceSlug,
    SyncSlug,
)
from nbkp.config.output import format_validation_problem


def _raw(
    sync: dict[str, Any] | None = None,
    service: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return a config with a Borg sync, and what *sync* and *service* change."""
    return {
        "volumes": {"here": {"type": "local", "path": "/here"}},
        "services": {
            "nas": {
                "type": "borg",
                "repository": "ssh://me@nas.local//srv/borg",
                "credential-id": "password",
                **(service or {}),
            },
        },
        "sync-endpoints": {
            "docs": {"volume": "here", "subdir": "docs"},
            "drive": {"volume": "here", "subdir": "drive"},
        },
        "syncs": {
            "s": {
                "type": "borg",
                "source": "docs",
                "destination": "nas",
                **(sync or {}),
            },
        },
    }


def _sync(raw: dict[str, Any]) -> BorgSyncConfig:
    sync = Config.model_validate(raw).syncs[SyncSlug("s")]
    assert isinstance(sync, BorgSyncConfig)
    return sync


def _problem(raw: dict[str, Any]) -> tuple[str, str]:
    with pytest.raises(pydantic.ValidationError) as caught:
        Config.model_validate(raw)
    [error] = caught.value.errors()
    if error["type"] not in {kind.value for kind in ConfigValidationErrorKind}:
        return error["type"], error["msg"]
    kind = ConfigValidationErrorKind(error["type"])
    return kind, format_validation_problem(kind, error.get("ctx", {}))


def test_it_needs_every_secret_of_its_repository() -> None:
    raw = _raw(service={"credentials": {"AWS_SECRET_ACCESS_KEY": "key"}})
    service = Config.model_validate(raw).services[ServiceSlug("nas")]
    assert isinstance(service, BorgService)
    assert service.secret_variables == {
        "AWS_SECRET_ACCESS_KEY": "key",
        "BORG_PASSPHRASE": "password",
    }


def test_a_repository_can_be_on_a_volume() -> None:
    raw = _raw(service={"repository": None, "sync-endpoint": "drive"})
    config = Config.model_validate(raw)
    service = config.service_of(_sync(raw), BorgService)
    assert config.repository_address(service) == "/here/drive/repository"


@pytest.mark.parametrize(
    "repository",
    [
        "ssh://me@nas:2222//srv/borg",
        "sftp://nas/r",
        "rclone:kdrive:docs@home",
        "s3:profile@https://s3.example.com/b/r",
    ],
)
def test_a_repository_is_where_borg_can_put_one(repository: str) -> None:
    Config.model_validate(_raw(service={"repository": repository}))


@pytest.mark.parametrize(
    "repository",
    ["/mnt/usb/r", "file:///mnt/usb/r", "docs", "rclone::local:/r"],
)
def test_a_path_is_refused_for_a_sync_endpoint(repository: str) -> None:
    kind, _ = _problem(_raw(service={"repository": repository}))
    assert kind == ConfigValidationErrorKind.REPOSITORY_LOCAL_PATH


@pytest.mark.parametrize(
    "repository",
    ["s3:key-id:hunter2@https://s3.example.com/b/r", "https://me:hunter2@host/r"],
)
def test_a_secret_in_the_address_is_refused(repository: str) -> None:
    kind, message = _problem(_raw(service={"repository": repository}))
    assert kind == ConfigValidationErrorKind.BORG_URL_WITH_PASSWORD
    assert "hunter2" not in message


def test_a_variable_that_nbkp_sets_is_refused() -> None:
    raw = _raw(service={"credentials": {"BORG_PASSCOMMAND": "x"}})
    kind, message = _problem(raw)
    assert kind == ConfigValidationErrorKind.RESERVED_BORG_VARIABLE
    assert "BORG_PASSCOMMAND" in message


@pytest.mark.parametrize("program", ["borg2", "/opt/borg 2/borg.exe"])
def test_borg_2_can_have_another_name(program: str) -> None:
    """Most distributions call Borg 1 `borg`."""
    assert _sync(_raw({"program": program})).program == program


@pytest.mark.parametrize("program", ["", "-x", "bin/borg", "~/borg", "borg --x", "/"])
def test_a_program_is_a_name_or_an_absolute_path(program: str) -> None:
    kind, _ = _problem(_raw({"program": program}))
    assert kind == "string_pattern_mismatch"


@pytest.mark.parametrize(
    "option",
    [
        *("--repo=/other", "--exclude=x", "--pattern=+x", "--paths-from-stdin"),
        *("--dry-run", "--tag=x", "--json", "--files-cache=disabled"),
        # Borg completes the start of a name.
        *("--dry", "--exclu=x", "--t=x"),
    ],
)
def test_an_option_that_undoes_a_protection_is_refused(option: str) -> None:
    kind, message = _problem(_raw({"options": [option]}))
    assert kind == ConfigValidationErrorKind.RESERVED_BORG_OPTION
    assert option.partition("=")[0] in message


@pytest.mark.parametrize("option", ["/etc", "-x", "--compression zstd", "--", ""])
def test_an_option_cannot_be_taken_for_a_path(option: str) -> None:
    kind, _ = _problem(_raw({"options": [option]}))
    assert kind == ConfigValidationErrorKind.INVALID_BORG_OPTION


def test_other_options_are_those_of_borg() -> None:
    options = ["--compression=zstd,10", "--exclude-caches", "--one-file-system"]
    assert _sync(_raw({"options": options})).options == options


@pytest.mark.parametrize(
    ("rules", "expected"),
    [
        (
            {"within": "7d"},
            (
                ConfigValidationErrorKind.RETENTION_RULE_OF_ANOTHER_TOOL,
                (
                    "'within' is not a rule that this tool has. Its rules are last,"
                    " hourly, daily, weekly, monthly, yearly"
                ),
            ),
        ),
        (
            {"last": 3, "daily": "all", "monthly": 12, "yearly": "all"},
            (
                ConfigValidationErrorKind.BORG_RULE_WITHOUT_EFFECT,
                (
                    "'monthly' adds nothing after 'daily: all', and Borg refuses it:"
                    " leave it out, or give a number to 'daily'"
                ),
            ),
        ),
    ],
)
def test_the_error_says_why_a_rule_is_refused(
    rules: dict[str, Any],
    expected: tuple[ConfigValidationErrorKind, str],
) -> None:
    assert _problem(_raw({"retention-rules": rules})) == expected


@pytest.mark.parametrize("rules", [{}, {"decennial": 1}, {"last": 0}])
def test_what_borg_cannot_keep_is_refused(rules: dict[str, Any]) -> None:
    with pytest.raises(pydantic.ValidationError):
        Config.model_validate(_raw({"retention-rules": rules}))
