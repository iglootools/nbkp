import json
from pathlib import Path

from nbkp.cli import app
from nbkp.config import DISKS_FILE, FRAGMENT_DIRS, SYNCS_FILE, ConfigErrorKind
from nbkp.config.testkit import write_config, write_sections
from tests.fakes import fake_runtime
from tests.fixtures.cli import runner, strip_panel
from tests.fixtures.config import write_raw_config
from tests.fixtures.preflight import config_with_locations, sample_config
from tests.nas import nas_config

_MISSING = "/nonexistent/nbkp"
"""A config directory no test machine has: the real file lookup fails on it."""


def _write_raw(tmp_path: Path, text: str) -> str:
    return str(write_raw_config(tmp_path, text))


_INVALID_TYPE = "volumes:\n  v:\n    type: ftp\n    path: /x\n"
_UNKNOWN_SSH_ENDPOINT = (
    "ssh-endpoints: {}\n"
    "volumes:\n"
    "  v:\n"
    "    type: remote\n"
    "    ssh-endpoint: missing\n"
    "    path: /x\n"
    "syncs: {}\n"
)


class TestConfigSearch:
    """
    Without ``--config``, the command searches only the runtime's directories.

    It searches the runtime's home and platform directories, never the developer's.
    """

    def test_finds_the_config_under_the_runtime_home(self, tmp_path: Path) -> None:
        (tmp_path / ".config" / "nbkp").mkdir(parents=True)
        write_config(tmp_path / ".config" / "nbkp", sample_config())

        result = runner.invoke(
            app,
            ["config", "show", "-o", "json"],
            obj=fake_runtime(home=tmp_path),
        )

        assert result.exit_code == 0, result.output
        assert "nas-server" in json.loads(result.output)["ssh-endpoints"]

    def test_reports_no_config_when_the_runtime_has_none(self) -> None:
        result = runner.invoke(
            app,
            ["config", "show", "-o", "json"],
            obj=fake_runtime(),
        )

        assert result.exit_code == 2
        error = json.loads(result.output)["error"]
        assert error["reason"] == "no-config-found"
        assert "/nonexistent-nbkp-test/home/.config/nbkp" in error["message"]


class TestInvalidSshConfig:
    """An SSH config value nbkp cannot use is a configuration error (exit 2)."""

    @staticmethod
    def _write_config_without_port(tmp_path: Path) -> Path:
        # The SSH config's Port applies only when the endpoint sets none, and
        # write_config writes every field, the default port included.
        data = nas_config().model_dump(by_alias=True, mode="json")
        del data["ssh-endpoints"]["nas"]["port"]
        return write_sections(tmp_path, data)

    @staticmethod
    def _home_with_bad_port(tmp_path: Path) -> Path:
        home = tmp_path / "home"
        (home / ".ssh").mkdir(parents=True)
        (home / ".ssh" / "config").write_text("Host *\n  Port abc\n", encoding="utf-8")
        return home

    def test_non_numeric_port_exits_2(
        self,
        tmp_path: Path,
    ) -> None:
        config_path = self._write_config_without_port(tmp_path)
        home = self._home_with_bad_port(tmp_path)

        result = runner.invoke(
            app,
            ["sh", "--config", str(config_path)],
            obj=fake_runtime(home=home),
        )

        assert result.exit_code == 2, result.output
        assert "invalid-ssh-config" in result.stderr

    def test_json_error_names_the_runtime_ssh_config(self, tmp_path: Path) -> None:
        config_path = self._write_config_without_port(tmp_path)
        home = self._home_with_bad_port(tmp_path)

        result = runner.invoke(
            app,
            ["preflight", "check", "--config", str(config_path), "-o", "json"],
            obj=fake_runtime(home=home),
        )

        assert result.exit_code == 2, result.output
        error = json.loads(result.stdout)["error"]
        assert error["reason"] == "invalid-ssh-config"
        assert str(home / ".ssh" / "config") in error["message"]
        assert "'abc'" in error["message"]


