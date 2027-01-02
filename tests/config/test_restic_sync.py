"""Tests for restic syncs and repositories in the config."""

from typing import Any

import pydantic
import pytest

from nbkp.config import (
    Config,
    ConfigValidationErrorKind,
    Repository,
    ResticService,
    ResticSyncConfig,
    ServiceSlug,
    SyncSlug,
)
from nbkp.config.output import format_validation_problem, sync_source_display

_UUID = "5941f273-f73c-44c5-a3ef-fae7248db1b6"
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
    [
        "b2:bucket:r",
        "rclone:kdrive:docs",
        "rclone::sftp,host=nas:r",
        "sftp:me@nas:/r",
        "rest:https://me@host/r",
    ],
)
def test_a_repository_is_where_restic_can_put_one(repository: str) -> None:
    Config.model_validate(_raw(service={"repository": repository}))


@pytest.mark.parametrize("repository", ["", "s3:https://h/a\nb"])
def test_an_address_is_one_line(repository: str) -> None:
    kind, _ = _problem(_raw(service={"repository": repository}))
    assert kind == "string_pattern_mismatch"


@pytest.mark.parametrize(
    "repository",
    [
        "/mnt/usb/r",
        "local:/mnt/usb/r",
        "file:///mnt/usb/r",
        "docs",
        "./docs",
        "~/docs",
        "rclone:/mnt/usb/r",
        "rclone:docs",
        "rclone::local:/r",
    ],
)
def test_a_path_is_refused_for_a_sync_endpoint(repository: str) -> None:
    """A path would hide that the backup depends on the drive."""
    kind, message = _problem(_raw(service={"repository": repository}))
    assert kind == ConfigValidationErrorKind.REPOSITORY_LOCAL_PATH
    assert repository in message
    assert "'sync-endpoint'" in message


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
    assert kind == ConfigValidationErrorKind.UNSUPPORTED_ROUTE
    assert "to service of type 'restic'" in message


