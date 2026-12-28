"""How the config refers to a secret it does not hold."""

from typing import NewType

CredentialId = NewType("CredentialId", str)
"""
What the credential provider looks a secret up with.

It is the same thing whether a ``passphrase-id`` or a ``credential-id`` gives it: a
drive and a sync can name one secret, and the provider does not tell them apart.
"""
