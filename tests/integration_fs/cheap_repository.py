"""Restic repositories whose password takes no time to check, for tests."""

import base64
import hashlib
import json
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.poly1305 import Poly1305

_NONCE, _MAC = 16, 16


def make_cheap(repository: Path, password: str) -> None:
    """
    Have the key of *repository* derive from *password* at once.

    restic makes that slow on purpose, half a second or more for each command, so that
    nobody guesses the password. The key file says how slow, and is otherwise the same:
    https://restic.readthedocs.io/en/stable/100_references.html#keys-encryption-and-mac
    """
    [path] = (repository / "keys").iterdir()
    key = json.loads(path.read_text())
    data = base64.b64decode(key["data"])
    nonce, sealed = data[:_NONCE], data[_NONCE:-_MAC]
    master = _encrypt(_derive(password, key), nonce, sealed)
    cheap = {**key, "N": 2, "r": 1, "p": 1}
    secret = _derive(password, cheap)
    resealed = _encrypt(secret, nonce, master)
    cheap["data"] = base64.b64encode(
        nonce + resealed + _authenticate(secret, nonce, resealed),
    ).decode()
    content = json.dumps(cheap).encode()
    path.unlink()
    # Its name is the hash of its content.
    (path.parent / hashlib.sha256(content).hexdigest()).write_bytes(content)


def _derive(password: str, key: dict[str, str | int]) -> bytes:
    n, r, p = (int(key[name]) for name in ("N", "r", "p"))
    return hashlib.scrypt(
        password.encode(),
        salt=base64.b64decode(str(key["salt"])),
        n=n,
        r=r,
        p=p,
        maxmem=256 * n * r + 2**20,
        dklen=64,
    )


def _encrypt(secret: bytes, nonce: bytes, data: bytes) -> bytes:
    """Return *data* encrypted, or decrypted: both are the same with a stream."""
    return (
        Cipher(algorithms.AES(secret[:32]), modes.CTR(nonce)).encryptor().update(data)
    )


def _authenticate(secret: bytes, nonce: bytes, data: bytes) -> bytes:
    block = Cipher(algorithms.AES(secret[32:48]), modes.ECB()).encryptor()  # noqa: S305 -- Poly1305-AES encrypts one block
    return Poly1305.generate_tag(secret[48:64] + block.update(nonce), data)