def _on_volume(
    endpoint: dict[str, Any] | None = None,
    volume: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return a config whose repository is on a drive, and what the arguments change."""
    raw = _raw()
    raw["services"]["b2"] = {
        "type": "restic",
        "sync-endpoint": "drive",
        "credential-id": "password",
    }
    raw["volumes"]["drive"] = volume or {"type": "local", "path": "/drive"}
    raw["sync-endpoints"]["drive"] = {
        "volume": "drive",
        "subdir": "docs",
        **(endpoint or {}),
    }
    return raw


def _address(config: Config) -> str:
    sync = config.syncs[SyncSlug("s")]
    assert isinstance(sync, ResticSyncConfig)
    return config.repository_address(config.service_of(sync, ResticService))


def test_a_repository_can_be_on_a_volume() -> None:
    config = Config.model_validate(_on_volume())
    sync = config.syncs[SyncSlug("s")]

    assert _address(config) == "/drive/docs/repository"
    # So that the drive is mounted, checked, and waited for by what reads it.
    assert [ep.slug for ep in config.endpoints_of(sync)] == ["docs", "drive"]
    assert config.orphan_sync_endpoints() == []


def test_what_copies_a_repository_waits_for_the_backup() -> None:
    raw = _on_volume()
    raw["sync-endpoints"]["copy"] = {"volume": "drive", "subdir": "copy"}
    raw["syncs"]["copy"] = {"source": "drive", "destination": "copy"}
    config = Config.model_validate(raw)
    assert config.sync_predecessors(config.syncs) == {"s": set(), "copy": {"s"}}


def test_a_repository_has_no_path_until_its_volume_is_mounted() -> None:
    volume = {
        "type": "local",
        "mount": {"engine": "udisks", "device-uuid": _UUID},
    }
    config = Config.model_validate(_on_volume(volume=volume))
    with pytest.raises(ValueError, match="mount path not resolved"):
        _address(config)


@pytest.mark.parametrize("has_both", [True, False])
def test_a_repository_is_in_one_place(*, has_both: bool) -> None:
    raw = _on_volume()
    if has_both:
        raw["services"]["b2"]["repository"] = "sftp:nas:/elsewhere"
    else:
        del raw["services"]["b2"]["sync-endpoint"]
    kind, message = _problem(raw)
    assert kind == ConfigValidationErrorKind.REPOSITORY_PLACE
    assert ("Remove the other" in message) is has_both


def test_the_endpoint_of_a_repository_must_exist() -> None:
    raw = _on_volume()
    raw["services"]["b2"]["sync-endpoint"] = "typo"
    kind, message = _problem(raw)
    assert kind == ConfigValidationErrorKind.UNKNOWN_REFERENCE
    assert message == "Service 'b2' references unknown sync endpoint 'typo'"


def test_several_syncs_can_back_up_to_a_repository_on_a_volume() -> None:
    raw = _on_volume()
    raw["sync-endpoints"]["other"] = {"volume": "here", "subdir": "other"}
    raw["sync-endpoints"]["copy"] = {"volume": "here", "subdir": "copy"}
    raw["syncs"]["s2"] = {"type": "restic", "source": "other", "destination": "b2"}
    raw["syncs"]["copy"] = {"source": "drive", "destination": "copy"}
    config = Config.model_validate(raw)
    assert config.sync_predecessors(config.syncs)[SyncSlug("copy")] == {"s", "s2"}


@pytest.mark.parametrize(
    "other",
    [
        {"type": "restic", "source": "other", "destination": "same-place"},
        {"source": "other", "destination": "drive"},
    ],
    ids=["another repository", "mirror"],
)
def test_nothing_else_is_written_where_a_repository_is(other: dict[str, Any]) -> None:
    raw = _on_volume()
    raw["services"]["same-place"] = raw["services"]["b2"]
    raw["sync-endpoints"]["other"] = {"volume": "drive", "subdir": "other"}
    raw["syncs"]["s2"] = other
    kind, message = _problem(raw)
    assert kind == ConfigValidationErrorKind.SHARED_DESTINATION
    assert message == "Syncs 's' and 's2' share destination endpoint 'drive'"


def test_a_repository_is_not_in_what_it_backs_up() -> None:
    raw = _on_volume()
    raw["services"]["b2"]["sync-endpoint"] = "docs"
    del raw["sync-endpoints"]["drive"]
    assert _problem(raw)[0] == ConfigValidationErrorKind.SELF_SYNC


def test_a_repository_has_no_snapshots_of_its_directory() -> None:
    """It has its own history, and nbkp would prune what it knows nothing of."""
    raw = _on_volume(endpoint={"snapshots": {"engine": "hard-link"}})
    kind, message = _problem(raw)
    assert kind == ConfigValidationErrorKind.REPOSITORY_WITH_SNAPSHOTS
    assert "drive" in message


def test_the_in_place_snapshots_of_its_volume_leave_it_out() -> None:
    drive = {"type": "local", "path": "/drive"}
    raw = _on_volume(volume=drive | {"in-place-snapshots": {"engine": "reflink"}})
    raw["sync-endpoints"]["photos"] = {"volume": "drive", "subdir": "photos"}
    config = Config.model_validate(raw)
    assert [s.source.slug for s in config.in_place_snapshots()] == ["photos"]


def test_a_repository_is_on_the_host_of_its_source() -> None:
    raw = _on_volume(volume={"type": "remote", "ssh-endpoint": "nas", "path": "/v"})
    raw["ssh-endpoints"] = {"nas": {"host": "nas.local"}}
    kind, _ = _problem(raw)
    assert kind == ConfigValidationErrorKind.SYNC_ACROSS_HOSTS


def test_it_needs_a_repository_and_not_another_service() -> None:
    kind, _ = _problem(_raw({"destination": "hub"}))
    assert kind == ConfigValidationErrorKind.UNSUPPORTED_ROUTE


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


@pytest.mark.parametrize(
    ("rules", "problem"),
    [
        (
            {"quarterly": 4, "last": 1},
            (
                ConfigValidationErrorKind.RETENTION_RULE_OF_ANOTHER_TOOL,
                (
                    "'quarterly' is not a rule that this tool has. Its rules are"
                    " within, last, hourly, daily, weekly, monthly, yearly"
                ),
            ),
        ),
        (
            {"within": "2w"},
            (
                ConfigValidationErrorKind.RESTIC_WITHIN_IN_WEEKS,
                "restic does not count 'within' in weeks: give '14d' rather than '2w'",
            ),
        ),
    ],
)
def test_the_error_says_what_restic_has_instead(
    rules: dict[str, Any],
    problem: tuple[ConfigValidationErrorKind, str],
) -> None:
    assert _problem(_raw({"retention-rules": rules})) == problem


@pytest.mark.parametrize("rules", [{"decennial": 4}, {"within": "2 days"}, {"last": 0}])
def test_what_restic_cannot_keep_is_refused(rules: dict[str, Any]) -> None:
    with pytest.raises(pydantic.ValidationError):
        Config.model_validate(_raw({"retention-rules": rules}))


_RESTORE = {"source": "b2", "destination": "docs", "snapshots-of": "docs-to-cloud"}


def test_a_restore_has_the_repository_as_its_source() -> None:
    raw = _raw(_RESTORE | {"source-subdir": "letters"})
    config = Config.model_validate(raw)
    sync = _sync(raw)
    assert config.source_ends(sync) == (Repository(ServiceSlug("b2")),)
    assert config.destination_end(sync) == "docs"
    assert sync_source_display(sync, config) == "b2:/letters"


@pytest.mark.parametrize(
    ("sync", "kind", "field"),
    [
        (
            _RESTORE | {"snapshots-of": None},
            ConfigValidationErrorKind.RESTIC_WHOSE_SNAPSHOTS,
            "snapshots-of",
        ),
        (
            _RESTORE | {"retention-rules": {"last": 1}},
            ConfigValidationErrorKind.RESTIC_FIELD_OF_ANOTHER_WAY,
            "retention-rules",
        ),
        (
            {"snapshots-of": "other"},
            ConfigValidationErrorKind.RESTIC_FIELD_OF_ANOTHER_WAY,
            "snapshots-of",
        ),
        *(
            (
                _RESTORE | {"options": [option]},
                ConfigValidationErrorKind.RESERVED_RESTIC_OPTION,
                option.partition("=")[0],
            )
            for option in ("--target=/", "--delete", "--include=a")
        ),
    ],
)
def test_each_way_has_its_own_fields(
    sync: dict[str, Any],
    kind: ConfigValidationErrorKind,
    field: str,
) -> None:
    found, message = _problem(_raw(sync))
    assert found == kind
    assert field in message


def test_a_restore_does_not_edit_the_files_of_older_snapshots() -> None:
    raw = _raw(_RESTORE)
    raw["sync-endpoints"]["docs"]["snapshots"] = {"engine": "hard-link"}
    assert _problem(raw)[0] == ConfigValidationErrorKind.HARD_LINK_DESTINATION


def test_a_restore_does_not_fill_what_is_backed_up_there() -> None:
    raw = _raw(_RESTORE)
    raw["syncs"]["docs-to-cloud"] = {
        "type": "restic",
        "source": "docs",
        "destination": "b2",
    }
    assert _problem(raw)[0] == ConfigValidationErrorKind.CYCLIC_DEPENDENCY


def test_a_restore_cannot_fill_the_folder_that_has_the_repository() -> None:
    raw = _on_volume()
    raw["syncs"]["s"] = {
        "type": "restic",
        "source": raw["syncs"]["s"]["destination"],
        "destination": "drive",
        "snapshots-of": "docs-to-cloud",
    }
    assert _problem(raw)[0] == ConfigValidationErrorKind.SELF_SYNC
