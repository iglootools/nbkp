"""Interactive credential input for the ``prompt`` credential provider."""

import typer


def prompt_credential(passphrase_id: str) -> str:
    """Ask the user for the LUKS passphrase *passphrase_id* and return it, unechoed."""
    return str(
        typer.prompt(
            f"LUKS passphrase for {passphrase_id}",
            hide_input=True,
        ),
    )
