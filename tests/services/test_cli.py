"""Tests for ``services env``, ``services exec`` and ``credentials get``."""

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, NoReturn

import pytest
import typer
from pydantic import SecretStr
from typer.testing import Result

from nbkp.cli import app
from nbkp.config import (
    Config,
    CredentialProvider,
    DatabaseService,
    GithubService,
    RcloneService,
    RcloneSyncConfig,
    RemoteVolume,
    SshEndpoint,
    SyncEndpoint,
)
from nbkp.config.testkit import write_config
from nbkp.services import SERVICE_VARIABLES
from tests.fakes import OWN_PROGRAM, fake_runtime
from tests.fixtures.cli import runner

_ENVIRON = {
    "SHELL": "/bin/bash",
    "NBKP_PASSPHRASE_CLOUD_PASSWORD": "s3cret",
    "NBKP_PASSPHRASE_DB_PASSWORD": "hunter2",
}


@pytest.fixture
def config_path(tmp_path: Path) -> Path:
    """Return a config with a service of each kind, one used on a remote host alone."""
    return write_config(
        tmp_path,
        Config(
            credential_provider=CredentialProvider.ENV,
            ssh_endpoints={"nas": SshEndpoint(slug="nas", host="nas.example.com")},
            volumes={"v": RemoteVolume(slug="v", ssh_endpoint="nas", path="/v")},
            services={
                "cloud": RcloneService(
                    slug="cloud",
                    type="rclone",
                    remote="cloud",
                    config_file="/etc/rclone.conf",
                    credential_id="cloud-password",
                ),
                "db": DatabaseService(
                    slug="db",
                    type="mysql",
                    user="backup",
                    credential_id="db-password",
                ),
                "github": GithubService(
                    slug="github",
                    type="github",
                    credential_id="missing",
                ),
                "far": RcloneService(slug="far", type="rclone", remote="far"),
            },
            sync_endpoints={"v": SyncEndpoint(slug="v", volume="v")},
            syncs={
                "s": RcloneSyncConfig(
                    slug="s",
                    type="rclone",
                    destination="far",
                    source="v",
                    path="p",
                ),
            },
        ),
    )


def _invoke(
    *args: str,
    environ: Mapping[str, str] = _ENVIRON,
    **runtime: Any,  # noqa: ANN401 -- fake_runtime's keywords
) -> Result:
    return runner.invoke(app, [*args], obj=fake_runtime(environ=environ, **runtime))


class TestEnv:
    def test_prints_the_variables_and_no_secret(self, config_path: Path) -> None:
        result = _invoke("services", "env", "cloud", "-c", str(config_path))

        assert result.exit_code == 0, result.output
        assert "export RCLONE_CONFIG=/etc/rclone.conf;" in result.stdout
        assert OWN_PROGRAM in result.stdout
        assert str(config_path) in result.stdout
        assert "s3cret" not in result.output

    def test_unsets_the_previous_service_first(self, config_path: Path) -> None:
        environ = {**_ENVIRON, SERVICE_VARIABLES: "PGHOST"}

        result = _invoke(
            *("services", "env", "cloud", "-c", str(config_path)),
            environ=environ,
        )

        assert result.stdout.startswith("unset PGHOST;\n")

    def test_unset_needs_no_service_and_no_config(self) -> None:
        environ = {**_ENVIRON, SERVICE_VARIABLES: "PGHOST"}

        result = _invoke("services", "env", "--unset", environ=environ)

        assert result.exit_code == 0, result.output
        assert result.stdout == f"unset PGHOST;\nunset {SERVICE_VARIABLES};\n"

    def test_says_on_stderr_which_options_mysql_needs(self, config_path: Path) -> None:
        result = _invoke("services", "env", "db", "-c", str(config_path))

        assert "--user=backup" in result.stderr
        assert "--user=backup" not in result.stdout

    def test_says_how_to_evaluate_it_only_on_a_terminal(
        self,
        config_path: Path,
    ) -> None:
        args = ("services", "env", "cloud", "-c", str(config_path))

        assert "eval" in _invoke(*args, is_terminal=True).stderr
        assert _invoke(*args).stderr == ""

    @pytest.mark.parametrize(
        ("args", "exit_code"),
        [
            (["github"], 1),  # its secret is missing
            (["far"], 1),
            (["typo"], 2),
            ([], 2),
        ],
    )
    def test_prints_nothing_to_evaluate_on_an_error(
        self,
        config_path: Path,
        args: list[str],
        exit_code: int,
    ) -> None:
        result = _invoke(
            *("services", "env", *args, "-c", str(config_path)),
            run_credential_command=_no_gh,
        )

        assert result.exit_code == exit_code, result.output
        assert result.stdout == ""
        assert result.stderr != ""

    def test_unknown_shell_is_an_error(self, config_path: Path) -> None:
        args = ("services", "env", "cloud", "-c", str(config_path))
        environ = {**_ENVIRON, "SHELL": "/bin/tcsh"}

        assert _invoke(*args, environ=environ).exit_code == 1
        assert _invoke(*args, "--shell", "fish", environ=environ).exit_code == 0


