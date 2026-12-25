"""
Finding the key an endpoint names among those of the SSH agent.

Paramiko cannot open a key file that has a passphrase. It then tries the agent's keys in
the agent's order, and the server may hang up before the right one. ``ssh`` recognises
the key by its public half and tries it first, as nbkp does with this module.
"""

import subprocess
from collections.abc import Generator, Iterable
from contextlib import closing, contextmanager
from typing import cast

import paramiko


def _fingerprint(key_file: str) -> str | None:
    """
    Return the SHA-256 fingerprint of a key file, or ``None`` when it cannot be read.

    ssh-keygen needs no passphrase for that: OpenSSH's format holds the public half in
    clear, and other formats have it in the ``.pub`` file next to the key.
    """
    try:
        result = subprocess.run(
            ["ssh-keygen", "-l", "-E", "sha256", "-f", key_file],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            check=False,
        )
    except OSError:
        return None
    # The line holds the size, the fingerprint, the comment and the type.
    fields = result.stdout.split()
    return fields[1] if result.returncode == 0 and len(fields) > 1 else None


def find_key[K: paramiko.PKey](key_file: str, keys: Iterable[K]) -> K | None:
    """Return the one of *keys* that *key_file* holds, or ``None``."""
    fingerprint = _fingerprint(key_file)
    return next(
        (
            key
            for key in keys
            if fingerprint is not None and key.fingerprint == fingerprint
        ),
        None,
    )


@contextmanager
def agent_keys() -> Generator[tuple[paramiko.PKey, ...]]:
    """
    Yield the keys of the SSH agent, none without an agent that answers.

    They sign through the agent, so they work only inside the block, which closes the
    connection to it.
    """
    try:
        agent = paramiko.Agent()
    except paramiko.SSHException:
        # The chosen key may not need the agent: signing in says whether it does.
        yield ()
        return
    with closing(agent):
        # paramiko leaves get_keys unannotated; retire the cast when it annotates it.
        yield cast("tuple[paramiko.PKey, ...]", agent.get_keys())
