"""Tests for writing to the files that describe the drives."""

from pathlib import Path

import pytest

from nbkp.disks.configfile import DisksFileError, rewrite_files
from nbkp.yamledit import YamlEditError


def _refuse(_: str) -> str:
    message = "no"
    raise YamlEditError(message)


def test_nothing_is_written_unless_every_file_can_be_edited(tmp_path: Path) -> None:
    first, second = tmp_path / "a.yaml", tmp_path / "b.yaml"
    first.write_text("a")
    second.write_text("b")

    with pytest.raises(DisksFileError) as excinfo:
        rewrite_files({first: str.upper, second: _refuse})

    assert (excinfo.value.path, excinfo.value.written) == (second, ())
    assert (first.read_text(), second.read_text()) == ("a", "b")