def _no_gh(command: list[str]) -> NoReturn:
    raise FileNotFoundError(command[0])


class TestExec:
    def test_runs_the_command_with_the_secret_and_without_the_previous(
        self,
        config_path: Path,
    ) -> None:
        ran: list[tuple[list[str], Mapping[str, str]]] = []

        def become(command: Sequence[str], environ: Mapping[str, str]) -> NoReturn:
            ran.append(([*command], environ))
            raise typer.Exit

        result = _invoke(
            *("services", "exec", "db", "-c", str(config_path)),
            *("--", "mysql", "--user=backup", "-c"),
            environ={**_ENVIRON, "PGHOST": "db", SERVICE_VARIABLES: "PGHOST"},
            become=become,
        )

        assert result.exit_code == 0, result.output
        ((command, environ),) = ran
        assert command == ["mysql", "--user=backup", "-c"]
        assert environ["MYSQL_PWD"] == "hunter2"
        assert environ["SHELL"] == "/bin/bash"
        assert "PGHOST" not in environ

    def test_a_command_that_is_not_installed_is_an_error(
        self,
        config_path: Path,
    ) -> None:
        def become(command: Sequence[str], _environ: Mapping[str, str]) -> NoReturn:
            raise FileNotFoundError(2, "No such file or directory", command[0])

        result = _invoke(
            *("services", "exec", "cloud", "-c", str(config_path), "--", "rclone"),
            become=become,
        )

        assert result.exit_code == 1
        assert "could not start rclone" in result.stderr


class TestCredentialsGet:
    def test_prints_the_secret_alone(self, config_path: Path) -> None:
        result = _invoke(
            *("credentials", "get", "-c", str(config_path), "--", "db-password"),
        )

        assert result.exit_code == 0, result.output
        assert result.stdout == "hunter2\n"

    def test_refuses_a_terminal(self, config_path: Path) -> None:
        result = _invoke(
            *("credentials", "get", "db-password", "-c", str(config_path)),
            is_terminal=True,
        )

        assert result.exit_code == 1
        assert "hunter2" not in result.output

    def test_refuses_an_id_the_config_does_not_use(self, config_path: Path) -> None:
        result = _invoke("credentials", "get", "other", "-c", str(config_path))

        assert result.exit_code == 2
        assert result.stdout == ""

    def test_asks_apart_from_the_secret(self, tmp_path: Path) -> None:
        config = Config(
            credential_provider=CredentialProvider.PROMPT,
            services={
                "db": DatabaseService(slug="db", type="mysql", credential_id="pw"),
            },
        )

        result = _invoke(
            *("credentials", "get", "pw", "-c", str(write_config(tmp_path, config))),
            prompt_credential=lambda _: SecretStr("typed"),
        )

        assert result.stdout == "typed\n"
