"""
Upload a text to dpaste.com, for another host to download it without an account.

dpaste.com was chosen as it needs no login to upload or download, gives the text back
as it was, and deletes it after a time that the upload sets.
"""

import base64
import hashlib
import os
import re
import secrets
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from http.client import HTTPException

lazy from cryptography.hazmat.primitives import padding
lazy from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

SERVICE = "dpaste.com"
EXPIRY_DAYS = 1

_API = f"https://{SERVICE}/api/v2/"
_ITEM = re.compile(rf"https://{re.escape(SERVICE)}/[A-Za-z0-9]+")
_TIMEOUT_S = 30
_MAX_REPLY = 1000

type UploadFn = Callable[[str], str]
"""Uploads a text, and returns the address to download it from."""


class UploadError(Exception):
    """The text could not be uploaded."""


def upload_text(content: str) -> str:
    """
    Make *content* public for :data:`EXPIRY_DAYS`, and return its address.

    Raises :class:`UploadError` when the service refuses it or cannot be reached. It is
    not tried again: the user can run the command again, or do without.
    """
    fields = {"content": content, "expiry_days": EXPIRY_DAYS, "syntax": "bash"}
    request = urllib.request.Request(
        _API,
        data=urllib.parse.urlencode(fields).encode(),
        headers={"User-Agent": "nbkp"},
    )
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT_S) as reply:  # noqa: S310 -- the same
            answer = reply.read(_MAX_REPLY)
    except (OSError, HTTPException) as e:
        raise UploadError(str(e)) from e
    # The service asks for no more than a request per second.
    time.sleep(1)
    return download_address(answer)


def encrypt_text(content: str) -> tuple[str, str]:
    """
    Return *content* encrypted, and the new key that decrypts it.

    In the format of ``openssl enc -aes-256-cbc -pbkdf2 -a``, as most hosts have that
    command. It does not detect a change, which the caller has to check for.
    """
    key = secrets.token_hex(32)
    salt = os.urandom(8)
    # What openssl uses by default. The key is random, so it needs no more.
    derived = hashlib.pbkdf2_hmac("sha256", key.encode(), salt, 10_000, dklen=48)
    padder = padding.PKCS7(algorithms.AES.block_size).padder()
    encryptor = Cipher(
        algorithms.AES(derived[:32]),
        modes.CBC(derived[32:]),
    ).encryptor()
    padded = padder.update(content.encode()) + padder.finalize()
    encrypted = encryptor.update(padded) + encryptor.finalize()
    return base64.encodebytes(b"Salted__" + salt + encrypted).decode(), key


def download_address(answer: bytes) -> str:
    """
    Return the address of the text in the *answer* to an upload.

    Raises :class:`UploadError` when it holds anything else: the address ends up in a
    command that the user runs as root.
    """
    url = answer.decode(errors="replace").strip()
    if _ITEM.fullmatch(url) is None:
        message = "unexpected answer"
        raise UploadError(message)
    return f"{url}.txt"
