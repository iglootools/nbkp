"""Tests for the CLI passphrase prompt."""

import typer
from typer.testing import CliRunner

from nbkp.cliwiring.credentials import prompt_credential
from nbkp.config import CredentialId

_app = typer.Typer()


@_app.command()
def ask_passphrase() -> None:
    typer.echo(f"got {prompt_credential(CredentialId('disk1')).get_secret_value()}")


class TestPromptPassphrase:
    def test_prompts_with_hidden_input(self) -> None:
        result = CliRunner().invoke(_app, input="typed-secret\n")

        assert result.exit_code == 0, result.output
        # Apart from stdout, which a program may read.
        assert result.stderr.startswith("Secret for disk1:")
        assert "got typed-secret" in result.output
        # A visible prompt would echo the typed input as well.
        assert result.output.count("typed-secret") == 1
