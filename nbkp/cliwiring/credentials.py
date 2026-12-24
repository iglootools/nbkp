"""Interactive credential input for the ``prompt`` credential provider."""

import typer


def prompt_credential(credential_id: str) -> str:
    """Ask the user for the secret *credential_id* and return it, unechoed."""
    return str(
        typer.prompt(
            f"Secret for {credential_id}",
            hide_input=True,
        ),
    )
