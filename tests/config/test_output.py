"""Tests for config error display."""

from io import StringIO
from pathlib import Path

import pytest
from pydantic import BaseModel, ValidationError
from rich.console import Console

from nbkp.config import (
    Config,
    ConfigError,
    ConfigErrorKind,
    ConfigValidationErrorKind,
    ReferenceKind,
    RemoteVolume,
    UdisksMountConfig,
)
from nbkp.config.output import (
    config_error_json,
    format_config_error,
    format_validation_problem,
    format_volume_display,
)


def _render(e: ConfigError) -> str:
    buf = StringIO()
    Console(file=buf, width=200).print(format_config_error(e))
    return buf.getvalue()


class TestFormatConfigError:
    def test_reason_survives_in_title(self) -> None:
        """The title's own brackets are literal, not a Rich style tag."""
        e = ConfigError(ConfigErrorKind.INVALID_YAML, detail="boom")
        assert "[invalid-yaml]" in _render(e)

    def test_message_brackets_survive(self) -> None:
        """YAML parser messages quote the offending text, brackets included."""
        e = ConfigError(
            ConfigErrorKind.INVALID_YAML,
            path="/etc/nbkp/disks.yaml",
            detail="found unexpected ']' at line 3",
        )
        assert "unexpected ']'" in _render(e)

    def test_not_a_mapping_names_config_file(self) -> None:
        e = ConfigError(ConfigErrorKind.NOT_A_MAPPING, path="/etc/nbkp/disks.yaml")
        assert "Config file /etc/nbkp/disks.yaml must be a YAML mapping" in _render(e)

    def test_a_duplicate_entry_names_both_files(self) -> None:
        e = ConfigError(
            ConfigErrorKind.DUPLICATE_ENTRY,
            path=Path("/c/syncs.d/a.yaml"),
            other_path=Path("/c/syncs.yaml"),
            detail="syncs.s",
        )
        message = "syncs.s is in both /c/syncs.yaml and /c/syncs.d/a.yaml. Keep one"
        assert message in _render(e)

    def test_a_yml_file_is_to_be_renamed(self) -> None:
        path = Path("/c/syncs.d/a.yml")
        e = ConfigError(ConfigErrorKind.WRONG_EXTENSION, path=path)
        assert "Rename /c/syncs.d/a.yml" in _render(e)

    def test_no_config_found_says_where_to_create_one(self) -> None:
        """The message lists the paths searched and points at the examples."""
        e = ConfigError(
            ConfigErrorKind.NO_CONFIG_FOUND,
            searched=(Path("/home/me/.config/nbkp"),),
        )
        message = config_error_json(e)["error"]["message"]
        assert "Create disks.yaml and syncs.yaml in /home/me/.config/nbkp" in message
        assert "docs/config-examples" in message

    def test_validation_error_details_rendered(self) -> None:
        """Each problem is listed with its location and its message."""
        e = _validation_error()
        assert "retention_count: Input should be a valid integer" in _render(e)

    def test_validation_error_names_config_file(self) -> None:
        """The search covers several locations: the panel says which file failed."""
        assert "Invalid config /etc/nbkp/disks.yaml:" in _render(_validation_error())

    def test_validation_error_details_in_json(self) -> None:
        [error] = config_error_json(_validation_error())["error"]["errors"]
        assert error["loc"] == ["retention_count"]
        assert error["type"] == "int_parsing"


def _validation_error() -> ConfigError:
    class M(BaseModel):
        retention_count: int  # noqa: DC06 -- the field the error names

    with pytest.raises(ValidationError) as exc:
        M.model_validate({"retention_count": "x"})
    e = ConfigError(
        ConfigErrorKind.VALIDATION,
        path="/etc/nbkp/disks.yaml",
        detail="bad config",
    )
    e.__cause__ = exc.value
    return e


