"""How the config refers to a secret it does not hold."""

from typing import Annotated, NewType

from pydantic import Field

CredentialId = NewType("CredentialId", str)
"""
What the credential provider looks a secret up with.

It is the same thing whether a ``passphrase-id`` or a ``credential-id`` gives it: a
drive and a sync can name one secret, and the provider does not tell them apart.
"""

EnvVarName = Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")]

SecretVariables = dict[
    EnvVarName,
    Annotated[CredentialId, Field(min_length=1)],
]
"""The secrets a program reads from its environment: each variable, and its id."""
