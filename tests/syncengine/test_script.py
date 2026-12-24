"""Tests for running the scripts nbkp ships."""

import subprocess
from importlib.resources import files

import pytest

from nbkp.syncengine.script import NOT_IN_A_SCRIPT, script_command

_SCRIPTS = [
    ("nbkp.syncengine.git", "mirror.sh"),
    ("nbkp.syncengine.git", "reachable.sh"),
]


@pytest.mark.parametrize(("package", "name"), _SCRIPTS)
def test_a_script_has_nothing_a_login_shell_would_change(
    package: str,
    name: str,
) -> None:
    script = files(package).joinpath(name).read_text(encoding="utf-8")
    assert not [text for text in NOT_IN_A_SCRIPT if text in script]


@pytest.mark.parametrize(("package", "name"), _SCRIPTS)
def test_a_command_is_on_one_line_and_the_shell_can_read_it(
    package: str,
    name: str,
) -> None:
    command = script_command(package, name, "an argument")
    assert not any("\n" in arg for arg in command)
    # -n reads the script without running it.
    script = command[4].replace("~", "\n")
    subprocess.run(["sh", "-n", "-c", script], check=True)