class TestFormatVolumeDisplay:
    def test_remote_volume_without_path_shows_discovery(self) -> None:
        """A mount-managed remote volume may omit ``path``: never print ``None``."""
        vol = RemoteVolume(
            slug="nas-drive",
            ssh_endpoint="nas",
            mount=UdisksMountConfig(device_uuid="12345678-1234-1234-1234-123456789abc"),
        )
        assert format_volume_display(vol, {}) == "nas:(discovered at runtime)"

    def test_remote_volume_with_path(self) -> None:
        vol = RemoteVolume(slug="nas-drive", ssh_endpoint="nas", path="/backup")
        assert format_volume_display(vol, {}) == "nas:/backup"


_K = ConfigValidationErrorKind


class TestFormatValidationProblem:
    @pytest.mark.parametrize(
        ("kind", "ctx", "text"),
        [
            (
                _K.UNKNOWN_REFERENCE,
                {"reference": ReferenceKind.SOURCE, "referrer": "s", "ref": "x"},
                "Sync 's' references unknown source endpoint 'x'",
            ),
            (
                _K.UNKNOWN_REFERENCE,
                {"reference": ReferenceKind.EXTENDS, "referrer": "a", "ref": "b"},
                "Endpoint 'a' extends unknown endpoint 'b'",
            ),
            (
                _K.MUTUALLY_EXCLUSIVE,
                {"keys": ["location", "locations"]},
                "location and locations are mutually exclusive",
            ),
            (
                _K.DUPLICATE_ENDPOINT_LOCATION,
                {"endpoints": ["a", "b"], "volume": "v", "subdir": "x"},
                "Sync endpoints 'a' and 'b' both target volume 'v' subdir 'x'",
            ),
            (
                _K.SHARED_DESTINATION,
                {"syncs": ["a", "b"], "endpoint": "d"},
                "Syncs 'a' and 'b' share destination endpoint 'd'",
            ),
            (
                _K.SAME_IMAGE_VOLUME,
                {"volumes": ["a", "b"], "image": "/srv/a.img"},
                (
                    "volumes 'a' and 'b' are the same one in the disk image"
                    " '/srv/a.img': give each the UUID of its own, or remove one"
                ),
            ),
            (
                _K.ON_VOLUME_WITHOUT_IMAGE,
                {},
                "on-volume says where a disk image is: it needs `image`",
            ),
            (
                _K.ON_VOLUME_OF_OTHER_HOST,
                {"volume": "a", "holder": "b"},
                (
                    "the disk image of volume 'a' cannot be on volume 'b', which is on"
                    " another host"
                ),
            ),
            (
                _K.CIRCULAR_IMAGES,
                {"cycle": ["a", "b", "a"]},
                (
                    "none of these volumes can be mounted first, as the disk image of"
                    " each is on another: a -> b -> a"
                ),
            ),
            (
                _K.CYCLIC_DEPENDENCY,
                {"cycle": ["a", "b", "a"]},
                "Cyclic sync dependency: a -> b -> a",
            ),
            (
                _K.FILTERS_NOT_A_LIST,
                {"shape": "string", "got": "'- *.tmp'"},
                (
                    "filters must be a list, not a single string. Write it as a"
                    " one-item list: filters: ['- *.tmp']"
                ),
            ),
            (
                _K.CREDENTIAL_COMMAND_PLACEHOLDER,
                {},
                "credential-command must contain the '{id}' placeholder",
            ),
        ],
    )
    def test_each_kind_is_worded_from_its_facts(
        self,
        kind: ConfigValidationErrorKind,
        ctx: dict[str, object],
        text: str,
    ) -> None:
        assert format_validation_problem(kind, ctx) == text

    def test_a_config_validation_error_is_worded_in_the_cli(self) -> None:
        with pytest.raises(ValidationError) as exc:
            Config.model_validate(
                {"syncs": {"s": {"source": "x", "destination": "y"}}},
            )
        e = ConfigError(ConfigErrorKind.VALIDATION, path="/c.yaml")
        e.__cause__ = exc.value

        messages = [err["message"] for err in config_error_json(e)["error"]["errors"]]

        assert "Sync 's' references unknown source endpoint 'x'" in messages
