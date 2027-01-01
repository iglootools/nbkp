"""Tests for the lines a shell evaluates, with the shells this computer has."""

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import cast

import pytest

from nbkp.config import CredentialId
from nbkp.services import (
    SERVICE_VARIABLES,
    Secret,
    SecretCommand,
    Shell,
    Variables,
    find_shell,
    render_setup,
    render_undo,
)

_AWKWARD = """a b  'c' "d" $HOME `x` \\ é"""
_PRINT_ENVIRONMENT = (
    f"{sys.executable} -c 'import json, os; print(json.dumps(dict(os.environ)))'"
)


def _evaluate(shell: Shell, lines: str) -> dict[str, str]:
    """Return the environment after the shell ran *lines*."""
    program = shutil.which(shell)
    if program is None:
        pytest.skip(f"{shell} is not installed")
    result = subprocess.run(
        [program, "-c", f"{lines}{_PRINT_ENVIRONMENT}"],
        env={"PATH": "/usr/bin:/bin", "OLD": "x", "MINE": "y"},
        capture_output=True,
        text=True,
        check=True,
    )
    return cast("dict[str, str]", json.loads(result.stdout))


@pytest.fixture
def get_secret(tmp_path: Path) -> list[str]:
    """Return a command that prints its last argument, in a directory with a space."""
    program = tmp_path / "my tools" / "get"
    program.parent.mkdir()
    program.write_text('#!/bin/sh\nprintf "%s\\n" "secret of" "$2"\n', encoding="utf-8")
    program.chmod(0o755)
    return [str(program), "--"]


@pytest.mark.parametrize("shell", list(Shell))
class TestRenderedLines:
    def test_setup_sets_each_variable_and_unsets_the_previous(
        self,
        shell: Shell,
        get_secret: list[str],
    ) -> None:
        variables: Variables = {
            "PLAIN": _AWKWARD,
            "SECRET": Secret(CredentialId("it's")),
            "COMMAND": SecretCommand(CredentialId("my id")),
        }

        result = _evaluate(shell, render_setup(shell, variables, ["OLD"], get_secret))

        assert "OLD" not in result
        assert result["MINE"] == "y"
        assert result["PLAIN"] == _AWKWARD
        assert result["SECRET"] == "secret of\nit's"
        assert result["COMMAND"] == f'"{get_secret[0]}" -- "my id"'
        assert result[SERVICE_VARIABLES] == "PLAIN,SECRET,COMMAND"

    def test_undo_unsets_what_was_set(self, shell: Shell) -> None:
        setup = render_setup(shell, {"A": "1", "B": "2"}, [], [])

        result = _evaluate(shell, setup + render_undo(shell, ["A", "B"]))

        assert not {"A", "B", SERVICE_VARIABLES} & result.keys()
        assert result["MINE"] == "y"


def test_fish_lines() -> None:
    lines = render_setup(
        Shell.FISH,
        {"A": "it's \\ $x", "B": Secret(CredentialId("id"))},
        ["OLD"],
        ["nbkp", "--"],
    )

    assert lines.splitlines() == [
        "set -e OLD;",
        r"set -gx A 'it\'s \\ $x';",
        "set -gx B ('nbkp' '--' 'id' | string collect);",
        f"set -gx {SERVICE_VARIABLES} 'A,B';",
    ]


def test_undo_has_no_lines_when_nothing_was_set() -> None:
    assert render_undo(Shell.BASH, []) == ""


@pytest.mark.parametrize(
    ("login_shell", "expected"),
    [
        ("/opt/homebrew/bin/fish", Shell.FISH),
        ("/bin/zsh", Shell.ZSH),
        ("/bin/sh", Shell.BASH),
        ("/bin/tcsh", None),
        ("", None),
    ],
)
def test_shell_is_found_from_its_path(
    login_shell: str,
    expected: Shell | None,
) -> None:
    assert find_shell({"SHELL": login_shell}) == expected
