"""Tests for nbkp.cliwiring.completion: the names that Tab offers."""

from pathlib import Path

import pytest

from nbkp.cli import app
from nbkp.cliwiring.runtime import Runtime
from nbkp.config import SYNCS_FILE
from nbkp.config.testkit import write_config
from tests.fakes import fake_runtime
from tests.fixtures.cli import runner
from tests.fixtures.config import write_raw_config
from tests.fixtures.preflight import config_with_locations


def _complete(line: str, runtime: Runtime | None = None) -> list[str]:
    """Return what Tab offers at the end of *line*, as fish is told it."""
    result = runner.invoke(
        app,
        [],
        prog_name="nbkp",
        env={
            "_NBKP_COMPLETE": "complete_fish",
            "_TYPER_COMPLETE_ARGS": line,
            "_TYPER_COMPLETE_FISH_ACTION": "get-args",
        },
        obj=runtime if runtime is not None else fake_runtime(),
    )
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert result.stderr == ""
    return result.stdout.split()


class TestCompleteNames:
    @pytest.mark.parametrize(
        ("command", "names"),
        [
            ("disks status --location", ["home", "travel"]),
            ("disks status -l", ["home", "travel"]),
            ("run --exclude-location", ["home", "travel"]),
            ("run --sync", ["backup"]),
            ("disks status --volume", ["local-data", "nas"]),
            ("disks status --host", ["localhost", "nas-home", "nas-travel"]),
            ("disks add usb --host", ["localhost", "nas-home", "nas-travel"]),
            ("hosts setup --host", ["localhost", "nas-home", "nas-travel"]),
        ],
    )
    def test_an_option_offers_the_names_of_the_config(
        self,
        tmp_path: Path,
        command: str,
        names: list[str],
    ) -> None:
        write_config(tmp_path, config_with_locations())
        words = command.split()
        line = " ".join(["nbkp", *words[:-1], "--config", str(tmp_path), words[-1], ""])

        assert sorted(_complete(line)) == names

    def test_only_the_names_that_start_as_typed_are_offered(
        self,
        tmp_path: Path,
    ) -> None:
        write_config(tmp_path, config_with_locations())
        assert _complete(f"nbkp run -c {tmp_path} --location tr") == ["travel"]

    def test_the_config_is_searched_for_without_the_option(
        self,
        tmp_path: Path,
    ) -> None:
        config_dir = tmp_path / ".config" / "nbkp"
        config_dir.mkdir(parents=True)
        write_config(config_dir, config_with_locations())

        offered = _complete("nbkp run --location ", fake_runtime(home=tmp_path))

        assert offered == ["home", "travel"]

    def test_locations_are_offered_when_the_syncs_file_is_invalid(
        self,
        tmp_path: Path,
    ) -> None:
        write_config(tmp_path, config_with_locations())
        (tmp_path / SYNCS_FILE).write_text("syncs: [", encoding="utf-8")
        assert _complete(f"nbkp run -c {tmp_path} --location ") == ["home", "travel"]

    def test_an_invalid_config_offers_nothing(self, tmp_path: Path) -> None:
        config_dir = write_raw_config(tmp_path, "volumes: [")
        assert _complete(f"nbkp run -c {config_dir} --location ") == []

    def test_a_missing_config_offers_nothing(self) -> None:
        assert _complete("nbkp run --location ") == []
