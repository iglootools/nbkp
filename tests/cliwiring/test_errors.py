"""Tests for nbkp.cliwiring.errors: the errors every command can meet."""

import json
from pathlib import Path

import pytest
import typer

from nbkp.cliwiring.errors import UnknownNamesError, exit_code_of, exit_on_error
from nbkp.cliwiring.output_format import OutputFormat
from nbkp.config import ConfigError, ConfigErrorKind
from nbkp.runlock import RunLockError, RunLockErrorKind


class TestExitCodeOf:
    def test_config_and_name_errors_are_usage_errors(self) -> None:
        assert exit_code_of(ConfigError(ConfigErrorKind.FILE_NOT_FOUND)) == 2
        assert exit_code_of(UnknownNamesError("sync", ["x"], ["a"])) == 2

    def test_a_held_lock_fails_the_command(self) -> None:
        error = RunLockError(RunLockErrorKind.RUN_IN_PROGRESS, Path("/l"))
        assert exit_code_of(error) == 1


class TestExitOnError:
    def test_unknown_names_are_reported_as_json_with_their_kind(
        self,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        error = UnknownNamesError("volume", ["typo"], ["usb", "nas"])

        with pytest.raises(typer.Exit) as exc:
            exit_on_error(error, OutputFormat.JSON)

        assert exc.value.exit_code == 2
        reported = json.loads(capsys.readouterr().out)["error"]
        assert reported["reason"] == "unknown-volume"
        assert reported["names"] == ["typo"]
