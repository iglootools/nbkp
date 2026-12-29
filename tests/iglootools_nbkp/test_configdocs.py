"""Tests for the tables of docs/config-reference.md."""

from typing import Literal, NewType

from iglootools_nbkp.configdocs import generate_table, table_cell
from pydantic import Field

from nbkp.config import LocalVolume, LuksEncryptionConfig
from nbkp.config.protocol.base import ConfigModel


class TestTableCell:
    def test_escapes_pipes(self) -> None:
        assert table_cell("`a | b` or c") == "`a \\| b` or c"


_Name = NewType("_Name", str)


class _Documented(ConfigModel):
    slug: str
    type: Literal["local"]
    max_count: int = Field(default=3, ge=1, description="How | many")  # noqa: DC06 -- a documented field
    renamed: str = Field(alias="explicit-key", description="Aliased")  # noqa: DC06 -- a documented field
    named: _Name | None = Field(default=None, description="A string to the user")  # noqa: DC06 -- a documented field


class TestGenerateTable:
    def test_documents_each_field_under_its_config_key(self) -> None:
        assert generate_table(_Documented).splitlines() == [
            "| Field | Type | Default | Description |",
            "|---|---|---|---|",
            '| `type` | `"local"` | **required** |  |',
            "| `max-count` | integer (>= 1) | `3` | How \\| many |",
            "| `explicit-key` | string | **required** | Aliased |",
            "| `named` | string | `null` | A string to the user |",
        ]


class TestDiscriminatorRows:
    def test_volume_type_is_required(self) -> None:
        rows = generate_table(LocalVolume).splitlines()
        assert (
            '| `type` | `"local"` | **required** | Volume type discriminator |' in rows
        )

    def test_encryption_type_keeps_its_own_default_and_description(self) -> None:
        row = generate_table(LuksEncryptionConfig).splitlines()[2]
        assert row.startswith('| `type` | `"luks"` | `"luks"` | Encryption backend')
