"""Tests for rclone syncs and services in the config."""

from typing import Any

import pydantic
import pytest

from nbkp.config import (
    Config,
    ConfigValidationErrorKind,
    RcloneSyncConfig,
    SyncSlug,
)
from nbkp.config.output import format_validation_problem, sync_source_display


def _raw(*syncs: dict[str, Any], **endpoint: object) -> dict[str, Any]:
    """
    Return a config with *syncs*, named ``s0`` and on, and ``out``'s *endpoint*.

    The end that a sync leaves out is the service ``b2``.
    """
    return {
        "ssh-endpoints": {"nas": {"host": "nas.local"}},
        "volumes": {
            "here": {"type": "local", "path": "/here"},
            "there": {"type": "remote", "ssh-endpoint": "nas", "path": "/there"},
        },
        "services": {
            "b2": {"type": "rclone", "remote": "b2", "credential-id": "rclone"},
            "same": {"type": "rclone", "remote": "b2"},
            "other": {"type": "rclone", "remote": "my drive"},
            "hub": {"type": "github", "credential-id": "t"},
        },
        "sync-endpoints": {
            "in": {"volume": "here", "subdir": "in"},
            "in2": {"volume": "here", "subdir": "in2"},
            "out": {"volume": "here", "subdir": "out", **endpoint},
            "nas-in": {"volume": "there"},
        },
        "syncs": {
            f"s{i}": {
                "type": "rclone",
                "path": "bucket",
                ("source" if "source" not in sync else "destination"): "b2",
                **sync,
            }
            for i, sync in enumerate(syncs)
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


@pytest.mark.parametrize("sync", [{"source": "in"}, {"destination": "out"}])
def test_it_exports_or_imports(sync: dict[str, Any]) -> None:
    config = Config.model_validate(_raw(sync))
    assert config.credential_ids_of(config.syncs[SyncSlug("s0")]) == ("rclone",)


@pytest.mark.parametrize(
    "sync",
    [
        {"source": "in", "destination": "out"},
        {"source": "b2", "destination": "other"},
    ],
)
def test_one_end_is_a_service_and_the_other_is_not(sync: dict[str, Any]) -> None:
    kind, message = _problem(_raw(sync))
    assert kind == ConfigValidationErrorKind.UNSUPPORTED_ROUTE
    assert "'s0'" in message


@pytest.mark.parametrize("path", ["~/.config/nbkp/rclone.conf", "/etc/rclone.conf"])
def test_a_service_may_have_a_configuration_of_its_own(path: str) -> None:
    raw = _raw({"source": "in"}, {"source": "in2", "destination": "same"})
    raw["services"]["same"]["config-file"] = path
    # The same name in another file is another remote.
    assert Config.model_validate(raw).syncs


@pytest.mark.parametrize(
    "path",
    ["", "rclone.conf", "~", "~/", "~me/rclone.conf", "/a/"],
)
def test_a_configuration_is_a_file_with_an_absolute_path(path: str) -> None:
    raw = _raw({"source": "in"})
    raw["services"]["b2"]["config-file"] = path
    assert _problem(raw)[0] == "string_pattern_mismatch"


def test_the_path_must_be_given() -> None:
    """An export deletes what is in its way: the root must be asked for."""
    raw = _raw({"source": "in"})
    del raw["syncs"]["s0"]["path"]
    assert _problem(raw)[0] == "missing"
    Config.model_validate(_raw({"source": "in", "path": ""}))


@pytest.mark.parametrize("path", ["..", "a/../b", "./a", "a\nb"])
def test_a_path_that_hides_where_it_goes_is_refused(path: str) -> None:
    kind, _ = _problem(_raw({"source": "in", "path": path}))
    assert kind == ConfigValidationErrorKind.INVALID_RCLONE_PATH


def test_an_export_can_start_from_a_subdir() -> None:
    raw = _raw({"source": "in", "source-subdir": "/a//./b/"})
    sync = Config.model_validate(raw).syncs[SyncSlug("s0")]
    assert isinstance(sync, RcloneSyncConfig)
    assert sync.source_subdir == "a/b"


def test_a_subdir_stays_in_the_source() -> None:
    kind, _ = _problem(_raw({"source": "in", "source-subdir": "a/../../b"}))
    assert kind == ConfigValidationErrorKind.INVALID_SUBDIR


def test_an_import_has_no_source_subdir() -> None:
    kind, message = _problem(_raw({"destination": "out", "source-subdir": "a"}))
    assert kind == ConfigValidationErrorKind.RCLONE_SUBDIR_OF_SERVICE
    assert "'s0'" in message


@pytest.mark.parametrize(
    ("source", "display"),
    [("in", "here:/in/a"), ("nas-in", "there:/a")],
)
def test_the_subdir_is_shown_with_the_source(source: str, display: str) -> None:
    raw = _raw({"source": source, "source-subdir": "a", "allow-remote": True})
    config = Config.model_validate(raw)
    assert sync_source_display(config.syncs[SyncSlug("s0")], config) == display


@pytest.mark.parametrize("remote", ["b2:", "b2,env_auth=true", ":local", "-b2", ""])
def test_a_remote_is_only_a_name(remote: str) -> None:
    raw = _raw({"source": "in"})
    raw["services"]["b2"]["remote"] = remote
    assert _problem(raw)[0] == "string_pattern_mismatch"


def test_the_service_must_be_of_the_syncs_type() -> None:
    kind, message = _problem(_raw({"source": "in", "destination": "hub"}))
    assert kind == ConfigValidationErrorKind.UNSUPPORTED_ROUTE
    assert "'hub' (service of type 'github')" in message


@pytest.mark.parametrize(
    ("first", "second"),
    [("bucket", "/bucket//photos/"), ("", "bucket")],
)
@pytest.mark.parametrize("service", ["b2", "same"])
def test_two_exports_cannot_overlap(first: str, second: str, service: str) -> None:
    kind, message = _problem(
        _raw(
            {"source": "in", "path": first},
            {"source": "in2", "path": second, "destination": service},
        ),
    )
    assert kind == ConfigValidationErrorKind.RCLONE_SHARED_PATH
    assert "'s0' and 's1'" in message


@pytest.mark.parametrize(
    "second",
    [
        {"source": "in2", "path": "bucket-2"},
        {"source": "in2", "destination": "other"},
        # Whether the two can share it is found out when it is checked.
        {"source": "in2", "path": "/bucket/", "destination": "same"},
        # Reading what another sync writes deletes nothing there.
        {"destination": "out"},
    ],
)
def test_exports_that_do_not_overlap_are_accepted(second: dict[str, Any]) -> None:
    assert Config.model_validate(_raw({"source": "in"}, second)).syncs


def test_no_sync_writes_to_a_read_only_service() -> None:
    raw = _raw({"source": "in"})
    raw["services"]["b2"]["read-only"] = True
    kind, message = _problem(raw)
    assert kind == ConfigValidationErrorKind.RCLONE_READ_ONLY
    assert "'s0' writes to service" in message

    raw = _raw({"destination": "out"})
    raw["services"]["b2"]["read-only"] = True
    assert Config.model_validate(raw).syncs


@pytest.mark.parametrize(
    "sync",
    [
        {"source": "in", "unsafe-share-folder-with": ["s0"]},
        {"destination": "out", "unsafe-share-folder-with": ["elsewhere"]},
    ],
)
def test_only_an_export_shares_its_folder_and_with_others(sync: dict[str, Any]) -> None:
    kind, message = _problem(_raw(sync))
    assert kind == ConfigValidationErrorKind.RCLONE_SHARES_NO_FOLDER
    assert "'s0'" in message


@pytest.mark.parametrize(
    "option",
    [
        "--delete-excluded",
        "--include=*",
        "--filter=!",
        "--files-from=/list",
        "--config=/other",
        "--dry-run",
    ],
)
def test_an_option_that_undoes_a_protection_is_refused(option: str) -> None:
    kind, message = _problem(_raw({"source": "in", "options": [option]}))
    assert kind == ConfigValidationErrorKind.RESERVED_RCLONE_OPTION
    assert option.partition("=")[0] in message


@pytest.mark.parametrize("option", ["-n", "/etc", "--bwlimit 1M", "--"])
def test_anything_but_a_whole_option_is_refused(option: str) -> None:
    kind, _ = _problem(_raw({"source": "in", "options": [option]}))
    assert kind == ConfigValidationErrorKind.INVALID_RCLONE_OPTION


@pytest.mark.parametrize("rule", ["!", "*.tmp", "- "])
def test_a_filter_can_only_add_a_rule(rule: str) -> None:
    """``!`` would drop the rules before it, the one on the sentinels included."""
    raw = _raw({"source": "in", "filters": [rule]})
    assert _problem(raw)[0] == "string_pattern_mismatch"


def test_an_import_into_hard_link_snapshots_is_refused() -> None:
    raw = _raw({"destination": "out"}, snapshots={"engine": "hard-link"})
    assert _problem(raw)[0] == ConfigValidationErrorKind.HARD_LINK_DESTINATION


def test_the_password_reaches_a_remote_host_only_when_allowed() -> None:
    kind, _ = _problem(_raw({"source": "nas-in"}))
    assert kind == ConfigValidationErrorKind.CREDENTIALS_ON_REMOTE
    Config.model_validate(_raw({"source": "nas-in", "allow-remote": True}))
    # The host opens its own configuration.
    Config.model_validate(_raw({"source": "nas-in", "destination": "same"}))


def _sending(**service: object) -> dict[str, Any]:
    raw = _raw({"source": "nas-in", "allow-remote": True})
    raw["services"]["b2"] |= {"send-config-file": True, **service}
    return raw


def test_a_configuration_can_be_sent() -> None:
    assert Config.model_validate(_sending(**{"config-file": "~/rclone.conf"})).syncs


def test_a_configuration_is_only_sent_with_a_path_and_a_password() -> None:
    kind, message = _problem(_sending(**{"credential-id": None}))
    assert kind == ConfigValidationErrorKind.RCLONE_SEND_INCOMPLETE
    assert "no 'config-file' and no 'credential-id'" in message


def test_a_configuration_is_only_sent_when_the_sync_accepts_it() -> None:
    raw = _sending(**{"config-file": "~/rclone.conf"})
    del raw["syncs"]["s0"]["allow-remote"]
    assert _problem(raw)[0] == ConfigValidationErrorKind.CREDENTIALS_ON_REMOTE


@pytest.mark.parametrize(
    "service",
    [
        {"type": "postgresql", "credential-id": "p"},
        {"type": "github", "credential-id": "p"},
    ],
)
def test_no_other_service_sends_a_file(service: dict[str, Any]) -> None:
    raw = _raw()
    raw["services"]["b2"] = {**service, "send-config-file": True}
    assert _problem(raw)[0] == "extra_forbidden"
