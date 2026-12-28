"""Interactive credential input for the ``prompt`` credential provider."""

import typer
from pydantic import SecretStr

from nbkp.config import CredentialId


def prompt_credential(credential_id: CredentialId) -> SecretStr:
    """Ask the user for the secret *credential_id* and return it, unechoed."""
    return SecretStr(
        str(typer.prompt(f"Secret for {credential_id}", hide_input=True)),
    )
