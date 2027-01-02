"""Every program that the engines' scripts run is one that preflight looks for."""

import re
from importlib.resources import files
from pathlib import Path

import pytest

import nbkp.syncengine
from nbkp.config import (
    BorgService,
    BorgSyncConfig,
    Config,
    DatabaseService,
    DatabaseSyncConfig,
    GitSyncConfig,
    RcloneSyncConfig,
    ResticService,
    ResticSyncConfig,
    SyncConfig,
)
from nbkp.syncengine.engines import required_programs
from tests import every_host

_ENGINES = Path(str(files(nbkp.syncengine)))

_SERVICES = Config(
    services={
        kind: DatabaseService(slug=kind, type=kind)
        for kind in ("postgresql", "mysql", "mariadb")
    }
    | {
        "restic": ResticService(
            slug="restic",
            type="restic",
            repository="sftp:nas:/r",
            credential_id="p",
        ),
        "borg": BorgService(
            slug="borg",
            type="borg",
            repository="sftp://nas/r",
            credential_id="p",
        ),
    },
)
# What each package with scripts is for: every kind of sync that needs other programs.
_SYNCS: dict[str, list[SyncConfig]] = {
    "git": [GitSyncConfig(slug="s", destination="d", repositories=["git@h:a"])],
    "rclone": [RcloneSyncConfig(slug="s", source="c", destination="d", path="p")],
    "restic": [ResticSyncConfig(slug="s", destination="restic", source="a")],
    "borg": [BorgSyncConfig(slug="s", destination="borg", source="a")],
    "database": [
        *(
            DatabaseSyncConfig(slug="s", source=kind, destination="d")
            for kind in ("postgresql", "mysql", "mariadb")
        ),
        DatabaseSyncConfig(slug="s", source="a", destination="d", databases=["a.db"]),
    ],
}

_SHELL_WORDS = frozenset(
    {
        *("break", "case", "cd", "continue", "do", "done", "echo", "elif", "else"),
        *("esac", "exec", "exit", "export", "fi", "for", "if", "in", "kill", "printf"),
        *("pwd", "read", "return", "set", "shift", "then", "trap", "umask", "unset"),
        *("until", "wait", "while"),
    },
)

# Quoted text, comments, here-documents, sums and the patterns of a `case`.
_NOT_COMMANDS = [
    re.compile(r"<<EOF\n.*?\nEOF$", re.DOTALL | re.MULTILINE),
    re.compile(r"^\s*#.*$", re.MULTILINE),
    re.compile(r"'[^']*'"),
    re.compile(r'"(?:\\.|[^"\\])*"'),
    re.compile(r"\\\n"),
    re.compile(r"\$\(\(.*?\)\)"),
    re.compile(r"^\s*[\w:.*|/ -]+\)", re.MULTILINE),
]
# A word where the shell expects a command: at the start of one, or after a word that
# takes one, `run` being a function of the scripts. Assignments may come first.
_COMMAND = re.compile(
    r"(?:^|[;|&(]|[{!]\s|\b(?:do|else|elif|exec|if|run|then|until|while)\s)\s*"
    r"(?:\w+=[^\s()]*\s+)*"
    r"([a-z]\w*(?:-\w+)*)(?![\w=-])",
    re.MULTILINE,
)


def _programs_run_by(script: str) -> set[str]:
    code = script
    for not_a_command in _NOT_COMMANDS:
        code = not_a_command.sub(" ", code)
    functions = {
        str(match[1]) for match in re.finditer(r"^(\w+)\(\)", script, re.MULTILINE)
    }
    # Overlapping, as `run` is a command itself, and what follows it another.
    found = {
        str(match[1])
        for start in range(len(code))
        if (match := _COMMAND.match(code, start)) is not None
    }
    return found - functions - _SHELL_WORDS


def test_the_scan_finds_commands_wherever_they_are() -> None:
    script = """
run() { "$@" & }
# not_this one
if ! a=$(first -x "not | that" | second); then exit 1; fi
A=1 third && { run fourth; } || exec fifth
case $x in
sixth) seventh ;;
esac
"""
    assert _programs_run_by(script) == {
        *("first", "second", "third", "fourth", "fifth", "seventh"),
    }


@pytest.mark.parametrize(
    "script",
    sorted(_ENGINES.glob("*/*.sh")),
    ids=lambda path: f"{path.parent.name}/{path.name}",
)
def test_a_script_runs_no_program_that_preflight_does_not_look_for(
    script: Path,
) -> None:
    """Such a program fails in the middle of a run instead of before it."""
    looked_for = {
        program
        for sync in _SYNCS[script.parent.name]
        for program in required_programs(sync, _SERVICES)
    }
    # Where the config names the program, as it does for Borg, the script is given it.
    code = script.read_text(encoding="utf-8").replace('"$program"', "borg")
    programs = _programs_run_by(code)
    assert programs & looked_for
    assert programs - every_host.PROGRAMS <= looked_for
