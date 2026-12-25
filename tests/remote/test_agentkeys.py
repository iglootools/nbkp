from pathlib import Path

import paramiko
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.rsa import (
    RSAPrivateKey,
    generate_private_key,
)

from nbkp.remote.agentkeys import find_key

_OPENSSH = serialization.PrivateFormat.OpenSSH
_OLDER_FORMAT = serialization.PrivateFormat.TraditionalOpenSSL


@pytest.fixture(scope="module")
def chosen() -> RSAPrivateKey:
    return generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="module")
def other() -> RSAPrivateKey:
    return generate_private_key(public_exponent=65537, key_size=2048)


def _public_line(key: RSAPrivateKey) -> str:
    return (
        key.public_key()
        .public_bytes(
            serialization.Encoding.OpenSSH,
            serialization.PublicFormat.OpenSSH,
        )
        .decode()
    )


def _as_in_the_agent(key: RSAPrivateKey) -> paramiko.PKey:
    """Return *key* the way an agent lists it, by its public half."""
    return paramiko.RSAKey(key=key.public_key())


def _write_locked(
    path: Path,
    key: RSAPrivateKey,
    key_format: serialization.PrivateFormat,
) -> str:
    """Write *key* to *path*, with a passphrase, and return the path."""
    path.touch(mode=0o600)
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            key_format,
            serialization.BestAvailableEncryption(b"a passphrase"),
        ),
    )
    return str(path)


class TestFindKey:
    def test_a_locked_key_is_found_among_others(
        self,
        tmp_path: Path,
        chosen: RSAPrivateKey,
        other: RSAPrivateKey,
    ) -> None:
        key_file = _write_locked(tmp_path / "id", chosen, _OPENSSH)
        keys = [_as_in_the_agent(other), _as_in_the_agent(chosen)]

        assert find_key(key_file, keys) is keys[1]

    def test_a_key_the_agent_lacks_is_not_found(
        self,
        tmp_path: Path,
        chosen: RSAPrivateKey,
        other: RSAPrivateKey,
    ) -> None:
        key_file = _write_locked(tmp_path / "id", chosen, _OPENSSH)

        assert find_key(key_file, [_as_in_the_agent(other)]) is None

    def test_an_older_format_needs_the_public_file(
        self,
        tmp_path: Path,
        chosen: RSAPrivateKey,
    ) -> None:
        key_file = _write_locked(tmp_path / "id", chosen, _OLDER_FORMAT)
        key = _as_in_the_agent(chosen)

        before = find_key(key_file, [key])
        (tmp_path / "id.pub").write_text(_public_line(chosen))

        assert (before, find_key(key_file, [key])) == (None, key)

    def test_a_missing_file_matches_nothing(
        self,
        tmp_path: Path,
        chosen: RSAPrivateKey,
    ) -> None:
        key_file = str(tmp_path / "absent")

        assert find_key(key_file, [_as_in_the_agent(chosen)]) is None