class TestConfigShowCommand:
    def test_human_output(self, tmp_path: Path) -> None:
        config_path = write_config(tmp_path, sample_config())

        result = runner.invoke(app, ["config", "show", "--config", str(config_path)])
        assert result.exit_code == 0
        assert "Volumes:" in result.output
        assert "Syncs:" in result.output
        assert "local-data" in result.output
        assert "nas" in result.output
        assert "photos" in result.output

    def test_human_output_shows_servers(self, tmp_path: Path) -> None:
        config_path = write_config(tmp_path, sample_config())

        result = runner.invoke(app, ["config", "show", "--config", str(config_path)])
        assert result.exit_code == 0
        assert "SSH Endpoints:" in result.output
        assert "nas-server" in result.output
        assert "nas.example.com" in result.output

    def test_json_output(self, tmp_path: Path) -> None:
        config_path = write_config(tmp_path, sample_config())

        result = runner.invoke(
            app,
            [
                "config",
                "show",
                "--config",
                str(config_path),
                "--output",
                "json",
            ],
        )
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert "volumes" in data
        assert "syncs" in data
        assert "ssh-endpoints" in data

    def test_lists_the_files_and_what_each_has(self, tmp_path: Path) -> None:
        write_config(tmp_path, sample_config())
        fragment = tmp_path / FRAGMENT_DIRS[DISKS_FILE] / "more.yaml"
        fragment.parent.mkdir()
        fragment.write_text("volumes: {more: {type: local, path: /more}}\n")
        args = ["config", "show", "--config", str(tmp_path)]

        shown = runner.invoke(app, args)
        result = runner.invoke(app, [*args, "-o", "json"])

        assert "Files:" in shown.output
        assert "volumes: 1" in shown.output
        files = json.loads(result.output)["files"]
        paths = [tmp_path / DISKS_FILE, fragment, tmp_path / SYNCS_FILE]
        assert [file["path"] for file in files] == [str(path) for path in paths]
        assert files[1]["entries"] == {"volumes": 1}

    def test_lists_the_endpoints_at_each_location(self, tmp_path: Path) -> None:
        write_config(tmp_path, config_with_locations())
        args = ["config", "show", "--config", str(tmp_path)]

        shown = runner.invoke(app, args)
        result = runner.invoke(app, [*args, "-o", "json"])

        assert "Locations:" in shown.output
        assert json.loads(result.output)["locations"] == {
            "home": ["nas-home"],
            "travel": ["nas-travel"],
        }

    def test_shows_no_locations_table_without_locations(self, tmp_path: Path) -> None:
        write_config(tmp_path, sample_config())

        result = runner.invoke(app, ["config", "show", "--config", str(tmp_path)])

        assert "Locations:" not in result.output

    def test_config_error(self, tmp_path: Path) -> None:
        result = runner.invoke(
            app,
            ["config", "show", "--config", _write_raw(tmp_path, _INVALID_TYPE)],
        )
        assert result.exit_code == 2


class TestConfigError:
    def test_check_config_error(self, tmp_path: Path) -> None:
        bad = _write_raw(tmp_path, _INVALID_TYPE)
        result = runner.invoke(app, ["preflight", "check", "--config", bad])
        assert result.exit_code == 2

    def test_run_config_error(self, tmp_path: Path) -> None:
        result = runner.invoke(
            app,
            ["run", "--config", _write_raw(tmp_path, _INVALID_TYPE)],
        )
        assert result.exit_code == 2

    def test_plain_error_message(self) -> None:
        result = runner.invoke(app, ["preflight", "check", "--config", _MISSING])
        assert result.exit_code == 2
        out = strip_panel(result.output)
        assert f"Config file not found: {_MISSING}/disks.yaml" in out

    def test_validation_error_message(self, tmp_path: Path) -> None:
        bad = _write_raw(tmp_path, _INVALID_TYPE)
        result = runner.invoke(app, ["preflight", "check", "--config", bad])
        assert result.exit_code == 2
        out = strip_panel(result.output)
        assert "volumes → v" in out
        assert "does not match any of the expected tags" in out

    def test_yaml_error_message(self, tmp_path: Path) -> None:
        bad = _write_raw(tmp_path, "not_a_list:\n  - [invalid")
        result = runner.invoke(app, ["preflight", "check", "--config", bad])
        assert result.exit_code == 2
        out = strip_panel(result.output)
        assert "Invalid YAML" in out

    def test_cross_reference_error_message(self, tmp_path: Path) -> None:
        bad = _write_raw(tmp_path, _UNKNOWN_SSH_ENDPOINT)
        result = runner.invoke(app, ["preflight", "check", "--config", bad])
        assert result.exit_code == 2
        out = strip_panel(result.output)
        assert "unknown ssh-endpoint 'missing'" in out


class TestConfigErrorJson:
    def test_validation_error_as_json(self, tmp_path: Path) -> None:
        bad = _write_raw(tmp_path, _UNKNOWN_SSH_ENDPOINT)
        result = runner.invoke(app, ["config", "show", "--config", bad, "-o", "json"])
        assert result.exit_code == 2
        data = json.loads(result.stdout)
        assert data["error"]["reason"] == ConfigErrorKind.VALIDATION
        assert [e["type"] for e in data["error"]["errors"]] == [
            "unknown-reference",
        ]

    def test_plain_error_as_json(self) -> None:
        result = runner.invoke(
            app,
            ["preflight", "check", "--config", _MISSING, "-o", "json"],
        )
        assert result.exit_code == 2
        assert json.loads(result.stdout) == {
            "error": {
                "reason": "file-not-found",
                "message": f"Config file not found: {_MISSING}/disks.yaml",
            },
        }
