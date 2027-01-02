"""Tests for restic syncs and repositories in the config."""

from typing import Any

import pydantic
import pytest

from nbkp.config import (
    Config,
    ConfigValidationErrorKind,
    ResticService,
    ResticSyncConfig,
    ServiceSlug,
    SyncSlug,
)
from nbkp.config.output import format_validation_problem, sync_source_display

_KEYS = {"AWS_ACCESS_KEY_ID": "key-id", "AWS_SECRET_ACCESS_KEY": "key"}


def _raw(
    sync: dict[str, Any] | None = None,
    service: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return a config with a restic sync, and what *sync* and *service* change."""
    return {
        "volumes": {"here": {"type": "local", "path": "/here"}},
        "services": {
            "b2": {
                "type": "restic",
                "repository": "s3:https://s3.example.com/bucket/docs",
                "credential-id": "password",
                "credentials": _KEYS,
                **(service or {}),
            },
            "hub": {"type": "github", "credential-id": "t"},
        },
        "sync-endpoints": {"docs": {"volume": "here", "subdir": "docs"}},
        "syncs": {
            "s": {
                "type": "restic",
                "source": "docs",
                "destination": "b2",
                **(sync or {}),
            },
        },
    }


def _sync(raw: dict[str, Any]) -> ResticSyncConfig:
    sync = Config.model_validate(raw).syncs[SyncSlug("s")]
    assert isinstance(sync, ResticSyncConfig)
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
    config = Config.model_validate(_raw())
    ids = config.credential_ids_of(config.syncs[SyncSlug("s")])
    assert set(ids) == {"password", "key-id", "key"}
    assert {"password", "key-id", "key"} <= set(config.secret_fallbacks()) | set(ids)


def test_the_password_is_the_variable_that_restic_reads() -> None:
    service = Config.model_validate(_raw()).services[ServiceSlug("b2")]
    assert isinstance(service, ResticService)
    assert service.secret_variables == {**_KEYS, "RESTIC_PASSWORD": "password"}


def test_a_repository_has_a_password() -> None:
    """Without one, restic would encrypt with an empty password."""
    raw = _raw()
    del raw["services"]["b2"]["credential-id"]
    assert _problem(raw)[0] == "missing"


@pytest.mark.parametrize(
    "repository",
    ["/mnt/r", "rclone:kdrive:docs", "sftp:me@nas:/r", "rest:https://me@host/r"],
)
def test_a_repository_is_where_restic_can_put_one(repository: str) -> None:
    Config.model_validate(_raw(service={"repository": repository}))


@pytest.mark.parametrize("repository", ["", "docs", "./docs", "~/docs", "/a\nb"])
def test_a_path_that_depends_on_where_it_runs_is_refused(repository: str) -> None:
    kind, _ = _problem(_raw(service={"repository": repository}))
    assert kind == "string_pattern_mismatch"


def test_a_repository_can_be_created_before_its_id_is_known() -> None:
    """``services exec`` reads the config to run ``restic init``."""
    service = Config.model_validate(_raw()).services[ServiceSlug("b2")]
    assert isinstance(service, ResticService)
    assert service.repository_id is None


@pytest.mark.parametrize("repository_id", ["90af9a3fe7", "0" * 64])
def test_an_id_is_the_whole_one_or_its_start(repository_id: str) -> None:
    Config.model_validate(_raw(service={"repository-id": repository_id}))


@pytest.mark.parametrize(
    "repository_id",
    ["", "90af9a3fe", "0" * 65, "90AF9A3FE7", "latest-one", 9012345678],
)
def test_an_id_that_restic_would_not_print_is_refused(
    repository_id: str | int,
) -> None:
    """A number is an id without its quotes, which may have lost a leading zero."""
    kind, _ = _problem(_raw(service={"repository-id": repository_id}))
    assert kind in {"string_pattern_mismatch", "string_type"}


def test_a_password_in_the_address_is_refused() -> None:
    url = "rest:https://me:hunter2@host/r"
    kind, message = _problem(_raw(service={"repository": url}))
    assert kind == ConfigValidationErrorKind.RESTIC_URL_WITH_PASSWORD
    assert "hunter2" not in message


@pytest.mark.parametrize("name", ["RESTIC_PASSWORD", "RESTIC_REPOSITORY"])
def test_a_variable_that_nbkp_sets_is_refused(name: str) -> None:
    kind, message = _problem(_raw(service={"credentials": {name: "x"}}))
    assert kind == ConfigValidationErrorKind.RESERVED_RESTIC_VARIABLE
    assert name in message


def test_the_sign_in_to_a_rest_server_is_not_reserved() -> None:
    names = {"RESTIC_REST_USERNAME": "u", "RESTIC_REST_PASSWORD": "p"}
    Config.model_validate(_raw(service={"credentials": names}))


def test_it_writes_to_a_service_only() -> None:
    raw = _raw({"destination": "copy"})
    raw["sync-endpoints"]["copy"] = {"volume": "here", "subdir": "copy"}
    kind, message = _problem(raw)
    assert kind == ConfigValidationErrorKind.SYNC_WITHOUT_SERVICE
    assert "destination has to be a service of type 'restic'" in message


def test_it_needs_a_repository_and_not_another_service() -> None:
    kind, _ = _problem(_raw({"destination": "hub"}))
    assert kind == ConfigValidationErrorKind.SERVICE_TYPE


def test_a_subdir_is_shown_with_the_source() -> None:
    raw = _raw({"source-subdir": "/a//b/"})
    config = Config.model_validate(raw)
    assert sync_source_display(_sync(raw), config) == "here:/docs/a/b"


@pytest.mark.parametrize(
    "option",
    [
        *("--insecure-no-password", "--repo=/other", "--password-file=/p"),
        *("--exclude=x", "--iexclude=x", "--files-from=/f", "--stdin-from-command"),
        *("--dry-run", "--tag=x", "--host=x", "--json"),
    ],
)
def test_an_option_that_undoes_a_protection_is_refused(option: str) -> None:
    kind, message = _problem(_raw({"options": [option]}))
    assert kind == ConfigValidationErrorKind.RESERVED_RESTIC_OPTION
    assert option.partition("=")[0] in message


@pytest.mark.parametrize("option", ["/etc", "-x", "--limit-upload 5", "--", ""])
def test_an_option_cannot_be_taken_for_a_path(option: str) -> None:
    kind, _ = _problem(_raw({"options": [option]}))
    assert kind == ConfigValidationErrorKind.INVALID_RESTIC_OPTION


def test_retention_rules_need_a_rule() -> None:
    kind, _ = _problem(_raw({"retention-rules": {}}))
    assert kind == ConfigValidationErrorKind.RETENTION_WITHOUT_RULE


def test_retention_rules_are_those_of_restic() -> None:
    rules = {"within": "7d", "last": 3, "monthly": "all"}
    retention = _sync(_raw({"retention-rules": rules})).retention_rules
    assert retention is not None
    assert retention.rules == rules


@pytest.mark.parametrize("rules", [{"quarterly": 4}, {"within": "2w"}, {"last": 0}])
def test_what_restic_cannot_keep_is_refused(rules: dict[str, Any]) -> None:
    with pytest.raises(pydantic.ValidationError):
        Config.model_validate(_raw({"retention-rules": rules}))
