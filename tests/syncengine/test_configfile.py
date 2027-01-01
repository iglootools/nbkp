"""Tests for reading the configuration files that nbkp sends."""

from pathlib import Path

import pytest

from nbkp.syncengine.configfile import ConfigFileError, read_config_file
from nbkp.syncengine.service import RefusalKind


def test_a_file_is_read_as_it_is(tmp_path: Path) -> None:
    (tmp_path / "a.conf").write_bytes("é\r\n\n".encode())
    assert read_config_file(str(tmp_path / "a.conf")) == "é\r\n\n"


@pytest.mark.parametrize(
    ("content", "kind"),
    [
        (None, RefusalKind.FILE_MISSING),
        (b"\xff\xfe", RefusalKind.FILE_UNREADABLE),
        (b"a\0b", RefusalKind.FILE_UNREADABLE),
    ],
)
def test_what_cannot_be_sent_says_why(
    tmp_path: Path,
    content: bytes | None,
    kind: RefusalKind,
) -> None:
    path = tmp_path / "a.conf"
    if content is not None:
        path.write_bytes(content)
    with pytest.raises(ConfigFileError) as caught:
        read_config_file(str(path))
    assert (caught.value.kind, caught.value.path) == (kind, str(path))


def test_a_directory_is_not_a_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigFileError) as caught:
        read_config_file(str(tmp_path))
    assert caught.value.kind is RefusalKind.FILE_UNREADABLE
