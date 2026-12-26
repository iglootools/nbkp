"""Tests for nbkp.syncengine.versions: reading and comparing versions."""

import pytest

from nbkp.syncengine.versions import (
    OutdatedProgram,
    Version,
    outdated,
    parse_version,
)


@pytest.mark.parametrize(
    ("output", "version"),
    [
        ("git version 2.7.4\n", (2, 7, 4)),
        ("git version 2.50.1 (Apple Git-155)\n", (2, 50, 1)),
        ("git version 2.45.2.windows.1\n", (2, 45, 2)),
        ("rclone v1.46\n- os/arch: linux/amd64\n- go version: go1.11.5\n", (1, 46)),
        ("rclone v1.60.1-DEV\n- os/version: debian 13.0\n", (1, 60, 1)),
        ("rclone\n", None),
        ("", None),
    ],
)
def test_the_first_version_is_read(output: str, version: Version | None) -> None:
    assert parse_version(output) == version


@pytest.mark.parametrize("version", [(2, 9), (2, 9, 0), (2, 10, 1), (3, 0)])
def test_the_minimum_and_later_are_accepted(version: Version) -> None:
    assert outdated({"git": (2, 9)}, [{"git": version}]) == ()


def test_an_older_one_is_named_with_what_is_needed() -> None:
    assert outdated({"git": (2, 9)}, [{"git": (2, 10)}, {"git": (2, 8, 6)}]) == (
        OutdatedProgram(name="git", version="2.8.6", minimum_version="2.9"),
    )


def test_an_unknown_version_is_not_too_old() -> None:
    assert outdated({"git": (2, 9)}, [{}]) == ()
