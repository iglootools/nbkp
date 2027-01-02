"""Tests for the tables of docs/config-reference.md."""

from typing import Literal, NewType

from iglootools_nbkp.docs.modeltable import generate_table
from pydantic import Field

from nbkp.config import (
    GitSyncConfig,
    LocalVolume,
    LuksEncryptionConfig,
    RsyncSyncConfig,
    UdisksMountConfig,
)
from nbkp.config.protocol.base import ConfigModel

_Name = NewType("_Name", str)
_Title = NewType("_Title", str)
type _Either = _Name | _Title


class _Documented(ConfigModel):
    slug: str
    type: Literal["local"]
    max_count: int = Field(default=3, ge=1, description="How | many")  # noqa: DC06 -- a documented field
    renamed: str = Field(alias="explicit-key", description="Aliased")  # noqa: DC06 -- a documented field
    named: _Name | None = Field(default=None, description="A string to the user")  # noqa: DC06 -- a documented field
    either: _Either = Field(description="A string too")  # noqa: DC06 -- a documented field


class TestGenerateTable:
    def test_documents_each_field_under_its_config_key(self) -> None:
        assert generate_table(_Documented).splitlines() == [
            "| Field | Type | Default | Description |",
            "|---|---|---|---|",
            '| `type` | `"local"` | **required** |  |',
            "| `max-count` | integer (>= 1) | `3` | How \\| many |",
            "| `explicit-key` | string | **required** | Aliased |",
            "| `named` | string | `null` | A string to the user |",
            "| `either` | string | **required** | A string too |",
        ]


class TestDiscriminatorRows:
    def test_volume_type_is_required(self) -> None:
        rows = generate_table(LocalVolume).splitlines()
        assert (
            '| `type` | `"local"` | **required** | Volume type discriminator |' in rows
        )

    def test_encryption_type_is_required_and_keeps_its_description(self) -> None:
        row = generate_table(LuksEncryptionConfig).splitlines()[2]
        assert row.startswith('| `type` | `"luks"` | **required** | Encryption backend')

    def test_sync_type_is_required_except_for_rsync(self) -> None:
        git, rsync = (
            generate_table(model).splitlines()[2]
            for model in (GitSyncConfig, RsyncSyncConfig)
        )
        assert git.startswith('| `type` | `"git"` | **required** |')
        assert rsync.startswith('| `type` | `"rsync"` | `"rsync"` |')

    def test_mount_engine_has_a_default_on_a_remote_volume_only(self) -> None:
        table = generate_table(UdisksMountConfig)
        assert (
            '| `engine` | `"udisks"` | **required** on a local volume,'
            ' `"udisks"` on a remote one |' in table
        )


class TestTypeColumn:
    def test_an_enum_shows_its_values(self) -> None:
        assert (
            '| `umount` | `"restore"` \\| `"always"` \\| `"never"` | `"restore"` |'
            in generate_table(UdisksMountConfig)
        )

    def test_filters_are_strings_or_mappings(self) -> None:
        assert "| `filters` | list of strings or mappings |" in generate_table(
            RsyncSyncConfig,
        )
